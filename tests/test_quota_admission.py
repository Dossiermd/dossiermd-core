"""One atomic quota core, typed refusals, actual-byte writers, all-or-nothing
bulk admission, no extra-family creation and the durable 20/user/UTC-day person bound.

Real HTTP/services over the SQLite test app; the concurrency proofs live in
``tests/test_quota_pg.py``. No mock of admission, usage or the family lock.
"""

from __future__ import annotations

import datetime
import json
import uuid
from datetime import UTC

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app import db
from app.config import get_settings
from app.models.document import Document
from app.models.exercise import WorkoutSession
from app.models.family import Family, FamilyMember, Membership
from app.models.quota import PersonCreationDaily
from app.schemas.quota import QUOTA_MESSAGES
from app.security.principal import Principal
from app.services.quota import admit_person_creation, admit_quota
from tests.test_quotas_taxonomy import _auth, _ctx, _set_quota

pytestmark = pytest.mark.security_foundation

_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00"
    b"\x00\x00\x00IEND\xaeB`\x82"
)


def _route(n: int) -> list[dict]:
    return [{"lat": 51.5 + i / 10_000, "lng": -0.12 + i / 10_000} for i in range(n)]


def _route_bytes(n: int) -> int:
    return len(json.dumps({"points": _route(n)}).encode())


async def _usage(unit_id: str) -> int:
    from app.services.quota import _storage_used

    async with db.SessionLocal() as s:
        return await _storage_used(s, uuid.UUID(unit_id))


async def _count(model, unit_id: str) -> int:
    async with db.SessionLocal() as s:
        return int(
            await s.scalar(
                select(func.count()).select_from(model).where(model.family_id == uuid.UUID(unit_id))
            )
        )


async def _user_id(client, token: str) -> uuid.UUID:
    return uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])


async def _seed_used(user_id: uuid.UUID, n: int, *, day: datetime.date | None = None) -> None:
    async with db.SessionLocal() as s:
        row = await s.get(PersonCreationDaily, (user_id, day or datetime.datetime.now(UTC).date()))
        if row is None:
            s.add(
                PersonCreationDaily(
                    actor_user_id=user_id,
                    utc_day=day or datetime.datetime.now(UTC).date(),
                    created_count=n,
                )
            )
        else:
            row.created_count = n
        await s.commit()


async def _counter(user_id: uuid.UUID, day: datetime.date | None = None) -> int:
    async with db.SessionLocal() as s:
        row = await s.get(PersonCreationDaily, (user_id, day or datetime.datetime.now(UTC).date()))
        return 0 if row is None else row.created_count


# --- The core and its refusal contract ---------------------------------------------


@pytest.mark.asyncio
async def test_person_quota_refusal_keeps_session(client):
    token, fid, _ = await _ctx(client, "quota-edge@example.com")
    await _set_quota(fid, seats=1)
    response = await client.post(
        f"/families/{fid}/members", headers=_auth(token), json={"display_name": "Parent"}
    )
    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "member_limit_reached",
        "message": QUOTA_MESSAGES["member_limit_reached"],
    }
    assert "retry-after" not in response.headers
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_storage_refusal_is_typed_413(client):
    token, fid, self_id = await _ctx(client, "quota-storage-typed@example.com")
    await _set_quota(fid, storage=10)
    response = await client.post(
        f"/families/{fid}/documents",
        data={"member_id": self_id, "document_type": "other"},
        files={"file": ("big.txt", b"this is more than ten bytes", "text/plain")},
        headers=_auth(token),
    )
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "storage_limit_reached"
    assert await _count(Document, fid) == 0
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_document_exact_fit_then_one_byte_over(client):
    token, fid, self_id = await _ctx(client, "quota-doc-exact@example.com")
    payload = b"exactly-twenty-bytes"
    await _set_quota(fid, storage=len(payload))
    ok = await client.post(
        f"/families/{fid}/documents",
        data={"member_id": self_id, "document_type": "other"},
        files={"file": ("a.txt", payload, "text/plain")},
        headers=_auth(token),
    )
    assert ok.status_code == 201, ok.text
    assert await _usage(fid) == len(payload)
    over = await client.post(
        f"/families/{fid}/documents",
        data={"member_id": self_id, "document_type": "other"},
        files={"file": ("b.txt", b"x", "text/plain")},
        headers=_auth(token),
    )
    assert over.status_code == 413
    assert await _count(Document, fid) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [-1, 1.0, True, None, "3"])
async def test_admit_quota_rejects_invalid_amounts(client, bad):
    _, fid, _ = await _ctx(client, f"quota-bad-{abs(hash(repr(bad)))}@example.com")
    async with db.SessionLocal() as s:
        for field in ("members", "users", "new_bytes", "replaced_bytes"):
            with pytest.raises(ValueError):
                await admit_quota(s, uuid.UUID(fid), **{field: bad})


@pytest.mark.asyncio
async def test_admit_quota_reads_fresh_limits_not_a_stale_family(client):
    """An unlimited family loaded in this session cannot shortcut a limit set elsewhere."""
    _, fid, _ = await _ctx(client, "quota-stale@example.com")
    async with db.SessionLocal() as s:
        family = await s.get(Family, uuid.UUID(fid))
        assert family.member_seats is None  # loaded as unlimited
        await _set_quota(fid, seats=1)  # another transaction limits it
        with pytest.raises(HTTPException) as exc:
            await admit_quota(s, uuid.UUID(fid), members=1)
        assert exc.value.status_code == 409
        assert exc.value.detail["code"] == "member_limit_reached"


@pytest.mark.asyncio
async def test_replacement_delta_and_shrink_above_reduced_quota(client):
    token, fid, self_id = await _ctx(client, "quota-replace@example.com")
    upload = await client.post(
        f"/families/{fid}/documents",
        data={"member_id": self_id, "document_type": "other"},
        files={"file": ("a.txt", b"0123456789", "text/plain")},
        headers=_auth(token),
    )
    assert upload.status_code == 201
    await _set_quota(fid, storage=5)  # now ABOVE quota
    async with db.SessionLocal() as s:
        # Same size and shrinking replacements are admitted above a reduced quota.
        await admit_quota(s, uuid.UUID(fid), new_bytes=10, replaced_bytes=10)
        await admit_quota(s, uuid.UUID(fid), new_bytes=3, replaced_bytes=10)
        with pytest.raises(HTTPException) as exc:
            await admit_quota(s, uuid.UUID(fid), new_bytes=11, replaced_bytes=10)
        assert exc.value.status_code == 413
        # An old charge larger than what is stored is an internal error, never credit.
        with pytest.raises(ValueError):
            await admit_quota(s, uuid.UUID(fid), new_bytes=0, replaced_bytes=11)
        # Removal is always admitted.
        await admit_quota(s, uuid.UUID(fid), new_bytes=0, replaced_bytes=10)


@pytest.mark.asyncio
async def test_size_columns_refuse_negative_values(client):
    """The validated >= 0 checks: a size can never act as credit."""
    from sqlalchemy.exc import IntegrityError

    _, fid, self_id = await _ctx(client, "quota-negative@example.com")
    async with db.SessionLocal() as s:
        member = await s.get(FamilyMember, uuid.UUID(self_id))
        member.photo_size_bytes = -100
        with pytest.raises(IntegrityError):
            await s.commit()


# --- Actual-byte writers and rollback-safe replacement ------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["db", "fs"])
async def test_route_create_charges_exact_bytes(client, backend, tmp_path, monkeypatch):
    from app.config import get_settings

    if backend == "fs":
        monkeypatch.setattr(get_settings(), "blob_backend", "fs")
        monkeypatch.setattr(get_settings(), "blob_fs_root", str(tmp_path / "blobs"))
    token, fid, self_id = await _ctx(client, f"quota-route-{backend}@example.com")
    body = {
        "member_id": self_id,
        "performed_on": "2026-10-01",
        "activity_type": "running",
        "route": _route(20),
        # A client-declared size has no influence on the charge.
        "route_size_bytes": 1,
    }
    await _set_quota(fid, storage=_route_bytes(20) - 1)
    refused = await client.post(
        f"/families/{fid}/workout-sessions", json=body, headers=_auth(token)
    )
    assert refused.status_code == 413, refused.text
    assert refused.json()["detail"]["code"] == "storage_limit_reached"
    assert await _count(WorkoutSession, fid) == 0
    if backend == "fs":
        assert not [p for p in (tmp_path / "blobs").rglob("*") if p.is_file()]
    await _set_quota(fid, storage=_route_bytes(20))
    ok = await client.post(f"/families/{fid}/workout-sessions", json=body, headers=_auth(token))
    assert ok.status_code == 201, ok.text
    assert await _usage(fid) == _route_bytes(20)


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["db", "fs"])
async def test_route_replacement_refusal_keeps_old_bytes(client, backend, tmp_path, monkeypatch):
    from app.config import get_settings

    if backend == "fs":
        monkeypatch.setattr(get_settings(), "blob_backend", "fs")
        monkeypatch.setattr(get_settings(), "blob_fs_root", str(tmp_path / "blobs"))
    token, fid, self_id = await _ctx(client, f"quota-route-replace-{backend}@example.com")
    body = {
        "member_id": self_id,
        "performed_on": "2026-10-01",
        "activity_type": "running",
        "route": _route(20),
    }
    created = await client.post(
        f"/families/{fid}/workout-sessions", json=body, headers=_auth(token)
    )
    assert created.status_code == 201
    sid = created.json()["id"]
    before_route = (
        await client.get(f"/families/{fid}/workout-sessions/{sid}/route", headers=_auth(token))
    ).json()
    files_before = sorted(str(p) for p in (tmp_path / "blobs").rglob("*") if p.is_file())
    # Exactly one spare byte over the old route: growth by two refuses.
    await _set_quota(fid, storage=_route_bytes(20) + 1)
    grown = await client.put(
        f"/families/{fid}/workout-sessions/{sid}",
        json={**body, "route": _route(21)},
        headers=_auth(token),
    )
    assert grown.status_code == 413, grown.text
    after_route = (
        await client.get(f"/families/{fid}/workout-sessions/{sid}/route", headers=_auth(token))
    ).json()
    assert after_route == before_route
    assert await _usage(fid) == _route_bytes(20)
    assert sorted(str(p) for p in (tmp_path / "blobs").rglob("*") if p.is_file()) == files_before
    # A shrinking replacement succeeds above the (reduced) quota and releases the old blob.
    await _set_quota(fid, storage=10)
    shrunk = await client.put(
        f"/families/{fid}/workout-sessions/{sid}",
        json={**body, "route": _route(5)},
        headers=_auth(token),
    )
    assert shrunk.status_code == 200, shrunk.text
    assert await _usage(fid) == _route_bytes(5)
    if backend == "fs":
        from app.services.blob_mutation import run_due_blob_deletes

        await run_due_blob_deletes()
        remaining = [p for p in (tmp_path / "blobs").rglob("*") if p.is_file()]
        assert len(remaining) == 1 and str(remaining[0]) not in files_before


@pytest.mark.asyncio
async def test_profile_photo_replacement_delta(client):
    token, fid, self_id = await _ctx(client, "quota-photo@example.com")
    first = await client.put(
        f"/families/{fid}/members/{self_id}/photo",
        files={"file": ("p.png", _PNG, "image/png")},
        headers=_auth(token),
    )
    assert first.status_code == 200, first.text
    assert await _usage(fid) == len(_PNG)
    # At quota: a same-size replacement fits, a larger one refuses and keeps the old photo.
    await _set_quota(fid, storage=len(_PNG))
    same = await client.put(
        f"/families/{fid}/members/{self_id}/photo",
        files={"file": ("p.png", _PNG, "image/png")},
        headers=_auth(token),
    )
    assert same.status_code == 200, same.text
    bigger = await client.put(
        f"/families/{fid}/members/{self_id}/photo",
        files={"file": ("p.png", _PNG + b"\x00" * 16, "image/png")},
        headers=_auth(token),
    )
    assert bigger.status_code == 413, bigger.text
    assert bigger.json()["detail"]["code"] == "storage_limit_reached"
    async with db.SessionLocal() as s:
        member = await s.get(FamilyMember, uuid.UUID(self_id))
        assert member.has_photo and member.photo_size_bytes == len(_PNG)


async def _stage(session, store, ref, data):
    from app.services.blob_mutation import stage_blob

    await stage_blob(
        session,
        store=store,
        ref=ref,
        data=data,
        family_id=uuid.uuid4(),
        column=FamilyMember.photo_storage_ref,
    )


@pytest.mark.asyncio
async def test_blob_mutation_savepoint_and_root_semantics(client, tmp_path, monkeypatch):
    from app.services.blob_mutation import (
        defer_blob_delete,
        mark_settle_owner,
        run_due_blob_deletes,
        settle_blob_writes,
    )
    from app.services.blobstore import FsBlobStore

    tmp_path = tmp_path / "blobs"
    monkeypatch.setattr(get_settings(), "blob_fs_root", str(tmp_path))
    store = FsBlobStore(str(tmp_path))
    await store.put("old.bin", b"old")
    async with db.SessionLocal() as s:
        mark_settle_owner(s)  # explicit-owner semantics (get_session)
        # Savepoint rollback drops only what it staged; the old ref survives.
        async with s.begin():
            try:
                async with s.begin_nested():
                    await _stage(s, store, "a.bin", b"a")
                    defer_blob_delete(s, backend="fs", ref="old.bin")
                    raise RuntimeError("refused")
            except RuntimeError:
                pass
            await _stage(s, store, "b.bin", b"b")
        await settle_blob_writes(s)
        await run_due_blob_deletes()
        names = sorted(p.name for p in tmp_path.iterdir() if p.is_file())
        assert names == ["b.bin", "old.bin"]
        # A root rollback deletes the new ref and keeps the old one.
        await s.begin()
        await _stage(s, store, "c.bin", b"c")
        defer_blob_delete(s, backend="fs", ref="old.bin")
        await s.rollback()
        await settle_blob_writes(s)
        await run_due_blob_deletes()
        names = sorted(p.name for p in tmp_path.iterdir() if p.is_file())
        assert names == ["b.bin", "old.bin"]
        # A root commit lets the old ref go.
        await s.begin()
        defer_blob_delete(s, backend="fs", ref="old.bin")
        await s.commit()
        await settle_blob_writes(s)
        await run_due_blob_deletes()
        assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["b.bin"]


@pytest.mark.asyncio
async def test_connector_quota_refusal_holds_the_cursor_and_counts_nothing(monkeypatch):
    from app.services import oauth_health
    from app.services.connector_ingest import PulledCounts
    from app.services.quota import quota_refusal
    from tests.test_connector_activity import workout

    class _Result:
        failures: list[str] = []

    async def persist(write):
        monkeypatch.setattr(oauth_health, "upsert_pulled_workout", write)
        async with db.SessionLocal() as s:
            await oauth_health._persist_one(
                s,
                result,
                counts,
                workout(),
                family_id=uuid.uuid4(),
                member_id=uuid.uuid4(),
                provider="oura",
                principal=Principal.worker("test"),
                cipher=None,
            )

    async def refused(*args, **kwargs):
        raise quota_refusal("storage_limit_reached")

    result, counts = _Result(), PulledCounts()
    result.failures = []
    await persist(refused)
    assert result.failures == ["workouts:quota"]
    assert (counts.created, counts.updated, counts.unchanged, counts.skipped) == (0, 0, 0, 0)

    async def other_http(*args, **kwargs):
        raise HTTPException(409, "busy")

    with pytest.raises(HTTPException):
        await persist(other_http)


# --- All-or-nothing bulk admission --------------------------------------------------


def _legacy_export(n: int) -> dict:
    from app.export.importer import EXPORT_FORMAT

    return {
        "format": EXPORT_FORMAT,
        "members": [{"id": f"m{i}", "display_name": f"P{i}"} for i in range(n)],
        "relationships": [
            {"from_member_id": "m0", "to_member_id": "m1", "relation_type": "parent"}
        ],
        "records": [],
    }


@pytest.mark.asyncio
async def test_legacy_import_at_the_last_seat_imports_nothing(client):
    token, fid, _ = await _ctx(client, "quota-legacy@example.com")
    await _set_quota(fid, seats=2)  # self + 1 remaining; the export carries two people
    refused = await client.post(
        f"/families/{fid}/import", json=_legacy_export(2), headers=_auth(token)
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "member_limit_reached"
    assert await _count(FamilyMember, fid) == 1
    await _set_quota(fid, seats=3)
    ok = await client.post(f"/families/{fid}/import", json=_legacy_export(2), headers=_auth(token))
    assert ok.status_code == 200, ok.text
    assert ok.json()["members"] == 2


@pytest.mark.asyncio
async def test_legacy_import_with_one_daily_allowance_left_imports_nothing(client):
    token, fid, _ = await _ctx(client, "quota-legacy-churn@example.com")
    user_id = await _user_id(client, token)
    await _seed_used(user_id, 19)
    refused = await client.post(
        f"/families/{fid}/import", json=_legacy_export(2), headers=_auth(token)
    )
    assert refused.status_code == 429, refused.text
    assert refused.json()["detail"]["code"] == "person_creation_limit"
    assert int(refused.headers["retry-after"]) > 0
    assert await _count(FamilyMember, fid) == 1
    assert await _counter(user_id) == 19


@pytest.mark.asyncio
async def test_import_growth_is_measured_from_what_was_written(client):
    """The aggregate admission counts the rows the import actually wrote, under one freeze."""
    from app.services.quota import admit_import_growth, quota_baseline

    _, fid, _ = await _ctx(client, "quota-growth@example.com")
    await _set_quota(fid, seats=2)
    family_id = uuid.UUID(fid)
    async with db.SessionLocal() as s:
        baseline = await quota_baseline(s, family_id)
        s.add_all([FamilyMember(family_id=family_id, display_name=f"Copy {i}") for i in range(2)])
        with pytest.raises(HTTPException) as exc:
            await admit_import_growth(s, baseline, actor_user_id=None, relocation=True)
        assert exc.value.detail["code"] == "member_limit_reached"
        await s.rollback()
    assert await _count(FamilyMember, fid) == 1


@pytest.mark.asyncio
async def test_person_producing_import_needs_an_initiating_login(client):
    from app.services.quota import PersonActorRequired, admit_import_growth, quota_baseline

    _, fid, _ = await _ctx(client, "quota-actor@example.com")
    family_id = uuid.UUID(fid)
    async with db.SessionLocal() as s:
        baseline = await quota_baseline(s, family_id)
        s.add(FamilyMember(family_id=family_id, display_name="Copy"))
        with pytest.raises(PersonActorRequired):
            await admit_import_growth(s, baseline, actor_user_id=None)
        await s.rollback()


# --- No extra-family creation -------------------------------------------------------


async def _family_effects(user_id: uuid.UUID) -> tuple[int, int, int]:
    async with db.SessionLocal() as s:
        families = await s.scalar(select(func.count()).select_from(Family))
        memberships = await s.scalar(
            select(func.count()).select_from(Membership).where(Membership.user_id == user_id)
        )
        people = await s.scalar(select(func.count()).select_from(FamilyMember))
        return int(families), int(memberships), int(people)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"name": "Another family"},
        {"name": "Another family", "purpose": "move_out", "allow_existing": True},
        {"name": "Another family", "is_personal": True, "purpose": "survivor"},
    ],
)
async def test_extra_family_refuses_before_provisioning(client, body):
    token, _, _ = await _ctx(client, f"quota-extra-{len(body)}@example.com")
    user_id = await _user_id(client, token)
    before = await _family_effects(user_id)
    response = await client.post(
        "/units",
        json={**body, "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert response.status_code in (409, 422), response.text
    if response.status_code == 409:
        assert response.json()["detail"]["code"] == "family_already_exists"
    assert await _family_effects(user_id) == before
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_direct_create_unit_default_refuses_an_existing_member(client):
    from app.models.user import User
    from app.services.units import create_unit

    token, _, _ = await _ctx(client, "quota-extra-direct@example.com")
    user_id = await _user_id(client, token)
    before = await _family_effects(user_id)
    async with db.SessionLocal() as s:
        user = await s.get(User, user_id)
        with pytest.raises(HTTPException) as exc:
            await create_unit(s, owner=user, name="Second", is_personal=False, self_member_name="X")
        assert exc.value.status_code == 409
        assert exc.value.detail["code"] == "family_already_exists"
        await s.rollback()
    assert await _family_effects(user_id) == before


@pytest.mark.asyncio
async def test_internal_purposes_are_checked_not_trusted(client):
    from app.models.user import User
    from app.services.units import UnitCreationPurpose, create_unit

    token, _, _ = await _ctx(client, "quota-purpose@example.com")
    user_id = await _user_id(client, token)
    async with db.SessionLocal() as s:
        user = await s.get(User, user_id)
        with pytest.raises(ValueError):  # a move-out destination is created empty
            await create_unit(
                s,
                owner=user,
                name="Dest",
                is_personal=True,
                self_member_name="X",
                purpose=UnitCreationPurpose.move_out,
            )
        with pytest.raises(ValueError):  # demo_seed is for demo logins only
            await create_unit(
                s,
                owner=user,
                name="Demo",
                is_personal=False,
                self_member_name=None,
                purpose=UnitCreationPurpose.demo_seed,
            )
        with pytest.raises(HTTPException):  # survivor still requires no membership
            await create_unit(
                s,
                owner=user,
                name="Survivor",
                is_personal=True,
                self_member_name="X",
                purpose=UnitCreationPurpose.survivor,
            )
        await s.rollback()


@pytest.mark.asyncio
async def test_existing_account_cannot_accept_into_a_second_family_typed(client):
    from app.services.quota import quota_refusal

    refusal = quota_refusal("family_already_exists")
    assert refusal.status_code == 409
    assert refusal.detail["message"] == QUOTA_MESSAGES["family_already_exists"]


# --- Durable 20/user/UTC-day person creation ---------------------------------------


@pytest.mark.asyncio
async def test_twenty_new_people_then_refusal_and_deletion_never_refunds(client):
    token, fid, _ = await _ctx(client, "churn-twenty@example.com")
    user_id = await _user_id(client, token)
    assert await _counter(user_id) == 1  # the registration self-person
    created = []
    for i in range(19):
        response = await client.post(
            f"/families/{fid}/members", json={"display_name": f"P{i}"}, headers=_auth(token)
        )
        assert response.status_code == 201, (i, response.text)
        created.append(response.json()["id"])
    assert await _counter(user_id) == 20
    refused = await client.post(
        f"/families/{fid}/members", json={"display_name": "One too many"}, headers=_auth(token)
    )
    assert refused.status_code == 429
    detail = refused.json()["detail"]
    assert detail["code"] == "person_creation_limit"
    assert detail["message"] == QUOTA_MESSAGES["person_creation_limit"]
    assert detail["retry_after_seconds"] == int(refused.headers["retry-after"])
    midnight = datetime.datetime.combine(
        datetime.datetime.now(UTC).date() + datetime.timedelta(days=1),
        datetime.time(),
        tzinfo=UTC,
    )
    wait = int(refused.headers["retry-after"])
    assert 0 < wait <= (midnight - datetime.datetime.now(UTC)).total_seconds() + 2
    # Deleting people never refunds the allowance; erasure itself is never limited.
    for member_id in created[:3]:
        deleted = await client.request(
            "DELETE",
            f"/families/{fid}/members/{member_id}",
            json={"password": "correct horse battery staple"},
            headers=_auth(token),
        )
        assert deleted.status_code == 202, deleted.text
    again = await client.post(
        f"/families/{fid}/members", json={"display_name": "After delete"}, headers=_auth(token)
    )
    assert again.status_code == 429
    assert await _counter(user_id) == 20
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_idempotent_replay_spends_nothing(client):
    token, fid, _ = await _ctx(client, "churn-replay@example.com")
    user_id = await _user_id(client, token)
    await _seed_used(user_id, 19)
    headers = {**_auth(token), "Idempotency-Key": str(uuid.uuid4())}
    first = await client.post(
        f"/families/{fid}/members", json={"display_name": "Kid"}, headers=headers
    )
    assert first.status_code == 201, first.text
    replay = await client.post(
        f"/families/{fid}/members", json={"display_name": "Kid"}, headers=headers
    )
    assert replay.status_code in (200, 201), replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert await _counter(user_id) == 20


@pytest.mark.asyncio
async def test_failed_seat_check_spends_no_allowance(client):
    token, fid, _ = await _ctx(client, "churn-seat-fail@example.com")
    user_id = await _user_id(client, token)
    await _set_quota(fid, seats=1)
    refused = await client.post(
        f"/families/{fid}/members", json={"display_name": "No seat"}, headers=_auth(token)
    )
    assert refused.status_code == 409
    assert await _counter(user_id) == 1


@pytest.mark.asyncio
async def test_named_invitation_person_spends_the_inviter_allowance(client):
    token, fid, _ = await _ctx(client, "churn-invite@example.com")
    user_id = await _user_id(client, token)
    await _seed_used(user_id, 20)
    refused = await client.post(
        f"/units/{fid}/invitations",
        json={"email": "invitee-churn@example.com", "role": "member", "name": "New person"},
        headers=_auth(token),
    )
    assert refused.status_code == 429, refused.text
    assert refused.json()["detail"]["code"] == "person_creation_limit"
    assert await _count(FamilyMember, fid) == 1


@pytest.mark.asyncio
async def test_utc_day_boundaries_and_users_are_independent(client):
    """UTC, not an account zone or DST, decides the day and the wait."""
    token, _, _ = await _ctx(client, "churn-boundary@example.com")
    other, _, _ = await _ctx(client, "churn-boundary-other@example.com")
    user_id, other_id = await _user_id(client, token), await _user_id(client, other)
    for before, after in (
        (
            datetime.datetime(2026, 3, 29, 23, 59, 59, tzinfo=UTC),
            datetime.datetime(2026, 3, 30, tzinfo=UTC),
        ),
        (
            datetime.datetime(2026, 10, 25, 23, 59, 59, tzinfo=UTC),
            datetime.datetime(2026, 10, 26, tzinfo=UTC),
        ),
    ):
        async with db.SessionLocal() as s:
            await admit_person_creation(s, actor_user_id=user_id, incoming=20, now=before)
            with pytest.raises(HTTPException) as exc:
                await admit_person_creation(s, actor_user_id=user_id, incoming=1, now=before)
            assert exc.value.status_code == 429
            assert exc.value.headers["Retry-After"] == "1"
            # The other login is untouched.
            await admit_person_creation(s, actor_user_id=other_id, incoming=1, now=before)
            # A non-UTC instant still lands on its UTC day (London BST / Kathmandu +05:45).
            kathmandu = datetime.timezone(datetime.timedelta(hours=5, minutes=45))
            with pytest.raises(HTTPException):
                await admit_person_creation(
                    s, actor_user_id=user_id, incoming=1, now=before.astimezone(kathmandu)
                )
            await admit_person_creation(s, actor_user_id=user_id, incoming=1, now=after)
            await s.commit()
        assert await _counter(user_id, before.date()) == 20
        assert await _counter(user_id, after.date()) == 1


@pytest.mark.asyncio
async def test_retry_after_at_noon_is_twelve_hours(client):
    token, _, _ = await _ctx(client, "churn-noon@example.com")
    user_id = await _user_id(client, token)
    noon = datetime.datetime(2026, 10, 19, 12, tzinfo=UTC)
    async with db.SessionLocal() as s:
        await admit_person_creation(s, actor_user_id=user_id, incoming=20, now=noon)
        with pytest.raises(HTTPException) as exc:
            await admit_person_creation(s, actor_user_id=user_id, incoming=1, now=noon)
        assert exc.value.headers["Retry-After"] == "43200"
        with pytest.raises(ValueError):
            await admit_person_creation(s, actor_user_id=user_id, incoming=-1, now=noon)
        with pytest.raises(ValueError):
            await admit_person_creation(
                s, actor_user_id=user_id, incoming=1, now=datetime.datetime(2026, 10, 19, 12)
            )
        # incoming=0 writes nothing.
        await admit_person_creation(s, actor_user_id=user_id, incoming=0, now=noon)


@pytest.mark.asyncio
async def test_erasure_and_survivor_recovery_are_never_churn_limited(client):
    token, fid, _ = await _ctx(client, "churn-survivor@example.com")
    user_id = await _user_id(client, token)
    await _seed_used(user_id, 20)
    refused = await client.post(
        f"/families/{fid}/members", json={"display_name": "Blocked"}, headers=_auth(token)
    )
    assert refused.status_code == 429
    erased = await client.post(
        f"/families/{fid}/erase",
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
        headers=_auth(token),
    )
    assert erased.status_code == 202, erased.text
    new_family_id = erased.json()["new_family_id"]
    assert new_family_id and new_family_id != fid
    async with db.SessionLocal() as s:
        survivor = await s.scalar(
            select(FamilyMember).where(
                FamilyMember.family_id == uuid.UUID(new_family_id), FamilyMember.is_self
            )
        )
        assert survivor is not None
    assert await _counter(user_id) == 20


@pytest.mark.asyncio
async def test_old_daily_counters_are_pruned_after_two_days(client):
    from app.services.retention import prune_person_creation_daily

    token, _, _ = await _ctx(client, "churn-prune@example.com")
    user_id = await _user_id(client, token)
    today = datetime.date(2026, 10, 19)
    for days_ago in (0, 1, 2, 3):
        await _seed_used(user_id, 5, day=today - datetime.timedelta(days=days_ago))
    async with db.SessionLocal() as s:
        removed = await prune_person_creation_daily(
            s, now=datetime.datetime(2026, 10, 19, 12, tzinfo=UTC)
        )
    assert removed == 1
    for days_ago, kept in ((0, 5), (1, 5), (2, 5), (3, 0)):
        assert await _counter(user_id, today - datetime.timedelta(days=days_ago)) == kept


# --- Worker sessions settle released/abandoned blobs -----------


@pytest.mark.asyncio
async def test_connector_resync_in_a_worker_session_releases_the_replaced_route(
    client, tmp_path, monkeypatch
):
    """A connector re-sync runs in a plain worker ``SessionLocal`` session (no get_session):
    the replaced route's ciphertext must still be deleted once the replacement commits."""
    from dataclasses import replace

    from app.config import get_settings
    from app.services.blob_mutation import run_due_blob_deletes
    from app.services.connector_activity import upsert_pulled_workout
    from tests.test_connector_activity import ids, workout

    root = tmp_path / "blobs"
    monkeypatch.setattr(get_settings(), "blob_backend", "fs")
    monkeypatch.setattr(get_settings(), "blob_fs_root", str(root))
    _, fid, self_id = await _ctx(client, "quota-resync-settle@example.com")
    first = replace(workout(), route_points=_route(20))
    async with db.SessionLocal() as session:
        assert await upsert_pulled_workout(session, workout=first, **ids(fid, self_id)) == "created"
        await session.commit()
    before = sorted(p for p in root.rglob("*") if p.is_file())
    assert len(before) == 1
    changed = replace(first, title="Changed upstream", route_points=_route(25))
    async with db.SessionLocal() as session:
        assert (
            await upsert_pulled_workout(session, workout=changed, **ids(fid, self_id)) == "updated"
        )
        await session.commit()
    await run_due_blob_deletes()
    after = sorted(p for p in root.rglob("*") if p.is_file())
    assert len(after) == 1 and after != before  # old ciphertext gone, only the new one left
    assert await _usage(fid) == _route_bytes(25)


@pytest.mark.asyncio
async def test_a_rolled_back_worker_session_deletes_its_staged_blob(tmp_path):
    from app.services.blob_mutation import drain_scheduled_settlements
    from app.services.blobstore import FsBlobStore

    store = FsBlobStore(str(tmp_path))
    async with db.SessionLocal() as s:
        await s.begin()
        await _stage(s, store, "new.bin", b"n")
        await s.rollback()
    await drain_scheduled_settlements()
    assert not [p for p in tmp_path.iterdir() if p.is_file()]


def test_server_quota_copy_matches_the_client_fixture():
    """The server's fixed sentences and statuses are the SAME bytes the
    web/Android/iOS twins pin (tests/fixtures/quota_messages_v1.json)."""
    from pathlib import Path

    from app.schemas.quota import QUOTA_STATUS

    fixture = json.loads(
        (Path(__file__).parent / "fixtures" / "quota_messages_v1.json").read_text("utf-8")
    )
    pinned = {row["code"]: (row["status"], row["message"]) for row in fixture["refusals"]}
    assert pinned == {code: (QUOTA_STATUS[code], QUOTA_MESSAGES[code]) for code in QUOTA_MESSAGES}
    assert set(QUOTA_STATUS) == set(QUOTA_MESSAGES)
