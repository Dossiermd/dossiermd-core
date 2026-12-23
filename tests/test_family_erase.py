"""Whole-family erasure (crypto-shred).

Real ASGI app over in-memory SQLite (conftest `client`), InlineDispatcher, FKs
enforced (``_enforce_sqlite_fks``) — an incomplete delete-ordering bug surfaces as an
IntegrityError here, not a silent leak.
"""

from __future__ import annotations

import pytest

from tests.capability_client import document_meta
from tests.claim_helpers import authorize_claim
from tests.erasure_helpers import _add_co_member, _add_member, _add_record, _auth, _ctx
from tests.quota_cases import legacy_second_family
from tests.window_counter import CountsInWindow


# ---------------------------------------------------------------------------
# Drift guard: every mapped table with `family_id` is swept or excluded.
# ---------------------------------------------------------------------------
def test_erase_sweeps_or_excludes_every_family_scoped_table():
    from app.models import Base
    from app.services.family_erase import ERASE_EXCLUDED_TABLES, _erase_tables

    swept = {t.name for t in _erase_tables()}
    unhandled = []
    for mapper in Base.registry.mappers:
        table = mapper.local_table
        if table is None or table.name == "families" or "family_id" not in table.c:
            continue
        if table.name in swept or table.name in ERASE_EXCLUDED_TABLES:
            continue
        unhandled.append(table.name)
    assert not unhandled, (
        "family-scoped tables neither swept by erase_family nor justified in "
        f"ERASE_EXCLUDED_TABLES: {sorted(unhandled)}"
    )
    assert set(ERASE_EXCLUDED_TABLES) <= set(Base.metadata.tables)


# ---------------------------------------------------------------------------
# Auth/authorization: IDOR anti-enumeration, owner-only, confirm, password.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_erase_preview_and_erase_404_for_non_member(client):
    _owner_token, unit_id = await _ctx(client, "owner1@example.com")
    outsider_token, _ = await _ctx(client, "outsider@example.com")

    preview = await client.get(f"/families/{unit_id}/erase-preview", headers=_auth(outsider_token))
    assert preview.status_code == 404, preview.text

    resp = await client.post(
        f"/families/{unit_id}/erase",
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
        headers=_auth(outsider_token),
    )
    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_erase_403_for_member_who_is_not_owner(client, *, mail):
    owner_token, unit_id = await _ctx(client, "owner2@example.com")
    member_token = await _add_co_member(
        client, owner_token, unit_id, "member2@example.com", mail=mail
    )

    preview = await client.get(f"/families/{unit_id}/erase-preview", headers=_auth(member_token))
    assert preview.status_code == 403, preview.text

    resp = await client.post(
        f"/families/{unit_id}/erase",
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
        headers=_auth(member_token),
    )
    assert resp.status_code == 403, resp.text


async def _factor_departure(client, operation, *, mail):
    from tests.test_auth_step_up import _factor
    from tests.test_twofa import _code

    email = "factor-cut-owner@example.com"
    token, unit_id = await _ctx(client, email)
    secret, _ = await _factor(email, "totp")
    body = {"password": "correct horse battery staple", "totp_code": _code(secret)}
    if operation in {"leave", "close"}:
        successor = await _add_co_member(
            client, token, unit_id, "factor-cut-heir@example.com", mail=mail
        )
        body.update(
            stays="everything",
            new_owner_user_id=(await client.get("/me", headers=_auth(successor))).json()["id"],
        )
    else:
        body["confirm"] = "DELETE"
    path = f"/families/{unit_id}/{operation}"
    if operation == "close":
        body = {
            "confirm": True,
            "password": "correct horse battery staple",
            "totp_code": _code(secret),
        }
        path = "/auth/close-account"
    return token, unit_id, email, path, body


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["leave", "erase", "close"])
async def test_departure_factor_checks_share_the_signin_budget(client, operation, *, mail):
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis

    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    token, unit_id, email, path, body = await _factor_departure(client, operation, mail=mail)
    signin = await client.post(
        "/auth/login", json={"email": email, "password": "correct horse battery staple"}
    )
    challenge = signin.json()["challenge"]
    for _ in range(5):
        refused = await client.post(
            "/auth/2fa/verify", json={"challenge": challenge, "code": "wrong-code"}
        )
        assert refused.status_code == 400, refused.text
    response = await client.post(path, headers=_auth(token), json=body)
    assert response.status_code == 429, response.text
    assert response.headers["Retry-After"]
    assert (
        await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    ).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["leave", "erase", "close"])
@pytest.mark.parametrize("outage", ["degraded", "error"])
async def test_departure_factor_storage_outage_cannot_cut_access(
    client, operation, outage, monkeypatch, *, mail
):
    from app.deps import get_redis, get_redis_degraded
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis

    class UnavailableRedis(MemoryRedis):
        async def eval(self, *args):
            raise TimeoutError("unavailable")

    token, unit_id, _, path, body = await _factor_departure(client, operation, mail=mail)
    store = UnavailableRedis() if outage == "error" else MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    app.dependency_overrides[get_redis_degraded] = lambda: outage == "degraded"
    if outage == "error":
        from unittest.mock import AsyncMock

        from app.services import ratelimit

        monkeypatch.setattr(
            ratelimit, "_auth_eval", AsyncMock(side_effect=ratelimit.security_store_unavailable())
        )
    response = await client.post(path, headers=_auth(token), json=body)
    assert response.status_code == 503, response.text
    assert response.headers["Retry-After"] == "5"
    assert (
        await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    ).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["leave", "erase", "close"])
async def test_departure_charges_a_valid_factor_only_once(
    client, operation, memory_auth_policy, *, mail
):
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis

    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    token, _, _, path, body = await _factor_departure(client, operation, mail=mail)
    response = await client.post(path, headers=_auth(token), json=body)
    assert response.status_code == 202, response.text
    purpose = {"leave": "family_leave", "erase": "family_erase", "close": "account_close"}[
        operation
    ]
    checks = [
        v[0]
        for k, v in memory_auth_policy.counters.items()
        if k.startswith(f"auth:v1:user:{purpose}:")
    ]
    assert checks == [1], "preflight and final consumption share one admitted check"


@pytest.mark.asyncio
@pytest.mark.parametrize("factor", ["totp", "different-code", "same-code"])
async def test_family_erase_consumes_recovery_before_signin_lock(
    client, monkeypatch, tmp_path, factor
):
    import json
    import uuid

    import app.db as db
    from app import deps
    from app.api import auth
    from app.config import get_settings
    from app.main import app
    from app.models.user import User
    from app.security import totp
    from tests.test_auth_step_up import _factor
    from tests.test_twofa import _code

    email = "erase-before-signin@example.com"
    token, unit_id = await _ctx(client, email)
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    secret, _ = await _factor(email, "totp")
    recovery = totp.generate_recovery_codes(2)
    hashes = [totp.hash_recovery_code(code) for code in recovery]
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        user.totp_recovery = json.dumps(hashes)
        await session.commit()
    # Admission uses client's explicit memory policy; never Redis or a production bypass.
    app.dependency_overrides[deps.get_redis] = lambda: None
    app.dependency_overrides[deps.get_redis_degraded] = lambda: False
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))
    signin = await client.post(
        "/auth/login", json={"email": email, "password": "correct horse battery staple"}
    )
    assert signin.status_code == 200, signin.text
    lock = auth.lock_credential_user

    async def erase_before_lock(session, target, **kwargs):
        # Ordered mutation at the lock boundary; PostgreSQL proves actual blocking.
        erased = await client.post(
            f"/families/{unit_id}/erase",
            headers=_auth(token),
            json={
                "password": "correct horse battery staple",
                "confirm": "DELETE",
                "totp_code": recovery[0],
            },
        )
        assert erased.status_code == 202, erased.text
        return await lock(session, target, **kwargs)

    monkeypatch.setattr(auth, "lock_credential_user", erase_before_lock)
    code = _code(secret) if factor == "totp" else recovery[0 if factor == "same-code" else 1]
    verified = await client.post(
        "/auth/2fa/verify", json={"challenge": signin.json()["challenge"], "code": code}
    )
    assert verified.status_code == (400 if factor == "same-code" else 200), verified.text
    if factor == "same-code":
        assert verified.json()["detail"] == "invalid code"
        assert "access_token" not in verified.json()
    else:
        assert verified.json()["access_token"]
    async with db.SessionLocal() as session:
        user = await session.get(User, user_id)
        assert user.is_active and user.token_version == 0
        assert json.loads(user.totp_recovery) == ([] if factor == "different-code" else [hashes[1]])
    profile = await client.get("/me", headers=_auth(token))
    assert profile.status_code == 200, profile.text
    assert profile.json()["units"][0]["id"] != unit_id


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["demote", "revoke"])
async def test_family_erase_rechecks_authority_after_the_family_lock(client, monkeypatch, change):
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.api import family_erase
    from app.models.erasure import ErasureRequest
    from app.models.family import Membership, Role
    from app.models.family_key import FamilyKey
    from app.models.user import User

    token, unit_id = await _ctx(client, "authority-cut-owner@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    original = family_erase.acquire_family_crypto_lock

    async def change_before_lock(session, family_id, **kwargs):
        async with db.SessionLocal() as competing:
            if change == "demote":
                membership = await competing.scalar(
                    select(Membership).where(
                        Membership.family_id == family_id, Membership.user_id == user_id
                    )
                )
                membership.role = Role.member
            else:
                (await competing.get(User, user_id)).token_version += 1
            await competing.commit()
        return await original(session, family_id, **kwargs)

    monkeypatch.setattr(family_erase, "acquire_family_crypto_lock", change_before_lock)
    response = await client.post(
        f"/families/{unit_id}/erase",
        headers=_auth(token),
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
    )
    assert response.status_code == (403 if change == "demote" else 401), response.text
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(unit_id)))
            is not None
        )
        assert await session.scalar(select(ErasureRequest.id)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("winner_finishes", [False, True])
async def test_concurrent_family_erasure_is_404(
    client, tmp_path, monkeypatch, winner_finishes, *, mail
):
    import uuid
    from unittest.mock import AsyncMock

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select

    import app.db as db
    from app.config import get_settings
    from app.main import app
    from app.models.audit import AuditAction, AuditLog
    from app.models.erasure import ErasureRequest, ErasureSideEffect
    from app.models.family import Family, Membership, Role
    from app.models.family_key import FamilyKey
    from app.services.erasure import cut
    from app.services.erasure.engine import run_due_erasures
    from app.tasks import InlineDispatcher

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))
    owner_token, unit_id = await _ctx(client, "concurrent-family@example.com")
    co_token = await _add_co_member(
        client, owner_token, unit_id, "concurrent-co@example.com", mail=mail
    )
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(owner_token))).json()["id"])
    family_id = uuid.UUID(unit_id)
    wake = AsyncMock()
    monkeypatch.setattr(InlineDispatcher, "wake_erasure", wake)
    new_request = cut.new_request
    winner_id = None
    replacements = {}
    competing = False
    duplicate_conflicts = []

    async def commit_competitor_after_validation(session, **kwargs):
        nonlocal winner_id, competing, replacements
        if not competing:
            # The endpoint has passed ownership, confirm, password and 2FA
            # validation before entering cut_family/new_request in this session.
            competing = True
            async with db.SessionLocal() as first:
                membership = (
                    await first.execute(
                        select(Membership).where(
                            Membership.family_id == family_id, Membership.user_id == owner_id
                        )
                    )
                ).scalar_one()
                assert membership.role == Role.owner
                winner = await cut.cut_family(
                    first, family_id, requested_by=owner_id, via="self", actor_id=str(owner_id)
                )
                winner_id = winner.request.id
                replacements = {r.user_id: r.new_family_id for r in winner.reprovisioned}
                assert len(replacements) == 2
                await first.commit()
        try:
            return await new_request(session, **kwargs)
        except LookupError as exc:
            duplicate_conflicts.append(exc)
            raise

    cut_family = cut.cut_family

    async def finish_winner_after_conflict(*args, **kwargs):
        try:
            return await cut_family(*args, **kwargs)
        except LookupError:
            # Complete the winner after the losing savepoint rolls back, before
            # the endpoint translates its structural conflict to 404.
            if winner_finishes:
                assert await run_due_erasures() == 1
            raise

    monkeypatch.setattr("app.api.family_erase.cut_family", finish_winner_after_conflict)
    monkeypatch.setattr(cut, "new_request", commit_competitor_after_validation)
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as erase_client:
        response = await erase_client.post(
            f"/families/{unit_id}/erase",
            json={"password": "correct horse battery staple", "confirm": "DELETE"},
            headers=_auth(owner_token),
        )
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "family not found"}
    assert len(duplicate_conflicts) == 1
    wake.assert_not_awaited()
    async with db.SessionLocal() as session:
        requests = (await session.execute(select(ErasureRequest))).scalars().all()
        assert [req.id for req in requests] == [winner_id]
        assert requests[0].status == ("completed" if winner_finishes else "accepted")
        expected_families = set(replacements.values())
        if not winner_finishes:
            expected_families.add(family_id)
        assert set((await session.execute(select(Family.id))).scalars()) == expected_families
        assert set(
            (await session.execute(select(Membership.user_id, Membership.family_id))).all()
        ) == set(replacements.items())
        assert (
            await session.execute(select(FamilyKey.id).where(FamilyKey.family_id == family_id))
        ).first() is None
        effects = (await session.execute(select(ErasureSideEffect))).scalars().all()
        assert [effect.request_id for effect in effects if effect.kind == "ledger_mirror"] == [
            winner_id
        ]
        assert {effect.request_id for effect in effects} == {winner_id}
        accepts = (
            (
                await session.execute(
                    select(AuditLog.resource).where(
                        AuditLog.family_id == family_id,
                        AuditLog.action == AuditAction.erasure_accept,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert accepts == [str(winner_id)]
    for token in (owner_token, co_token):
        me = await client.get("/me", headers=_auth(token))
        assert me.status_code == 200, me.text
        assert [unit["id"] for unit in me.json()["units"]] == [
            str(replacements[uuid.UUID(me.json()["id"])])
        ]
    second = await client.post(
        f"/families/{unit_id}/erase",
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
        headers=_auth(owner_token),
    )
    assert second.status_code == 404 and second.json() == response.json()


@pytest.mark.asyncio
async def test_family_cut_rolls_back_and_preserves_unrelated_integrity_error(client):
    import uuid

    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    import app.db as db
    from app.models.erasure import ErasureRequest
    from app.models.family import Family, Membership
    from app.models.family_key import FamilyKey
    from app.services.erasure.cut import cut_family

    owner_token, unit_id = await _ctx(client, "family-integrity@example.com")
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(owner_token))).json()["id"])
    family_id = uuid.UUID(unit_id)
    async with db.SessionLocal() as session:
        with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
            await cut_family(
                session,
                family_id,
                requested_by=owner_id,
                via="self",
                actor_id=str(owner_id),
                parent_id=uuid.uuid4(),
            )
        assert session.is_active
        assert (await session.execute(select(ErasureRequest))).first() is None
        assert (await session.get(Family, family_id)).erasure_requested_at is None
        assert (
            await session.execute(select(Membership.id).where(Membership.family_id == family_id))
        ).scalar_one() is not None
        assert (
            await session.execute(select(FamilyKey.id).where(FamilyKey.family_id == family_id))
        ).scalar_one() is not None


@pytest.mark.asyncio
async def test_erase_bad_confirm_400(client):
    owner_token, unit_id = await _ctx(client, "owner3@example.com")
    resp = await client.post(
        f"/families/{unit_id}/erase",
        json={"password": "correct horse battery staple", "confirm": "delete"},
        headers=_auth(owner_token),
    )
    assert resp.status_code == 400, resp.text


@pytest.mark.asyncio
async def test_erase_bad_password_400(client):
    owner_token, unit_id = await _ctx(client, "owner4@example.com")
    resp = await client.post(
        f"/families/{unit_id}/erase",
        json={"password": "wrong password entirely", "confirm": "DELETE"},
        headers=_auth(owner_token),
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == "current password is incorrect"


# ---------------------------------------------------------------------------
# The erase itself: isolation, FamilyKey gone, share link dead, co-member locked out.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_erase_preview_counts(client, *, mail):
    owner_token, unit_id = await _ctx(client, "owner5@example.com")
    await _add_co_member(client, owner_token, unit_id, "member5@example.com", mail=mail)
    alice = await _add_member(client, owner_token, unit_id, "Alice")
    await _add_record(client, owner_token, unit_id, alice["id"], "Condition-A")

    preview = await client.get(f"/families/{unit_id}/erase-preview", headers=_auth(owner_token))
    assert preview.status_code == 200, preview.text
    body = preview.json()
    # Owner's own "self" member + Alice.
    assert body["members"] == 2
    # Owner + the invited co-member.
    assert body["logins_affected"] == 2
    assert body["records"] == 1
    assert body["documents"] == 0
    assert body["shares_revoked"] == 0


@pytest.mark.asyncio
async def test_erase_deletes_family_leaves_other_families_intact(client, *, mail):
    owner_token, unit_id = await _ctx(client, "erase-owner@example.com")
    other_token, other_unit_id = await _ctx(client, "untouched-owner@example.com")

    co_token = await _add_co_member(client, owner_token, unit_id, "co-erase@example.com", mail=mail)
    alice = await _add_member(client, owner_token, unit_id, "Alice")
    grant = await authorize_claim(
        client, mail, co_token, unit_id, alice["id"], issuer=owner_token, adult_year=1990
    )
    claimed = await client.post(
        f"/families/{unit_id}/members/{alice['id']}/claim-self",
        headers=_auth(co_token),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    record = await _add_record(client, owner_token, unit_id, alice["id"], "Erased-Condition")
    other_bob = await _add_member(client, other_token, other_unit_id, "Bob")
    await _add_record(client, other_token, other_unit_id, other_bob["id"], "Untouched-Condition")

    # A document + a live share link, to check both are gone afterwards.
    files = {"file": ("note.txt", b"hello world", "text/plain")}
    upload = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": alice["id"], "document_type": "other"},
        files=files,
        headers=_auth(owner_token),
    )
    assert upload.status_code == 201, upload.text
    document_id = upload.json()[0]["id"]
    link = await client.post(
        f"/families/{unit_id}/documents/{document_id}/share-links",
        json={"expires_in_days": 14, "password_protect": False},
        headers=_auth(owner_token),
    )
    assert link.status_code == 201, link.text
    token = link.json()["token"]

    resp = await client.post(
        f"/families/{unit_id}/erase",
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
        headers=_auth(owner_token),
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["erased"] is True
    new_family_id = body["new_family_id"]
    assert new_family_id is not None
    assert new_family_id != unit_id

    # The other family's data is byte-for-byte intact.
    other_records = await client.get(
        f"/families/{other_unit_id}/records", headers=_auth(other_token)
    )
    assert other_records.status_code == 200, other_records.text
    assert [r["title"] for r in other_records.json()] == ["Untouched-Condition"]

    # No family-less accounts: the erased family is gone, but the owner's OWN token
    # still works and now resolves to exactly one family — the fresh, empty one
    # handed back in the response — with no re-login needed.
    me = await client.get("/me", headers=_auth(owner_token))
    assert me.status_code == 200, me.text
    me_units = {u["id"] for u in me.json()["units"]}
    assert me_units == {new_family_id}
    owner_members = await client.get(
        f"/families/{new_family_id}/members", headers=_auth(owner_token)
    )
    assert owner_members.status_code == 200, owner_members.text
    assert len(owner_members.json()) == 1  # just the fresh "self" member
    owner_new_records = await client.get(
        f"/families/{new_family_id}/records", headers=_auth(owner_token)
    )
    assert owner_new_records.json() == []

    # The co-member's login survives too, has lost access to the erased family, and
    # was likewise re-provisioned a fresh empty unit of their own (never the owner's
    # new one — each survivor gets their OWN unit).
    co_records = await client.get(f"/families/{unit_id}/records", headers=_auth(co_token))
    assert co_records.status_code == 403, co_records.text
    co_me = await client.get("/me", headers=_auth(co_token))
    assert co_me.status_code == 200, co_me.text
    co_units = {u["id"] for u in co_me.json()["units"]}
    assert len(co_units) == 1
    co_new_family_id = next(iter(co_units))
    assert co_new_family_id not in (unit_id, new_family_id)
    co_members = await client.get(f"/families/{co_new_family_id}/members", headers=_auth(co_token))
    assert co_members.status_code == 200, co_members.text
    assert len(co_members.json()) == 1

    # The share link is dead.
    meta = await document_meta(client, token)
    assert meta.status_code == 404, meta.text
    assert meta.json() == {"detail": {"code": "capability_unavailable"}}

    # The FamilyKey (the crypto-shred) is gone.
    import uuid

    from sqlalchemy import select

    import app.db as _db
    from app.models.family_key import FamilyKey

    async with _db.SessionLocal() as session:
        row = (
            await session.execute(
                select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(unit_id))
            )
        ).scalar_one_or_none()
        assert row is None

    # The erased family's record title never leaks into the untouched family's response.
    assert "Erased-Condition" not in other_records.text
    assert record["id"]  # sanity: the record actually existed before the erase


# ---------------------------------------------------------------------------
# close_account: sole-owner erase, shared-family untouched, password_required.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_close_account_erases_solely_owned_family(client):
    token, unit_id = await _ctx(client, "solo-close@example.com")
    alice = await _add_member(client, token, unit_id, "Alice")
    await _add_record(client, token, unit_id, alice["id"], "Solo-Condition")
    user_id = (await client.get("/me", headers=_auth(token))).json()["id"]

    # No password → password_required (older-client compat: a clear 400, not a
    # silently-skipped re-auth).
    resp = await client.post("/auth/close-account", json={"confirm": True}, headers=_auth(token))
    assert resp.status_code == 400, resp.text

    resp = await client.post(
        "/auth/close-account",
        json={
            "confirm": True,
            "password": "correct horse battery staple",
        },
        headers=_auth(token),
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["closed"] is True
    assert body["families_erased"] == 1

    # The old access token is dead (close-account bumps token_version) — the family
    # really is gone, not just the login deactivated.
    me = await client.get("/me", headers=_auth(token))
    assert me.status_code == 401, me.text

    # The FamilyKey (the crypto-shred) is gone.
    import uuid

    from sqlalchemy import select

    import app.db as _db
    from app.models.family_key import FamilyKey

    async with _db.SessionLocal() as session:
        row = (
            await session.execute(
                select(FamilyKey).where(FamilyKey.family_id == uuid.UUID(unit_id))
            )
        ).scalar_one_or_none()
        assert row is None

        # The closer is NOT re-provisioned a fresh unit (unlike the standalone erase
        # endpoint's owner) — they're deactivated, so "no family-less accounts"
        # deliberately skips them.
        from app.models.family import Membership

        memberships = (
            (
                await session.execute(
                    select(Membership).where(Membership.user_id == uuid.UUID(user_id))
                )
            )
            .scalars()
            .all()
        )
        assert memberships == []

    from app.models.user import User
    from app.services.erasure.engine import run_due_erasures

    # Inline dispatch completes the child and then the login before returning.
    async with _db.SessionLocal() as session:
        assert await session.get(User, uuid.UUID(user_id)) is None
    assert await run_due_erasures() == 0


@pytest.mark.asyncio
async def test_close_account_leaves_a_shared_family_untouched(client, *, mail):
    owner_token, unit_id = await _ctx(client, "shared-owner@example.com")
    co_token = await _add_co_member(
        client, owner_token, unit_id, "co-shared@example.com", mail=mail
    )
    co_id = (await client.get("/me", headers=_auth(co_token))).json()["id"]
    claimed = await _add_member(client, owner_token, unit_id, "Co")
    import uuid

    from sqlalchemy import select

    import app.db as _db
    from app.models.family import FamilyMember, Membership
    from app.models.user import User

    async with _db.SessionLocal() as session:
        person = await session.get(FamilyMember, uuid.UUID(claimed["id"]))
        person.user_id = uuid.UUID(co_id)
        await session.commit()
    alice = await _add_member(client, owner_token, unit_id, "Alice")
    await _add_record(client, owner_token, unit_id, alice["id"], "Shared-Condition")

    # The co-member (NOT the only login on this family) closes their account.
    resp = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=_auth(co_token),
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["families_erased"] == 0

    # The family and its data survive, owned by the remaining login.
    records = await client.get(f"/families/{unit_id}/records", headers=_auth(owner_token))
    assert records.status_code == 200, records.text
    assert [r["title"] for r in records.json()] == ["Shared-Condition"]
    async with _db.SessionLocal() as session:
        assert await session.get(User, uuid.UUID(co_id)) is None
        assert (
            await session.execute(select(Membership).where(Membership.user_id == uuid.UUID(co_id)))
        ).scalar_one_or_none() is None
        assert (await session.get(FamilyMember, uuid.UUID(claimed["id"]))).user_id is None


@pytest.mark.asyncio
async def test_close_without_choices_behaves_like_today(client, *, mail):
    from sqlalchemy import select

    import app.db as db
    from app.models.erasure import ErasureSideEffect

    owner, unit = await _ctx(client, "legacy-owner@example.com")
    closer = await _add_co_member(client, owner, unit, "legacy-closer@example.com", mail=mail)
    person = await _add_member(client, owner, unit, "Closer")
    grant = await authorize_claim(
        client, mail, closer, unit, person["id"], issuer=owner, adult_year=1990
    )
    claimed = await client.post(
        f"/families/{unit}/members/{person['id']}/claim-self",
        headers=_auth(closer),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    await _add_record(client, closer, unit, person["id"], "Kept condition")

    response = await client.post(
        "/auth/close-account", json={"confirm": True}, headers=_auth(closer)
    )
    assert response.status_code == 400, response.text
    assert (await client.get("/me", headers=_auth(closer))).status_code == 200
    response = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=_auth(closer),
    )
    assert response.status_code == 202, response.text
    assert response.json()["closed"] is True and response.json()["families_erased"] == 0
    assert (await client.get("/me", headers=_auth(closer))).status_code == 401
    records = (await client.get(f"/families/{unit}/records", headers=_auth(owner))).json()
    assert [r["title"] for r in records] == ["Kept condition"]
    people = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
    assert next(p for p in people if p["id"] == person["id"])["user_id"] is None
    roster = (await client.get(f"/families/{unit}/memberships", headers=_auth(owner))).json()
    assert len(roster) == 1 and roster[0]["role"] == "owner"
    notices = (await client.get(f"/families/{unit}/notifications", headers=_auth(owner))).json()
    assert [(n["kind"], n["member_id"]) for n in notices] == [("moved_out", person["id"])]
    async with db.SessionLocal() as session:
        assert (
            list(
                (
                    await session.execute(
                        select(ErasureSideEffect).where(ErasureSideEffect.kind == "notice")
                    )
                ).scalars()
            )
            == []
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", ["nothing", "placeholder", "placeholder_hereditary"])
async def test_close_with_nothing_choice_requires_password_and_removes_person(
    client, stays, *, mail
):
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.erasure import ErasureRequest

    owner, unit = await _ctx(client, "nothing-owner@example.com")
    closer = await _add_co_member(client, owner, unit, "nothing-closer@example.com", mail=mail)
    person = await _add_member(client, owner, unit, "Closer")
    grant = await authorize_claim(
        client, mail, closer, unit, person["id"], issuer=owner, adult_year=1990
    )
    claimed = await client.post(
        f"/families/{unit}/members/{person['id']}/claim-self",
        headers=_auth(closer),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    await _add_record(client, closer, unit, person["id"], "Removed condition")
    body = {"confirm": True, "shared_families": [{"family_id": unit, "stays": stays}]}
    missing = await client.post("/auth/close-account", json=body, headers=_auth(closer))
    assert missing.status_code == 400 and "password_required" in missing.json()["detail"]
    wrong = await client.post(
        "/auth/close-account", json={**body, "password": "wrong"}, headers=_auth(closer)
    )
    assert wrong.status_code == 400 and wrong.json()["detail"] == "current password is incorrect"
    assert (await client.get("/me", headers=_auth(closer))).status_code == 200
    accepted = await client.post(
        "/auth/close-account",
        json={**body, "password": "correct horse battery staple"},
        headers=_auth(closer),
    )
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["families_erased"] == 0
    people = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
    if stays == "nothing":
        assert person["id"] not in {p["id"] for p in people}
    else:
        retained = next(p for p in people if p["id"] == person["id"])
        assert retained["user_id"] is None and retained["display_name"] == "Closer"
    assert (await client.get(f"/families/{unit}/records", headers=_auth(owner))).json() == []
    async with db.SessionLocal() as session:
        child = (
            await session.execute(
                select(ErasureRequest).where(
                    ErasureRequest.parent_id == uuid.UUID(accepted.json()["request_id"])
                )
            )
        ).scalar_one()
        assert child.scope == "person" and child.options == {"stays": stays}
        assert child.status == "completed"


@pytest.mark.asyncio
async def test_close_preview_lists_erase_and_shared(client, *, mail):
    owner, sole = await _ctx(client, "preview-owner@example.com")
    extra = await _add_member(client, owner, sole, "Relative")
    await _add_record(client, owner, sole, extra["id"], "Condition")
    document = await client.post(
        f"/families/{sole}/documents",
        data={"member_id": extra["id"], "exclude_from_processing": "true"},
        files={"file": ("note.txt", b"preview document", "text/plain")},
        headers=_auth(owner),
    )
    assert document.status_code == 201, document.text
    shared = await legacy_second_family(client, owner, "Shared preview")
    co = await _add_co_member(client, owner, shared, "preview-co@example.com", mail=mail)
    co_id = (await client.get("/me", headers=_auth(co))).json()["id"]
    await _ctx(client, "preview-outsider@example.com")

    response = await client.get("/auth/close-account/preview", headers=_auth(owner))
    assert response.status_code == 200, response.text
    assert response.json() == {
        "erase": [
            {
                "family_id": sole,
                "name": "preview-owner's unit",
                "members": 2,
                "records": 1,
                "documents": 1,
            }
        ],
        "shared": [
            {
                "family_id": shared,
                "name": "Shared preview",
                "is_last_owner": True,
                "candidates": [
                    {"user_id": co_id, "display_name": "preview-co", "pending_role": None},
                ],
            }
        ],
    }
    co_preview = await client.get("/auth/close-account/preview", headers=_auth(co))
    assert co_preview.status_code == 200, co_preview.text
    owner_id = (await client.get("/me", headers=_auth(owner))).json()["id"]
    assert co_preview.json() == {
        "erase": [],
        "shared": [
            {
                "family_id": shared,
                "name": "Shared preview",
                "is_last_owner": False,
                "candidates": [
                    {"user_id": owner_id, "display_name": "preview-owner", "pending_role": None},
                ],
            }
        ],
    }
    assert (await client.get("/auth/close-account/preview")).status_code == 401

    promoted = await client.patch(
        f"/families/{shared}/memberships/{co_id}", json={"role": "owner"}, headers=_auth(owner)
    )
    assert promoted.status_code == 200, promoted.text
    preview = await client.get("/auth/close-account/preview", headers=_auth(owner))
    assert preview.json()["shared"][0]["is_last_owner"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stays", ["everything", "placeholder", "placeholder_hereditary", "nothing"]
)
async def test_close_explicit_last_owner_requires_and_transfers_ownership(client, stays, *, mail):
    owner, unit = await _ctx(client, "choice-owner@example.com")
    co = await _add_co_member(client, owner, unit, "choice-co@example.com", mail=mail)
    co_id = (await client.get("/me", headers=_auth(co))).json()["id"]
    body = {
        "confirm": True,
        "password": "correct horse battery staple",
        "shared_families": [{"family_id": unit, "stays": stays}],
    }
    missing = await client.post("/auth/close-account", json=body, headers=_auth(owner))
    assert missing.status_code == 422 and missing.json()["detail"] == "new_owner_required"
    assert (await client.get("/me", headers=_auth(owner))).status_code == 200
    body["shared_families"][0]["new_owner_user_id"] = co_id
    accepted = await client.post("/auth/close-account", json=body, headers=_auth(owner))
    assert accepted.status_code == 202, accepted.text
    roster = (await client.get(f"/families/{unit}/memberships", headers=_auth(co))).json()
    assert [(m["user_id"], m["role"]) for m in roster] == [(co_id, "owner")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid", ["outsider_family", "sole_family", "self", "outsider_user", "non_owner", "duplicate"]
)
async def test_close_rejects_invalid_shared_choices_without_changes(client, invalid, *, mail):
    owner, unit = await _ctx(client, "invalid-choice-owner@example.com")
    co = await _add_co_member(client, owner, unit, "invalid-choice-co@example.com", mail=mail)
    outsider, outsider_unit = await _ctx(client, "invalid-choice-outsider@example.com")
    owner_id = (await client.get("/me", headers=_auth(owner))).json()["id"]
    co_id = (await client.get("/me", headers=_auth(co))).json()["id"]
    outsider_id = (await client.get("/me", headers=_auth(outsider))).json()["id"]
    choice = {"family_id": unit, "stays": "everything", "new_owner_user_id": co_id}
    closer = owner
    if invalid == "outsider_family":
        choice["family_id"] = outsider_unit
    elif invalid == "sole_family":
        closer = outsider
        choice["family_id"] = outsider_unit
        choice["new_owner_user_id"] = None
    elif invalid == "self":
        choice["new_owner_user_id"] = owner_id
    elif invalid == "outsider_user":
        choice["new_owner_user_id"] = outsider_id
    elif invalid == "non_owner":
        closer = co
        choice["new_owner_user_id"] = owner_id
    response = await client.post(
        "/auth/close-account",
        json={
            "confirm": True,
            "password": "correct horse battery staple",
            "shared_families": [choice, choice] if invalid == "duplicate" else [choice],
        },
        headers=_auth(closer),
    )
    assert response.status_code == (403 if invalid == "non_owner" else 422), response.text
    for token in (owner, co, outsider):
        assert (await client.get("/me", headers=_auth(token))).status_code == 200
    roster = (await client.get(f"/families/{unit}/memberships", headers=_auth(owner))).json()
    assert {m["user_id"]: m["role"] for m in roster} == {owner_id: "owner", co_id: "member"}


@pytest.mark.asyncio
async def test_close_shared_data_removal_requires_totp(client, *, mail):
    from tests.test_twofa import _code

    owner, unit = await _ctx(client, "shared-totp-owner@example.com")
    closer = await _add_co_member(client, owner, unit, "shared-totp-closer@example.com", mail=mail)
    setup = await client.post("/auth/2fa/setup", headers=_auth(closer))
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    enabled = await client.post(
        "/auth/2fa/enable",
        json={"code": _code(secret), "current_password": "correct horse battery staple"},
        headers=_auth(closer),
    )
    assert enabled.status_code == 200, enabled.text
    closer = enabled.json()["session"]["access_token"]  # the enable ended the old pair
    body = {
        "confirm": True,
        "password": "correct horse battery staple",
        "shared_families": [{"family_id": unit, "stays": "nothing"}],
    }
    missing = await client.post("/auth/close-account", json=body, headers=_auth(closer))
    assert missing.status_code == 400 and missing.json()["detail"] == "two-factor code is required"
    assert (await client.get("/me", headers=_auth(closer))).status_code == 200
    accepted = await client.post(
        "/auth/close-account", json={**body, "totp_code": _code(secret)}, headers=_auth(closer)
    )
    assert accepted.status_code == 202, accepted.text
    roster = (await client.get(f"/families/{unit}/memberships", headers=_auth(owner))).json()
    assert len(roster) == 1 and roster[0]["role"] == "owner"


@pytest.mark.asyncio
async def test_close_choices_apply_per_shared_family(client, *, mail):
    owner, first = await _ctx(client, "per-family-owner@example.com")
    co_first = await _add_co_member(client, owner, first, "per-family-first@example.com", mail=mail)
    second = await legacy_second_family(client, owner, "Second shared family")
    co_second = await _add_co_member(
        client, owner, second, "per-family-second@example.com", mail=mail
    )
    choices = []
    for unit, co, stays in [
        (first, co_first, "placeholder_hereditary"),
        (second, co_second, "everything"),
    ]:
        owner_id = (await client.get("/me", headers=_auth(owner))).json()["id"]
        people = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
        person = next(p for p in people if p["user_id"] == owner_id)
        await _add_record(client, owner, unit, person["id"], "Non-hereditary")
        hereditary = await client.post(
            f"/families/{unit}/records",
            json={
                "member_id": person["id"],
                "record_type": "condition",
                "title": "Hereditary",
                "is_hereditary": True,
            },
            headers=_auth(owner),
        )
        assert hereditary.status_code == 201, hereditary.text
        co_id = (await client.get("/me", headers=_auth(co))).json()["id"]
        choices.append({"family_id": unit, "stays": stays, "new_owner_user_id": co_id})
    closed = await client.post(
        "/auth/close-account",
        json={
            "confirm": True,
            "password": "correct horse battery staple",
            "shared_families": choices,
        },
        headers=_auth(owner),
    )
    assert closed.status_code == 202, closed.text
    assert closed.json()["families_erased"] == 0
    first_records = (await client.get(f"/families/{first}/records", headers=_auth(co_first))).json()
    assert [r["title"] for r in first_records] == ["Hereditary"]
    second_records = (
        await client.get(f"/families/{second}/records", headers=_auth(co_second))
    ).json()
    assert {r["title"] for r in second_records} == {"Hereditary", "Non-hereditary"}


# ---------------------------------------------------------------------------
# External (fs-backed) blob cleanup — DM_BLOB_BACKEND=fs, mirroring
# tests/test_scaling_moveout.py::test_move_out_placeholder_deletes_offloaded_blob_files.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_erase_deletes_offloaded_blob_files(client, tmp_path, monkeypatch):
    """With DM_BLOB_BACKEND=fs the ciphertext lives on disk, not in the DB row —
    deleting the row alone would leave the file behind forever."""
    from app.services.blobstore import FsBlobStore

    blob_root = tmp_path / "blobs"
    store = FsBlobStore(str(blob_root))
    monkeypatch.setattr("app.services.documents.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)

    owner_token, unit_id = await _ctx(client, "blob-erase-owner@example.com")
    alice = await _add_member(client, owner_token, unit_id, "Alice")
    up = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": alice["id"], "document_type": "other"},
        files={"file": ("scan.txt", b"offloaded ciphertext source", "text/plain")},
        headers=_auth(owner_token),
    )
    assert up.status_code == 201, up.text
    assert [p for p in blob_root.rglob("*") if p.is_file()], (
        "the document blob should have been offloaded to the fs store"
    )

    resp = await client.post(
        f"/families/{unit_id}/erase",
        json={"password": "correct horse battery staple", "confirm": "DELETE"},
        headers=_auth(owner_token),
    )
    assert resp.status_code == 202, resp.text
    assert [p for p in blob_root.rglob("*") if p.is_file()] == []


@pytest.mark.asyncio
async def test_close_account_sole_owner_erase_deletes_offloaded_blob_files(
    client, tmp_path, monkeypatch
):
    """Same as above, via close_account's sole-owner auto-erase path — this is the
    path that used to skip the post-commit blob purge entirely."""
    from app.services.blobstore import FsBlobStore

    blob_root = tmp_path / "blobs"
    store = FsBlobStore(str(blob_root))
    monkeypatch.setattr("app.services.documents.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)

    token, unit_id = await _ctx(client, "blob-close-owner@example.com")
    alice = await _add_member(client, token, unit_id, "Alice")
    up = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": alice["id"], "document_type": "other"},
        files={"file": ("scan.txt", b"offloaded ciphertext source", "text/plain")},
        headers=_auth(token),
    )
    assert up.status_code == 201, up.text
    assert [p for p in blob_root.rglob("*") if p.is_file()], (
        "the document blob should have been offloaded to the fs store"
    )

    resp = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["families_erased"] == 1
    assert [p for p in blob_root.rglob("*") if p.is_file()] == []


# ---------------------------------------------------------------------------
# close_account's re-auth is a second password-guessing surface once the closer is
# a sole family owner — it must share the standalone erase endpoint's rate limit.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_close_account_rate_limits_password_reverify(client):
    from app.main import app

    class _FakeRedis(CountsInWindow):
        def __init__(self) -> None:
            self.counts: dict[str, int] = {}
            self.expiries: dict[str, int] = {}

        async def incr(self, key: str) -> int:
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key]

        async def expire(self, key: str, seconds: int, *, nx: bool = False) -> bool:
            if key not in self.counts or (nx and key in self.expiries):
                return False
            self.expiries[key] = seconds
            return True

    token, _unit_id = await _ctx(client, "rate-limited-close@example.com")
    fake = _FakeRedis()
    app.state.redis = fake
    try:
        for attempt in range(5):
            resp = await client.post(
                "/auth/close-account",
                json={"confirm": True, "password": "wrong password entirely"},
                headers=_auth(token),
            )
            assert resp.status_code == 400, (attempt, resp.text)
        sixth = await client.post(
            "/auth/close-account",
            json={"confirm": True, "password": "wrong password entirely"},
            headers=_auth(token),
        )
        assert sixth.status_code == 429, sixth.text
    finally:
        app.state.redis = None


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["erase", "close"])
async def test_family_erasure_deletes_offloaded_inbound_raw_after_commit(
    client, monkeypatch, tmp_path, operation
):
    import datetime
    from unittest.mock import AsyncMock

    from sqlalchemy import select

    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.models.inbound_mail import InboundAddress, InboundMessage, InboundStatus
    from app.services.blobstore import FsBlobStore
    from app.services.erasure.engine import run_due_erasures
    from app.services.erasure.outbox import run_due_side_effects
    from tests.inbound_mail_fixtures import plain_trusted_forward
    from tests.inbound_mail_helpers import PASSWORD, auth, deliver, only_item, setup_account

    blob_root = tmp_path / "blobs"
    store = FsBlobStore(str(blob_root))
    monkeypatch.setattr("app.services.inbound_mail.storage.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.inbound_mail.storage.blob_store_for", lambda backend: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)
    monkeypatch.setattr("app.tasks.InlineDispatcher.wake_erasure", AsyncMock())
    ctx = await setup_account(client, monkeypatch, "erase-inbound@example.com")
    await deliver(plain_trusted_forward(sender="fake@mail.example"), ctx.address)
    msg = await only_item(ctx.user_id)
    assert await store.get(msg.raw_storage_ref)
    path = f"/families/{ctx.unit_id}/erase" if operation == "erase" else "/auth/close-account"
    body = {"password": PASSWORD, "confirm": "DELETE" if operation == "erase" else True}
    resp = await client.post(path, json=body, headers=auth(ctx.token))
    assert resp.status_code == 202
    # Family erase collects at sweep time; login close tombstones and receipts at the cut.
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        assert row is not None, "the cut must retain blob source rows until the sweep"
        assert (await session.get(InboundAddress, msg.address_id)).enabled is False
        effects = list(
            await session.scalars(
                select(ErasureSideEffect).where(ErasureSideEffect.kind == "blob_delete")
            )
        )
        if operation == "close":
            assert row.status == InboundStatus.discarded
            assert row.raw_storage_ref is None
            assert [effect.payload for effect in effects] == [
                {"backend": "fs", "ref": msg.raw_storage_ref}
            ]
            assert str(effects[0].request_id) == resp.json()["request_id"]
        else:
            assert row.raw_storage_ref == msg.raw_storage_ref
            assert effects == []
    assert await store.get(msg.raw_storage_ref)
    assert (
        await deliver(plain_trusted_forward(sender="fake@mail.example"), ctx.address)
    ).accepted == 0
    now = datetime.datetime.now(datetime.UTC)
    assert await run_due_erasures(now=now) == 1
    if operation == "close":
        assert await run_due_erasures(now=now) == 1
    async with _db.SessionLocal() as session:
        assert await session.get(InboundMessage, msg.id) is None
        assert await session.get(InboundAddress, msg.address_id) is None
        [effect] = (
            await session.scalars(
                select(ErasureSideEffect).where(ErasureSideEffect.kind == "blob_delete")
            )
        ).all()
        assert effect.payload == {"backend": "fs", "ref": msg.raw_storage_ref}
        assert effect.completed_at is None
        effect_id = effect.id
    assert await store.get(msg.raw_storage_ref)
    assert await run_due_side_effects() >= 1
    async with _db.SessionLocal() as session:
        assert (await session.get(ErasureSideEffect, effect_id)).completed_at is not None
    assert not any(p.is_file() for p in blob_root.rglob("*"))


@pytest.mark.asyncio
async def test_family_erasure_rollback_keeps_offloaded_inbound_readable(
    client, monkeypatch, tmp_path
):
    import uuid

    from sqlalchemy import select

    import app.db as _db
    from app.models.erasure import ErasureSideEffect
    from app.models.inbound_mail import InboundMessage
    from app.services.blobstore import FsBlobStore
    from app.services.erasure.cut import new_request
    from app.services.erasure.outbox import run_due_side_effects
    from app.services.erasure.sweep import sweep_family
    from app.services.inbound_mail.storage import decrypt_raw
    from tests.inbound_mail_fixtures import plain_trusted_forward
    from tests.inbound_mail_helpers import deliver, only_item, setup_account

    store = FsBlobStore(str(tmp_path))
    monkeypatch.setattr("app.services.inbound_mail.storage.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.inbound_mail.storage.blob_store_for", lambda backend: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)
    ctx = await setup_account(client, monkeypatch, "erase-inbound-rollback@example.com")
    await deliver(plain_trusted_forward(sender="fake@mail.example"), ctx.address)
    msg = await only_item(ctx.user_id)
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        raw = await decrypt_raw(session, row, reason="test read")
        # Commit a request without cutting the key, so rollback can prove raw is decryptable.
        req = await new_request(
            session,
            scope="family",
            via="self",
            requested_by=ctx.user_id,
            target_family_id=uuid.UUID(ctx.unit_id),
        )
        await session.commit()
        counts = await sweep_family(session, uuid.UUID(ctx.unit_id), request_id=req.id)
        assert counts["inbound_messages"] == 1
        assert (
            await session.scalar(select(InboundMessage.id).where(InboundMessage.id == msg.id))
            is None
        )
        [effect] = (
            await session.scalars(
                select(ErasureSideEffect).where(ErasureSideEffect.kind == "blob_delete")
            )
        ).all()
        assert effect.payload == {"backend": "fs", "ref": msg.raw_storage_ref}
        assert effect.completed_at is None
        assert await store.get(msg.raw_storage_ref)
        await session.rollback()
    async with _db.SessionLocal() as session:
        row = await session.get(InboundMessage, msg.id)
        assert row.raw_storage_ref == msg.raw_storage_ref
        assert await decrypt_raw(session, row, reason="test read") == raw
        assert (
            await session.scalars(
                select(ErasureSideEffect).where(ErasureSideEffect.kind == "blob_delete")
            )
        ).all() == []
    await run_due_side_effects()
    assert await store.get(msg.raw_storage_ref)


@pytest.mark.asyncio
@pytest.mark.parametrize("shared_data", ["keep", "revoke"])
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize(
    "credentials,detail",
    [
        ({}, "password_required"),
        ({"password": "wrong"}, "current password is incorrect"),
    ],
)
async def test_shared_only_closure_always_reauthenticates(
    client, mail, shared_data, explicit, credentials, detail
):
    from tests.claim_helpers import claim_case, issue_grant, person_url
    from tests.erasure_helpers import committed_rows
    from tests.test_journal_visibility import _write

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    assert (
        await client.post(
            person_url(case) + "/claim-self",
            headers=_auth(case["claimant"]),
            json={"grant_token": grant["token"]},
        )
    ).status_code == 200
    await _write(client, case["claimant"], case["fid"], case["mid"])
    await mail.flush()
    before_mail = list(mail.sent)
    before = await committed_rows()
    body = {"confirm": True, "shared_data": shared_data, **credentials}
    if explicit:
        body["shared_families"] = [{"family_id": case["fid"], "stays": "everything"}]
    response = await client.post("/auth/close-account", headers=_auth(case["claimant"]), json=body)
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == detail
    assert await committed_rows() == before
    await mail.flush()
    assert mail.sent == before_mail
    assert (await client.get("/me", headers=_auth(case["claimant"]))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("membership_state", ["none", "inactive-survivor"])
async def test_closure_without_live_co_members_still_needs_password(client, mail, membership_state):
    import uuid

    from sqlalchemy import delete

    from app import db
    from app.models.family import Membership
    from app.models.user import User
    from tests.erasure_helpers import committed_rows

    token, fid = await _ctx(client, "empty-closure@example.com")
    if membership_state == "none":
        async with db.SessionLocal() as session:
            await session.execute(delete(Membership))
            await session.commit()
    else:
        survivor = await _add_co_member(
            client, token, fid, "inactive-survivor@example.com", mail=mail
        )
        uid = uuid.UUID((await client.get("/me", headers=_auth(survivor))).json()["id"])
        async with db.SessionLocal() as session:
            (await session.get(User, uid)).is_active = False
            await session.commit()
    before = await committed_rows()
    refused = await client.post("/auth/close-account", headers=_auth(token), json={"confirm": True})
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == "password_required"
    assert await committed_rows() == before
    accepted = await client.post(
        "/auth/close-account",
        headers=_auth(token),
        json={
            "confirm": True,
            "password": "correct horse battery staple",
        },
    )
    assert accepted.status_code == 202, accepted.text


@pytest.mark.asyncio
@pytest.mark.parametrize("factor", [None, "guaranteed-invalid-code"])
async def test_shared_only_closure_requires_enrolled_factor(client, mail, factor):
    from tests.erasure_helpers import committed_rows
    from tests.test_auth_step_up import _pat_factor

    owner, fid = await _ctx(client, "factor-shared-owner@example.com")
    token = await _add_co_member(client, owner, fid, "factor-shared-subject@example.com", mail=mail)
    headers = _auth(token)
    _, recovery = await _pat_factor(client, headers)
    token = headers["Authorization"].removeprefix("Bearer ")  # the enable's fresh pair
    before = await committed_rows()
    body = {"confirm": True, "password": "correct horse battery staple", "totp_code": factor}
    refused = await client.post("/auth/close-account", headers=_auth(token), json=body)
    assert refused.status_code == 400 and refused.json()["detail"] == (
        "two-factor code is required" if factor is None else "invalid two-factor code"
    )
    assert await committed_rows() == before
    accepted = await client.post(
        "/auth/close-account", headers=_auth(token), json={**body, "totp_code": recovery}
    )
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["families_erased"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["choice", "cut"])
async def test_closure_recovery_consumption_rolls_back(client, mail, monkeypatch, failure):
    from app.api import auth
    from app.services.erasure import login
    from tests.erasure_helpers import committed_rows
    from tests.test_auth_step_up import _pat_factor

    owner, fid = await _ctx(client, "rollback-shared-owner@example.com")
    token = await _add_co_member(
        client, owner, fid, "rollback-shared-subject@example.com", mail=mail
    )
    headers = _auth(token)
    _, recovery = await _pat_factor(client, headers)
    token = headers["Authorization"].removeprefix("Bearer ")  # the enable's fresh pair
    before = await committed_rows()
    body = {"confirm": True, "password": "correct horse battery staple", "totp_code": recovery}
    consumed = []
    original = auth.consume_mutation_reauthentication

    async def consume(*args, **kwargs):
        await original(*args, **kwargs)
        consumed.append(True)

    async def fail(*args, **kwargs):
        raise RuntimeError("cut rollback injection")

    with monkeypatch.context() as patch:
        patch.setattr(auth, "consume_mutation_reauthentication", consume)
        if failure == "choice":
            failed_body = {
                **body,
                "shared_families": [
                    {"family_id": "00000000-0000-0000-0000-000000000001", "stays": "everything"}
                ],
            }
        else:
            patch.setattr(login, "cut_login", fail)
            failed_body = body
        refused = await client.post("/auth/close-account", headers=_auth(token), json=failed_body)
        assert refused.status_code == (422 if failure == "choice" else 500), refused.text
    assert consumed == [True]
    assert await committed_rows() == before
    accepted = await client.post("/auth/close-account", headers=_auth(token), json=body)
    assert accepted.status_code == 202, accepted.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["password", "factor", "version", "expired", "purpose", "membership"]
)
async def test_closure_consumes_current_proof_before_cut(client, mail, monkeypatch, change):
    import dataclasses
    import datetime as dt
    import uuid

    from sqlalchemy import delete

    from app import db
    from app.api import auth
    from app.models.family import Membership
    from app.models.user import User
    from tests.erasure_helpers import committed_rows

    owner, fid = await _ctx(client, "changed-shared-owner@example.com")
    token = await _add_co_member(
        client, owner, fid, "changed-shared-subject@example.com", mail=mail
    )
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    original = auth.prepare_mutation_reauthentication
    expected = []

    async def change_after_proof(*args, **kwargs):
        proof = await original(*args, **kwargs)
        assert kwargs["purpose"] == "close_account"
        if change in {"password", "factor", "version", "membership"}:
            async with db.SessionLocal() as session:
                user = await session.get(User, uid)
                if change == "password":
                    user.password_hash += "changed"
                elif change == "factor":
                    user.totp_enabled = True
                elif change == "version":
                    user.token_version += 1
                else:
                    await session.execute(delete(Membership).where(Membership.user_id == uid))
                await session.commit()
        elif change == "expired":
            proof = dataclasses.replace(
                proof, verified_at=proof.verified_at - dt.timedelta(minutes=6)
            )
        else:
            proof = dataclasses.replace(proof, purpose="claim_grant")
        expected.append(await committed_rows())
        return proof

    monkeypatch.setattr(auth, "prepare_mutation_reauthentication", change_after_proof)
    response = await client.post(
        "/auth/close-account",
        headers=_auth(token),
        json={
            "confirm": True,
            "password": "correct horse battery staple",
            "shared_families": [{"family_id": fid, "stays": "everything"}],
        },
    )
    assert response.status_code == 409, response.text
    if change == "membership":
        assert response.json()["detail"]["code"] == "membership_changed"
    else:
        assert response.json()["detail"] == "reauthentication_required: confirm this action again"
    assert await committed_rows() == expected[0]


async def _mixed_closure_reauth_budget(client, mail, monkeypatch, store):
    from app.deps import get_redis
    from app.main import app
    from tests.claim_helpers import claim_case, person_url

    case = await claim_case(client, mail)
    app.dependency_overrides[get_redis] = lambda: store
    for attempt, operation in enumerate(
        ["password", "grant", "close", "password", "close", "close"], 1
    ):
        if operation == "password":
            path, body = (
                "/auth/change-password",
                {"current_password": "wrong", "new_password": "another strong password entirely"},
            )
        elif operation == "grant":
            path, body = (
                person_url(case) + "/claim-grants",
                {"current_password": "wrong", "claimant_user_id": case["uid"]},
            )
        else:
            path, body = "/auth/close-account", {"confirm": True, "password": "wrong"}
        response = await client.post(path, headers=_auth(case["owner"]), json=body)
        assert response.status_code == (429 if attempt == 6 else 400), response.text
        if attempt == 6:
            assert 0 < int(response.headers["Retry-After"]) <= 2
    assert (await client.get("/me", headers=_auth(case["owner"]))).status_code == 200


@pytest.mark.asyncio
async def test_functional_closure_shares_mutation_failure_budget(client, mail, monkeypatch):
    from tests.test_auth_step_up import MemoryRedis

    await _mixed_closure_reauth_budget(client, mail, monkeypatch, MemoryRedis())


@pytest.mark.pg
@pytest.mark.security_foundation
@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_closure_shares_mutation_failure_budget(pg_race, pg_client, mail, monkeypatch):
    import ipaddress
    import os
    import uuid

    from redis.asyncio import Redis

    redis_url = os.environ.get("DM_TEST_REDIS_URL")
    if not redis_url:
        pytest.fail("Explicit scratch Redis DM_TEST_REDIS_URL is required")
    transport = pg_client._transport
    peer = transport.client
    transport.client = (str(ipaddress.IPv6Address(uuid.uuid4().int)), 12345)
    try:
        async with Redis.from_url(redis_url) as store:
            await _mixed_closure_reauth_budget(pg_client, mail, monkeypatch, store)
    finally:
        transport.client = peer


async def _shared_closure_attempt_budget(client, mail, monkeypatch, store):
    from app.deps import get_redis
    from app.main import app
    from tests.claim_helpers import claim_case
    from tests.erasure_helpers import committed_rows

    case = await claim_case(client, mail)
    app.dependency_overrides[get_redis] = lambda: store
    before = await committed_rows()
    body = {
        "confirm": True,
        "password": "correct horse battery staple",
        "shared_families": [
            {"family_id": "00000000-0000-0000-0000-000000000001", "stays": "everything"}
        ],
    }
    for attempt in range(11):
        response = await client.post(
            "/auth/close-account", headers=_auth(case["claimant"]), json=body
        )
        assert response.status_code == (422 if attempt < 10 else 429), response.text
        if attempt == 10:
            assert 0 < int(response.headers["Retry-After"]) <= 60
    assert await committed_rows() == before


@pytest.mark.asyncio
async def test_functional_shared_closure_attempt_budget(client, mail, monkeypatch):
    from tests.test_auth_step_up import MemoryRedis

    await _shared_closure_attempt_budget(client, mail, monkeypatch, MemoryRedis())


@pytest.mark.pg
@pytest.mark.security_foundation
@pytest.mark.foundation_redis
@pytest.mark.asyncio
async def test_shared_closure_attempt_budget(pg_race, pg_client, mail, monkeypatch):
    import ipaddress
    import os
    import uuid

    from redis.asyncio import Redis

    redis_url = os.environ.get("DM_TEST_REDIS_URL")
    if not redis_url:
        pytest.fail("Explicit scratch Redis DM_TEST_REDIS_URL is required")
    transport = pg_client._transport
    peer = transport.client
    transport.client = (str(ipaddress.IPv6Address(uuid.uuid4().int)), 12345)
    try:
        async with Redis.from_url(redis_url) as store:
            await _shared_closure_attempt_budget(pg_client, mail, monkeypatch, store)
    finally:
        transport.client = peer


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["leave", "erase", "close"])
@pytest.mark.parametrize("credential", ["password", "missing_factor", "wrong_factor"])
async def test_departure_credential_refusal_preserves_session_and_counts_failure(
    client, mail, operation, credential, memory_auth_policy
):
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis

    token, _, _, path, body = await _factor_departure(client, operation, mail=mail)
    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    before = (await client.get("/me", headers=_auth(token))).json()
    if credential == "password":
        body["password"] = "incorrect"
        detail = "current password is incorrect"
    else:
        body["totp_code"] = None if credential == "missing_factor" else "invalid"
        detail = (
            "two-factor code is required"
            if credential == "missing_factor"
            else "invalid two-factor code"
        )
    response = await client.post(path, headers=_auth(token), json=body)
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == detail
    assert (await client.get("/me", headers=_auth(token))).json() == before
    from app.services.ratelimit import auth_account_key

    failure = memory_auth_policy.failures.get(auth_account_key(before["email"]))
    assert (failure["count"] if failure else 0) == (0 if credential == "missing_factor" else 1)


@pytest.mark.asyncio
async def test_departure_routes_share_failure_only_reauthentication_throttle(
    client, mail, memory_auth_policy
):
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis

    token, family, _, _, _ = await _factor_departure(client, "leave", mail=mail)
    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    before = (await client.get("/me", headers=_auth(token))).json()
    for attempt, operation in enumerate(["leave", "erase", "close", "leave", "erase", "close"], 1):
        body = {"password": "incorrect", "totp_code": "invalid", "stays": "everything"}
        path = f"/families/{family}/{operation}"
        if operation == "erase":
            body["confirm"] = "DELETE"
        elif operation == "close":
            body["confirm"] = True
            path = "/auth/close-account"
        response = await client.post(path, headers=_auth(token), json=body)
        assert response.status_code == (429 if attempt == 6 else 400), response.text
    assert response.headers["Retry-After"]
    from app.services.ratelimit import auth_account_key

    assert memory_auth_policy.failures[auth_account_key(before["email"])]["count"] == 5
    assert (await client.get("/me", headers=_auth(token))).json() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["family", "login"])
async def test_erased_identity_audit_evidence_can_still_be_repaired(client, scope):
    import uuid

    from app import db
    from app.models.audit import ActorType, AuditAction, AuditLog
    from app.models.family import Family
    from app.models.user import User
    from app.services.audit_repair import repair_audit_batch
    from tests.test_audit_repair import LINK, NOW, RESOURCE, seed_legacy

    token, unit = await _ctx(client, "audit-erasure@example.com")
    actor = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with db.SessionLocal() as session:
        row_id = await seed_legacy(session, uuid.UUID(int=5))
        row = await session.get(AuditLog, row_id)
        row.actor_id, row.family_id = actor, uuid.UUID(unit)
        row.updated_at = NOW
        await session.commit()
    path, payload = (
        (
            f"/families/{unit}/erase",
            {"confirm": "DELETE", "password": "correct horse battery staple"},
        )
        if scope == "family"
        else ("/auth/close-account", {"confirm": True, "password": "correct horse battery staple"})
    )
    response = await client.post(path, json=payload, headers=_auth(token))
    assert response.status_code == 202, response.text
    async with db.SessionLocal() as session:
        assert await session.get(Family, uuid.UUID(unit)) is None
        if scope == "login":
            assert await session.get(User, uuid.UUID(actor)) is None
        await session.rollback()
        result = await repair_audit_batch(session)
        assert result.processed == 1
    async with db.SessionLocal() as session:
        row = await session.get(AuditLog, row_id)
        assert row.id == row_id and row.actor_id == actor and row.actor_type == ActorType.user
        assert row.family_id == uuid.UUID(unit) and row.action == AuditAction.report_link_access
        assert (
            row.retention_class == "security"
            and row.created_at.replace(tzinfo=NOW.tzinfo)
            == row.updated_at.replace(tzinfo=NOW.tzinfo)
            == NOW
        )
        assert row.evidence_ids == [str(RESOURCE), str(LINK)]
        assert row.reason == "Legacy audit detail removed." and row.format_version == 1


@pytest.mark.asyncio
async def test_connection_code_authority_is_removed_by_synchronous_cut(client):
    import uuid

    from sqlalchemy import select

    import app.db as db
    from app.models.connection_code import ConnectionCode
    from app.services.erasure.cut import cut_family
    from tests.connection_code_support import mint_for

    token, unit_id = await _ctx(client, "code-cut@example.com")
    await mint_for(client, unit_id, _auth(token))
    async with db.SessionLocal() as session:
        assert await session.scalar(select(ConnectionCode.id)) is not None
        await cut_family(
            session, uuid.UUID(unit_id), requested_by=None, via="operator", actor_id="test"
        )
        assert await session.scalar(select(ConnectionCode.id)) is None
        # Roll back: this test proves the synchronous cut, without invoking a worker.
        await session.rollback()
