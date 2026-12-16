"""Canary units: a real wrapped key that nothing legitimate ever unwraps."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import func, select

from app import db
from app.cli import build_parser
from app.config import get_settings
from app.models.family import Family, FamilyMember, Membership
from app.models.family_key import FamilyKey
from app.rag.indexer import families_with_index_work
from app.security.kms import get_kms
from app.security.principal import Principal
from app.services.canary import create_canary_unit
from app.services.condition_catalog_repair import (
    catalog_repair_candidates,
    repair_condition_catalog_batch,
)
from app.services.measurement import families_needing_rollups
from app.services.measurement_canonical_repair import canonical_repair_candidates
from app.services.measurement_compaction import families_with_compaction_work
from app.services.schedule import families_with_reminder_work
from app.services.sleep_semantics_repair import sleep_repair_families


async def test_a_canary_holds_a_real_key_and_nothing_else(db_session):
    family = await create_canary_unit(db_session)
    await db_session.commit()

    assert "canary" not in family.name.lower()
    key = await db_session.scalar(select(FamilyKey).where(FamilyKey.family_id == family.id))
    # A real wrap, so a bulk-unwrap script cannot tell it from a live unit's key.
    dek = await get_kms().unwrap_async(key.wrapped_dek, aad=f"family:{family.id}".encode())
    assert len(dek) == 32
    assert key.recovery_holder_user_id is None
    for model in (Membership, FamilyMember):
        count = await db_session.scalar(
            select(func.count()).select_from(model).where(model.family_id == family.id)
        )
        assert count == 0


async def test_no_worker_sweep_selects_a_canary(db_session):
    """A canary alert must mean theft, so no nightly or periodic job may unwrap one."""
    family = await create_canary_unit(db_session, name="Mercer family")
    await db_session.commit()
    now = datetime.datetime.now(datetime.UTC)

    assert family.id not in await families_with_index_work(db_session)
    assert family.id not in await families_with_compaction_work(db_session, now)
    assert family.id not in await families_needing_rollups(db_session)
    assert family.id not in await families_with_reminder_work(db_session, now.date(), now)
    assert family.id not in await canonical_repair_candidates(db_session)
    assert family.id not in await sleep_repair_families(db_session)


async def test_the_catalog_repair_lists_a_canary_and_never_unwraps_it(db_session, monkeypatch):
    """The one sweep that does not pre-filter: a unit with no records ends it with no key."""
    family = await create_canary_unit(db_session, name="Mercer family")
    await db_session.commit()
    assert family.id in await catalog_repair_candidates(db_session)
    await db_session.commit()

    kms = get_kms()
    unwraps = []
    real = kms.unwrap_async

    async def spy(wrapped, *, aad):
        unwraps.append(aad)
        return await real(wrapped, aad=aad)

    monkeypatch.setattr(kms, "unwrap_async", spy)
    batch = await repair_condition_catalog_batch(
        db_session, family.id, Principal.worker("catalog-repair")
    )
    await db_session.commit()
    assert batch.phase == "complete"
    assert unwraps == []


async def test_a_canary_has_the_seats_and_quota_of_a_new_unit(db_session, monkeypatch):
    settings = get_settings()
    # These default to None, which a canary that dropped the fields would match.
    monkeypatch.setattr(settings, "default_member_seats", 7)
    monkeypatch.setattr(settings, "default_user_seats", 3)
    monkeypatch.setattr(settings, "default_storage_mb", 1024)
    family = await create_canary_unit(db_session)
    await db_session.commit()
    assert family.member_seats == 7
    assert family.user_seats == 3
    assert family.storage_quota_bytes == 1024 * 1024 * 1024
    assert family.is_personal is False


def test_the_cli_takes_an_optional_name():
    assert build_parser().parse_args(["create-canary"]).name is None
    args = build_parser().parse_args(["create-canary", "--name", "Hale family"])
    assert args.command == "create-canary" and args.name == "Hale family"


async def test_two_canaries_are_two_units(db_session):
    first = await create_canary_unit(db_session)
    await db_session.commit()  # recovery material is prepared outside any lock a unit holds
    second = await create_canary_unit(db_session)
    await db_session.commit()
    assert first.id != second.id
    assert isinstance(first.id, uuid.UUID)
    assert await db_session.get(Family, second.id) is not None


@pytest.mark.pg
async def test_a_canary_commits_on_postgres(pg_client):
    """The family lock and the out-of-lock recovery KDF are real here, and on SQLite they are not."""
    async with db.SessionLocal() as session:
        family = await create_canary_unit(session)
        await session.commit()
    async with db.SessionLocal() as session:
        key = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == family.id))
        assert key is not None
        assert key.recovery_holder_user_id is None
