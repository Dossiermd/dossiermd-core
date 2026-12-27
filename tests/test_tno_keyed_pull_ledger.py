"""The connector dedup ledger is kept on the keyed pull path too.

A keyed (unlocked) pull that wrote no ledger rows left the next keyless pull with nothing to
recognise the overlap window by, so it re-inserted every overlapping sample.
"""

from __future__ import annotations

import datetime
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select

import app.db as _appdb
from app.models.family import FamilyMember
from app.models.integration import Integration, IntegrationDedupLedger
from app.models.measurement import Measurement, MetricType
from app.security.envelope import ENVELOPE_V2_1, envelope_version
from app.security.grant_context import with_vault_bundle
from app.security.kms import KMSBusy, get_kms
from app.security.principal import Principal
from app.services import oauth_health
from app.services.connector_ingest import persist_pulled_samples
from app.services.health_import import ImportedSample
from tests.test_tno_blind_ingest_and_backup import _bundle
from tests.test_tno_opaque_auth import _opaque_register_helper

T1 = datetime.datetime(2026, 5, 1, 8, 0, tzinfo=datetime.UTC)
T2 = datetime.datetime(2026, 5, 1, 9, 0, tzinfo=datetime.UTC)
T3 = datetime.datetime(2026, 5, 1, 10, 0, tzinfo=datetime.UTC)


def _hr(value: float, at: datetime.datetime) -> ImportedSample:
    return ImportedSample(MetricType.heart_rate, value, None, "bpm", at, None, None)


def _custom(value: float, at: datetime.datetime) -> ImportedSample:
    return ImportedSample(MetricType.other, value, None, "score", at, None, "recovery")


def _weight(value: float, unit: str) -> ImportedSample:
    return ImportedSample(MetricType.weight, value, None, unit, T1, None, None)


async def _oura(client, monkeypatch, email: str) -> tuple[dict, uuid.UUID]:
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "oura_client_id", "oura-test-client-id")
    monkeypatch.setattr(get_settings(), "oura_client_secret", "oura-test-client-secret")
    reg = await _opaque_register_helper(client, email=email, password="Oura-Ledger-Pass-1!")
    async with _appdb.SessionLocal() as session:
        member_id = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == reg["family_id"])
        )
        integ = Integration(
            family_id=reg["family_id"],
            member_id=member_id,
            connected_by_user_id=reg["user_id"],
            provider="oura",
            status="active",
            credentials_ciphertext=b"",
        )
        session.add(integ)
        await session.flush()
        await oauth_health.store_bundle(
            session,
            integ,
            {"access_token": "oura-tok", "refresh_token": "oura-ref"},
            Principal.user(str(reg["user_id"])),
        )
        integ_id = integ.id
        await session.commit()
    return reg, integ_id


async def _pull(integ_id: uuid.UUID, samples: list[ImportedSample], bundle=None):
    async with _appdb.SessionLocal() as session:
        integ = await session.get(Integration, integ_id)
        assert integ is not None
        if bundle is not None:
            with with_vault_bundle(bundle):
                counts = await persist_pulled_samples(
                    session,
                    integration=integ,
                    principal=Principal.worker("oauth-sync"),
                    provider="oura",
                    samples=samples,
                )
                await session.commit()
        else:
            counts = await persist_pulled_samples(
                session,
                integration=integ,
                principal=Principal.worker("oauth-sync"),
                provider="oura",
                samples=samples,
            )
            await session.commit()
        return counts


async def _rows(fid: uuid.UUID) -> list[Measurement]:
    async with _appdb.SessionLocal() as session:
        return list(
            (
                await session.execute(
                    select(Measurement)
                    .where(Measurement.family_id == fid)
                    .order_by(Measurement.measured_at, Measurement.created_at)
                )
            ).scalars()
        )


async def _ledger(integ_id: uuid.UUID) -> int:
    async with _appdb.SessionLocal() as session:
        return len(
            list(
                (
                    await session.execute(
                        select(IntegrationDedupLedger.id).where(
                            IntegrationDedupLedger.integration_id == integ_id
                        )
                    )
                ).scalars()
            )
        )


async def test_keyed_pull_then_keyless_pull_does_not_reinsert_the_overlap(client, monkeypatch):
    reg, integ_id = await _oura(client, monkeypatch, "oura-ledger@example.com")
    fid = reg["family_id"]

    # 1. A keyed pull (the family's keys are bound to the task).
    c1 = await _pull(integ_id, [_hr(62.0, T1), _hr(65.0, T2), _custom(80.0, T1)], _bundle(reg))
    assert (c1.created, c1.updated, c1.unchanged) == (3, 0, 0)
    rows = await _rows(fid)
    assert len(rows) == 3
    assert all(envelope_version(m.value_ciphertext) == ENVELOPE_V2_1 for m in rows)
    # The keyed path now keeps the ledger. Before the fix: 0 rows.
    assert await _ledger(integ_id) == 3

    # 2. The next scheduled pull runs keyless and replays the overlap window plus one new
    #    sample. Before the fix every overlapping sample was inserted again (3 created).
    c2 = await _pull(integ_id, [_hr(62.0, T1), _hr(65.0, T2), _custom(80.0, T1), _hr(70.0, T3)])
    assert (c2.created, c2.updated, c2.unchanged) == (1, 0, 3)
    rows = await _rows(fid)
    assert len(rows) == 4
    assert await _ledger(integ_id) == 4

    # 3. The ledger records no value, so a keyless pull cannot tell a vendor
    #    correction from a re-pull: the stored rows are left alone ("unchanged") ...
    c3 = await _pull(integ_id, [_hr(63.0, T1), _custom(85.0, T1)])
    assert (c3.created, c3.updated, c3.unchanged) == (0, 0, 2)
    rows = await _rows(fid)
    assert len(rows) == 4
    at_t1 = [m for m in rows if m.measured_at.replace(tzinfo=datetime.UTC) == T1]
    assert len(at_t1) == 2
    assert all(envelope_version(m.value_ciphertext) == ENVELOPE_V2_1 for m in at_t1)
    #    ... and the next keyed pull, which compares the decrypted stored value, applies it —
    #    the custom series too — replacing that exact row, never adding a second.
    c4 = await _pull(integ_id, [_hr(63.0, T1), _custom(85.0, T1)], _bundle(reg))
    assert (c4.created, c4.updated, c4.unchanged) == (0, 2, 0)
    rows = await _rows(fid)
    assert len(rows) == 4
    assert await _ledger(integ_id) == 4


async def test_keyless_pull_then_keyed_pull_is_unchanged_and_keeps_one_ledger(client, monkeypatch):
    reg, integ_id = await _oura(client, monkeypatch, "oura-ledger-2@example.com")
    fid = reg["family_id"]

    c1 = await _pull(integ_id, [_hr(62.0, T1), _hr(65.0, T2)])
    assert (c1.created, c1.unchanged) == (2, 0)
    c2 = await _pull(integ_id, [_hr(62.0, T1), _hr(65.0, T2), _hr(70.0, T3)], _bundle(reg))
    assert (c2.created, c2.updated, c2.unchanged) == (1, 0, 2)
    assert len(await _rows(fid)) == 3
    assert await _ledger(integ_id) == 3
    # And the keyless pull after it recognises all three.
    c3 = await _pull(integ_id, [_hr(62.0, T1), _hr(65.0, T2), _hr(70.0, T3)])
    assert (c3.created, c3.updated, c3.unchanged) == (0, 0, 3)
    assert len(await _rows(fid)) == 3


async def test_a_conflicting_sample_is_recorded_so_a_keyless_pull_never_adds_it(
    client, monkeypatch
):
    reg, integ_id = await _oura(client, monkeypatch, "oura-ledger-conflict@example.com")
    fid = reg["family_id"]
    await _pull(integ_id, [_weight(70.0, "kg")], _bundle(reg))
    async with _appdb.SessionLocal() as session:  # stored before the ledger was kept
        await session.execute(delete(IntegrationDedupLedger))
        await session.commit()

    keyed = await _pull(integ_id, [_weight(154.0, "lb"), _hr(62.0, T1)], _bundle(reg))
    assert (keyed.created, keyed.conflicts, keyed.refused) == (1, 1, 0)
    assert await _ledger(integ_id) == 2
    keyless = await _pull(integ_id, [_weight(154.0, "lb"), _hr(62.0, T1)])
    assert (keyless.created, keyless.unchanged) == (0, 2)
    assert len(await _rows(fid)) == 2


async def test_refreshed_tokens_keep_the_ledger_key(client, monkeypatch):
    """A new token once came with a new ledger key: the sync that refreshed it took its own
    connection for a replaced one and stored nothing, and a later pull added every reading again."""
    reg, integ_id = await _oura(client, monkeypatch, "oura-refresh@example.com")
    fid = reg["family_id"]
    issued = iter(range(1, 10))

    def tokens() -> dict:
        n = next(issued)
        # Expired at once, so every sync refreshes.
        return {"access_token": f"AT{n}", "refresh_token": f"RT{n}", "expires_at": 0}

    async def refresh(_client, _provider, _refresh_token, _x_user_id=None):
        return tokens()

    async def fetch(_client, _provider, _token, _since, _until, *, scopes=None):
        return oauth_health.FetchResult([_hr(62.0, T1), _hr(65.0, T2)], [])

    monkeypatch.setattr(oauth_health, "refresh_tokens", refresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    async with _appdb.SessionLocal() as session:
        integ = await session.get(Integration, integ_id)
        await oauth_health.store_bundle(session, integ, tokens(), Principal.worker("test"))
        await session.commit()

    async def sync() -> int:
        async with _appdb.SessionLocal() as session:
            integ = await session.get(Integration, integ_id)
            stored = await oauth_health.sync_oauth_integration(
                session, integ, Principal.worker("oauth-sync")
            )
            await session.commit()
            assert (integ.status, integ.last_error) == ("active", None)
            assert integ.last_synced_at is not None
        return stored

    assert await sync() == 2
    assert await sync() == 0
    assert len(await _rows(fid)) == 2 == await _ledger(integ_id)


async def test_only_a_credential_that_no_longer_opens_is_replaced_without_its_ledger_key(
    client, monkeypatch
):
    reg, integ_id = await _oura(client, monkeypatch, "oura-kept-key@example.com")
    worker = Principal.worker("test")
    async with _appdb.SessionLocal() as session:
        integ = await session.get(Integration, integ_id)
        grant = {"access_token": "AT", "x_user_id": 7}
        await oauth_health.store_bundle(session, integ, grant, worker)
        stored = integ.credentials_ciphertext

        async def kept(new: dict) -> bool:
            return bool(await oauth_health.kept_dedup_key(session, integ, new, worker))

        assert await kept({"x_user_id": "7"}) and await kept({})
        assert not await kept({"x_user_id": 8})  # another vendor account's readings are new
        damaged = stored[:-1] + bytes([stored[-1] ^ 1])
        wrong_size = stored[:5] + (59).to_bytes(2, "big") + stored[7:]
        # The last one is a restored connection's: sealed to the family, not to the server.
        for blob in (damaged, stored[:9], wrong_size, b"restored"):
            integ.credentials_ciphertext = blob
            assert not await kept({})

        integ.credentials_ciphertext = stored
        for no_answer in (KMSBusy(1), ValueError("unreadable answer")):
            unwrap = AsyncMock(side_effect=no_answer)
            monkeypatch.setattr(type(get_kms()), "unwrap_async", unwrap)
            with pytest.raises(type(no_answer)):
                await kept({})
