"""Keyed collection, meal-photo and route-import uploads.

A lost answer followed by Retry with the same key must answer with what the first attempt
stored — never a second collection, photo or workout, a second scan/parse dispatch or a
second quota charge — while a fresh key (or no key) keeps the old per-POST behaviour."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import delete, func, select

from app import db
from app.models import Base
from app.models.idempotency import IdempotencyKey
from tests.test_food_estimate import _jpeg_with_gps
from tests.test_idempotency import _auth, _ctx, _idem
from tests.test_workout_route import _GPX


@dataclass(frozen=True)
class UploadCase:
    kind: str
    suffix: str
    table: str
    counted: str  # module attribute whose calls are the stored side effect

    def form(self, member: str, changed: bool = False) -> dict[str, Any]:
        if self.kind == "collection":
            return {"member_id": member, "name": "Changed study" if changed else "W2B study"}
        if self.kind == "meal_photo":
            return {
                "member_id": member,
                "logged_on": "2026-10-17" if changed else "2026-10-16",
                "meal": "dinner" if changed else "lunch",
            }
        return {"member_id": member}

    def files(self, changed: bool = False) -> list[tuple[str, tuple[str, bytes, str]]]:
        if self.kind == "collection":
            count = 1 if changed else 2
            return [
                ("files", (f"IM{i:03d}.dcm", b"DICM" + bytes([i]) * 32, "application/dicom"))
                for i in range(count)
            ]
        if self.kind == "meal_photo":
            return [
                ("file", ("meal.jpg", _jpeg_with_gps(320 if changed else 400, 240), "image/jpeg"))
            ]
        gpx = _GPX.replace(b"Morning Run", b"Changed Run") if changed else _GPX
        return [("file", ("run.gpx", gpx, "application/gpx+xml"))]


CASES = [
    UploadCase(
        "collection", "collections", "document_collections", "app.api.documents._dispatch_stored"
    ),
    UploadCase(
        "meal_photo",
        "meal-photos",
        "meal_photos",
        "app.api.nutrition_estimate.apply_prepared_meal_photo",
    ),
    UploadCase(
        "route_import",
        "workout-sessions/import",
        "workout_sessions",
        "app.api.exercise.import_route_session",
    ),
]


async def _counts(case: UploadCase, family: str) -> tuple[int, int]:
    table = Base.metadata.tables[case.table]
    async with db.SessionLocal() as session:
        resources = await session.scalar(
            select(func.count()).select_from(table).where(table.c.family_id == uuid.UUID(family))
        )
        receipts = await session.scalar(
            select(func.count())
            .select_from(IdempotencyKey)
            .where(IdempotencyKey.endpoint == f"{case.kind}:{uuid.UUID(family).hex}")
        )
    return int(resources or 0), int(receipts or 0)


def _spy(monkeypatch, target: str) -> list[int]:
    module, name = target.rsplit(".", 1)
    import importlib

    owner = importlib.import_module(module)
    real = getattr(owner, name)
    calls: list[int] = []

    async def counted(*args, **kwargs):
        calls.append(1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(owner, name, counted)
    return calls


def _instants_as_utc(body: dict[str, Any]) -> dict[str, Any]:
    """SQLite drops the zone of a ``timestamptz`` read back (PostgreSQL keeps it), so a replay
    read from the database prints a UTC instant without its ``Z``. Same instant either way."""
    return {
        key: value[:-1]
        if isinstance(value, str) and key.endswith("_at") and value.endswith("Z")
        else value
        for key, value in body.items()
    }


async def _post(client, token, family, case, member, key, *, changed=False):
    headers = _auth(token) if key is None else _idem(token, key)
    return await client.post(
        f"/families/{family}/{case.suffix}",
        data=case.form(member, changed),
        files=case.files(changed),
        headers=headers,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda c: c.kind)
async def test_upload_response_loss_replays_the_stored_original(client, monkeypatch, case):
    token, family, member = await _ctx(client, f"w2b-g-{case.kind}@example.com")
    stored = _spy(monkeypatch, case.counted)
    first = await _post(client, token, family, case, member, f"w2b-g-{case.kind}-0001")
    assert first.status_code == 201, first.text
    # The answer was lost; Retry sends the same key. A changed body is never applied.
    for changed in (False, True):
        replay = await _post(
            client, token, family, case, member, f"w2b-g-{case.kind}-0001", changed=changed
        )
        assert replay.status_code == 201, replay.text
        assert _instants_as_utc(replay.json()) == _instants_as_utc(first.json())
    assert len(stored) == 1
    assert await _counts(case, family) == (1, 1)
    fresh = await _post(client, token, family, case, member, f"w2b-g-{case.kind}-0002")
    assert fresh.status_code == 201, fresh.text
    assert fresh.json()["id"] != first.json()["id"]
    assert await _counts(case, family) == (2, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda c: c.kind)
@pytest.mark.parametrize("key", [None, "invalid key"])
async def test_unkeyed_upload_keeps_per_post_behaviour(client, case, key):
    token, family, member = await _ctx(client, f"w2b-g-compat-{case.kind}@example.com")
    for _ in range(2):
        result = await _post(client, token, family, case, member, key)
        assert result.status_code == 201, result.text
    assert await _counts(case, family) == (2, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda c: c.kind)
async def test_the_key_of_a_deleted_upload_stores_it_again(client, case):
    token, family, member = await _ctx(client, f"w2b-g-delete-{case.kind}@example.com")
    first = await _post(client, token, family, case, member, f"w2b-g-del-{case.kind}")
    assert first.status_code == 201, first.text
    table = Base.metadata.tables[case.table]
    async with db.SessionLocal() as session:
        if case.kind == "collection":
            documents = Base.metadata.tables["documents"]
            await session.execute(
                delete(documents).where(documents.c.collection_id == uuid.UUID(first.json()["id"]))
            )
        await session.execute(delete(table).where(table.c.id == uuid.UUID(first.json()["id"])))
        await session.commit()
    again = await _post(client, token, family, case, member, f"w2b-g-del-{case.kind}")
    if case.kind == "collection":
        # Deleting a collection can keep its files, so its key is never used again.
        assert again.status_code == 404, again.text
        assert await _counts(case, family) == (0, 1)
        return
    assert again.status_code == 201, again.text
    assert again.json()["id"] != first.json()["id"]
    assert await _counts(case, family) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda c: c.kind)
async def test_foreign_member_is_refused_before_the_key_is_spent(client, case):
    token, family, _member = await _ctx(client, f"w2b-g-foreign-{case.kind}@example.com")
    _other_token, _other_family, other_member = await _ctx(
        client, f"w2b-g-foreign-other-{case.kind}@example.com"
    )
    refused = await _post(client, token, family, case, other_member, f"w2b-g-foreign-{case.kind}")
    assert refused.status_code == 404, refused.text
    assert await _counts(case, family) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda c: c.kind)
async def test_a_failed_commit_rolls_back_upload_and_receipt(client, monkeypatch, case):
    token, family, member = await _ctx(client, f"w2b-g-rollback-{case.kind}@example.com")
    module = {
        "collection": "app.api.documents",
        "meal_photo": "app.api.nutrition_estimate",
        "route_import": "app.api.exercise",
    }[case.kind]
    import importlib

    owner = importlib.import_module(module)
    target = case.counted.rsplit(".", 1)[1]
    real = getattr(owner, target)

    async def stored_then_fail(*args, **kwargs):
        await real(*args, **kwargs)
        raise RuntimeError("injected failure before commit")

    monkeypatch.setattr(owner, target, stored_then_fail)
    failed = await _post(client, token, family, case, member, f"w2b-g-rb-{case.kind}")
    assert failed.status_code == 500
    assert await _counts(case, family) == (0, 0)
    monkeypatch.setattr(owner, target, real)
    retried = await _post(client, token, family, case, member, f"w2b-g-rb-{case.kind}")
    assert retried.status_code == 201, retried.text
    assert await _counts(case, family) == (1, 1)


QUOTA_CASES = [case for case in CASES if case.kind in ("collection", "meal_photo")]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", QUOTA_CASES, ids=lambda c: c.kind)
async def test_a_quota_refusal_after_reserve_leaves_the_key_fresh(client, monkeypatch, case):
    """The quota check runs after the receipt is reserved. Its 413
    rolls the reservation back with everything else, so the same key later creates the upload
    instead of replaying a refusal or a receipt with no resource."""
    import uuid as _uuid

    from app import db as _db
    from app.models.family import Family

    token, family, member = await _ctx(client, f"w2b-g-quota-{case.kind}@example.com")

    async def quota(value):
        # A REAL limit (admission lives in the canonical writer, never faked).
        async with _db.SessionLocal() as s:
            row = await s.get(Family, _uuid.UUID(family))
            row.storage_quota_bytes = value
            await s.commit()

    await quota(1)
    refused = await _post(client, token, family, case, member, f"w2b-g-quota-{case.kind}")
    assert refused.status_code == 413, refused.text
    assert refused.json()["detail"]["code"] == "storage_limit_reached"
    assert await _counts(case, family) == (0, 0)
    await quota(None)
    created = await _post(client, token, family, case, member, f"w2b-g-quota-{case.kind}")
    assert created.status_code == 201, created.text
    assert await _counts(case, family) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module", "suffix"),
    [
        ("app.api.documents", "documents"),
        ("app.api.documents", "collections"),
        ("app.api.exercise", "workout-sessions/import"),
        ("app.api.measurement", "measurements/import"),
        ("app.api.measurement", "measurements/import/preview"),
    ],
)
async def test_an_upload_opens_no_key_before_it_lets_go_of_its_session(
    client, monkeypatch, module, suffix
):
    """That step rolls back, so the log entry of a key opened earlier would be lost."""
    import importlib

    from app.audit.log import record_audit
    from app.models.audit import AuditAction

    token, family, member = await _ctx(client, f"upload-key-{uuid.uuid4().hex[:8]}@example.com")
    owner = importlib.import_module(module)
    boundary = importlib.import_module("app.security.boundary")
    release = owner.release_upload_authority
    opened: list[AuditAction] = []
    before: list[list[AuditAction]] = []

    async def recorded(*args, **kwargs):
        opened.append(kwargs["action"])
        return await record_audit(*args, **kwargs)

    async def released(*args, **kwargs):
        before.append(list(opened))
        return await release(*args, **kwargs)

    monkeypatch.setattr(boundary, "record_audit", recorded)
    monkeypatch.setattr(owner, "release_upload_authority", released)
    field = "files" if suffix == "collections" else "file"
    await client.post(
        f"/families/{family}/{suffix}",
        data={"member_id": member, "name": "Study", "fmt": "csv"},
        files=[(field, ("run.gpx", _GPX, "application/gpx+xml"))],
        headers=_auth(token),
    )
    assert before == [[]]
