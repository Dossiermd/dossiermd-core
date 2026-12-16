"""Portable preparation completes decoding before the write transaction starts."""

import asyncio
import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import select

from app import db, tasks
from app.api import data
from app.export import portable
from app.models import Base
from app.models.family import Membership, Role
from app.security.principal import Principal
from app.services.blobstore import FsBlobStore
from app.tasks import InlineDispatcher
from tests.conftest import _TABLES
from tests.crypto_write_cases import seed_crypto_family
from tests.quota_cases import family_owner
from tests.test_portable import _auth, _ctx, _quota_archive

pytestmark = pytest.mark.security_foundation


@pytest.mark.parametrize("manifest", [None, b"not json", b'{"format":"wrong"}'])
async def test_portable_preparation_closes_zip_on_early_refusal(monkeypatch, manifest):
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        if manifest is not None:
            archive.writestr("manifest.json", manifest)
    real_zip = zipfile.ZipFile
    opened = []

    class ObservedZip(real_zip):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            opened.append(self)

    monkeypatch.setattr(zipfile, "ZipFile", ObservedZip)
    with pytest.raises((ValueError, json.JSONDecodeError)):
        await portable.prepare_portable_import(
            source.getvalue(), object(), family_id=uuid.UUID(int=26)
        )
    assert opened and opened[0].fp is None


async def test_portable_apply_never_reopens_or_decodes_the_archive(client, monkeypatch):
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "format": "dossiermd.archive.v1",
                    "family": {"id": str(uuid.uuid4())},
                }
            ),
        )
        archive.writestr(
            "data/members.json",
            json.dumps(
                [
                    {"id": str(uuid.uuid4()), "display_name": "Synthetic"},
                ]
            ),
        )

    class Scanner:
        async def scan_if_warm(self, *args):
            pass

    with await portable.prepare_portable_import(
        source.getvalue(), Scanner(), family_id=uuid.UUID(int=26)
    ) as prepared:

        def forbidden(*args, **kwargs):
            pytest.fail("archive parsing ran in the apply transaction")

        monkeypatch.setattr(zipfile, "ZipFile", forbidden)
        monkeypatch.setattr(json, "loads", forbidden)
        async with db.SessionLocal() as session:
            seed = await seed_crypto_family(session)
            await session.commit()
            result = await portable.apply_portable_import(
                session,
                seed.family_id,
                prepared,
                Principal.worker("portable-test"),
                dispatcher=InlineDispatcher(),
                actor_user_id=await family_owner(seed.family_id),
            )
            await session.commit()
            assert result.counts["members"] == 1


async def test_archive_import_rechecks_admin_after_preparation(client, monkeypatch, tmp_path):
    archive = await _quota_archive(client, "demoted-import-source@example.com")
    token, family, _ = await _ctx(client, "demoted-import-target@example.com")
    family_id = uuid.UUID(family)
    tables = [
        Base.metadata.tables[name]
        for name in _TABLES
        if "family_id" in Base.metadata.tables[name].c
    ]

    async def family_rows():
        async with db.SessionLocal() as session:
            return {
                table.name: set(
                    await session.execute(
                        select(*table.primary_key.columns).where(table.c.family_id == family_id)
                    )
                )
                for table in tables
            }

    before = await family_rows()
    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr("app.services.blobstore.get_blob_store", lambda: store)
    prepared = asyncio.Event()
    resume = asyncio.Event()
    original = data.prepare_portable_import

    async def park_preparation(*args, **kwargs):
        result = await original(*args, **kwargs)
        prepared.set()
        await resume.wait()
        return result

    monkeypatch.setattr(data, "prepare_portable_import", park_preparation)
    followups = []
    stage = tasks._stage

    def observe_followup(*args, **kwargs):
        followups.append((args, kwargs))
        return stage(*args, **kwargs)

    monkeypatch.setattr(tasks, "_stage", observe_followup)
    request = asyncio.create_task(
        client.post(
            f"/families/{family}/archive/import",
            files={"file": ("archive.zip", archive, "application/zip")},
            headers=_auth(token),
        )
    )
    try:
        await asyncio.wait_for(prepared.wait(), timeout=15)
        async with db.SessionLocal() as session:
            membership = await session.scalar(
                select(Membership).where(Membership.family_id == family_id)
            )
            assert membership.role == Role.owner
            membership.role = Role.member
            await session.commit()
    finally:
        resume.set()
    response = await asyncio.wait_for(request, timeout=15)
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "feature not available"}
    assert await family_rows() == before  # Includes fingerprints and durable jobs.
    assert not list(tmp_path.rglob("*.bin"))
    assert followups == []
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


async def test_canonical_measurement_does_not_replace_prepared_meal_images(db_session, monkeypatch):
    from app.services.image_sanitize import SanitizedImage

    member_id = str(uuid.uuid4())
    image = SanitizedImage(b"synthetic prepared jpeg", 1, 1)

    async def sanitize(raw, *, family_id):
        return image

    class Scanner:
        async def scan_if_warm(self, *args):
            pass

    monkeypatch.setattr(portable, "sanitize_image_sandboxed_async", sanitize)
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "format": "dossiermd.archive.v2",
                    "family": {"id": str(uuid.uuid4())},
                }
            ),
        )
        archive.writestr(
            "data/members.json",
            json.dumps(
                [
                    {"id": member_id, "display_name": "Synthetic"},
                ]
            ),
        )
        archive.writestr(
            "data/measurements.json",
            json.dumps(
                [
                    {
                        "member_id": member_id,
                        "metric_type": "blood_glucose",
                        "unit": "mg/dL",
                        "value": 90.091,
                        "measured_at": "2026-01-15T12:00:00+00:00",
                        "canonical_value": 5,
                        "canonical_unit": "mmol/L",
                        "canonical_version": 1,
                        "canonical_status": "ready",
                    }
                ]
            ),
        )
        archive.writestr(
            "data/food_entries.json",
            json.dumps(
                [
                    {
                        "member_id": member_id,
                        "logged_on": "2026-01-15",
                        "meal": "lunch",
                        "meal_photo_path": "meal-photos/synthetic.jpg",
                        "name": "Synthetic lunch",
                    }
                ]
            ),
        )
        archive.writestr("meal-photos/synthetic.jpg", b"synthetic raw photo")
    with await portable.prepare_portable_import(
        source.getvalue(), Scanner(), family_id=uuid.UUID(int=26)
    ) as prepared:
        seed = await seed_crypto_family(db_session)
        await db_session.commit()
        result = await portable.apply_portable_import(
            db_session,
            seed.family_id,
            prepared,
            Principal.worker("portable-test"),
            dispatcher=InlineDispatcher(),
            actor_user_id=uuid.uuid4(),  # a fixture family with no login (FK-free counter)
        )
        await db_session.commit()
        assert result.counts["measurements"] == result.counts["meal_photos"] == 1
