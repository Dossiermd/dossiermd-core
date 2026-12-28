"""Independent direct-claim authority and transactional authentication."""

import datetime as dt
import json
import uuid
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from app import db
from app.models.claim_grant import ClaimGrant
from app.services.share_link import hash_token
from tests.claim_helpers import (
    PASSWORD,
    add_claim_issuer,
    claim_case,
    issue_grant,
    link_claim_target,
    owner_factor,
    person_url,
)
from tests.erasure_helpers import _auth


@pytest.mark.asyncio
async def test_grant_is_hashed_bound_and_expires_in_24_hours(client, mail, monkeypatch):
    from app.services import claim_grants

    now = dt.datetime(2026, 10, 17, 12, tzinfo=dt.UTC)
    monkeypatch.setattr(claim_grants, "_now", lambda: now)
    case = await claim_case(client, mail)
    response = await client.post(
        person_url(case) + "/claim-grants",
        headers=_auth(case["owner"]),
        json={"claimant_user_id": case["uid"], "current_password": PASSWORD},
    )
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    grant = response.json()
    assert set(grant) == {"id", "token", "expires_at"}
    assert dt.datetime.fromisoformat(
        grant["expires_at"].replace("Z", "+00:00")
    ) == now + dt.timedelta(hours=24)
    async with db.SessionLocal() as session:
        row = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        assert row.token_hash == hash_token(grant["token"])
        assert row.token_hash != grant["token"]
        assert str(row.family_id) == case["fid"] and str(row.member_id) == case["mid"]
        assert str(row.claimant_user_id) == case["uid"]
        assert row.issuer_user_id != row.claimant_user_id
        assert row.consumed_at is None and row.revoked_at is None


@pytest.mark.asyncio
async def test_member_cannot_self_authorize_and_owner_cannot_name_themself(client, mail):
    case = await claim_case(client, mail)
    url = person_url(case) + "/claim-grants"
    body = {"claimant_user_id": case["uid"], "current_password": PASSWORD}
    assert (await client.post(url, headers=_auth(case["claimant"]), json=body)).status_code == 403
    oid = (await client.get("/me", headers=_auth(case["owner"]))).json()["id"]
    refusal = await client.post(
        url, headers=_auth(case["owner"]), json={**body, "claimant_user_id": oid}
    )
    assert refusal.status_code == 409
    assert refusal.json()["detail"]["code"] == "claim_unavailable"


@pytest.mark.asyncio
async def test_cancel_permissions_is_repeatable(client, mail):
    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    for _ in range(2):
        response = await client.delete(
            person_url(case) + "/claim-grants", headers=_auth(case["owner"])
        )
        assert response.status_code == 204
    async with db.SessionLocal() as session:
        row = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        assert row.revoked_at is not None and row.consumed_at is None


async def _rows():
    from sqlalchemy import select

    from app.models.audit import AuditLog
    from app.models.family import FamilyMember
    from app.models.journal import JournalEntry

    async with db.SessionLocal() as session:
        return (
            tuple(
                (r.id, r.user_id, r.journal_author_user_id, r.is_self, r.journal_visibility)
                for r in (await session.scalars(select(FamilyMember))).all()
            ),
            tuple(
                (r.id, r.action, r.reason) for r in (await session.scalars(select(AuditLog))).all()
            ),
            tuple(
                (r.id, r.consumed_at, r.revoked_at)
                for r in (await session.scalars(select(ClaimGrant))).all()
            ),
            tuple(
                (r.id, r.payload_ciphertext)
                for r in (await session.scalars(select(JournalEntry))).all()
            ),
        )


@pytest.mark.asyncio
async def test_claim_rechecks_device_after_waiting_for_family_lock(client, mail, monkeypatch):
    import asyncio

    from app.models.user import User
    from app.security.tokens import decode_token
    from app.services import units

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    email = (await client.get("/me", headers=_auth(case["claimant"]))).json()["email"]
    login = await client.post(
        "/auth/login",
        headers={"X-Device-Id": "claim-device-0001"},
        json={"email": email, "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    claims = decode_token(token, expected_type="access")
    entered, release = asyncio.Event(), asyncio.Event()
    original_lock = units.acquire_family_crypto_lock

    async def wait_for_family(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original_lock(*args, **kwargs)

    monkeypatch.setattr(units, "acquire_family_crypto_lock", wait_for_family)
    task = asyncio.create_task(
        client.post(
            person_url(case) + "/claim-self",
            headers=_auth(token),
            json={"grant_token": grant["token"]},
        )
    )
    try:
        async with asyncio.timeout(5):
            await entered.wait()
        revoked = await client.post(
            f"/me/devices/{claims['did']}/revoke", headers=_auth(case["claimant"])
        )
        assert revoked.status_code == 204, revoked.text
        async with db.SessionLocal() as session:
            user = await session.get(User, uuid.UUID(case["uid"]))
            assert user.token_version == claims["tv"]  # Per-device, not global sign-out.
        before = await _rows()
    finally:
        release.set()
    response = await task
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == "device_revoked"
    assert await _rows() == before  # Grant, person, journal and audit stay untouched.
    assert (await client.get("/me", headers=_auth(case["claimant"]))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "condition",
    [
        "member",
        "viewer",
        "pending_role",
        "foreign_claimant",
        "unverified_issuer",
        "unverified_claimant",
        "inactive_claimant",
        "pending_claimant",
        "owned",
        "unknown_age",
        "child_year",
        "child_dob",
        "contradictory",
        "sealed",
        "linked",
        "pending_person",
        "foreign_person",
        "absent_person",
    ],
)
async def test_mint_refuses_without_effect(client, mail, condition):
    from app.models.erasure import ErasureRequest
    from app.models.family import FamilyMember
    from app.models.journal import JournalEntry
    from app.models.user import User
    from tests.erasure_helpers import _ctx

    case = await claim_case(client, mail)
    actor = case["owner"]
    expected = 409
    async with db.SessionLocal() as session:
        claimant = await session.get(User, uuid.UUID(case["uid"]))
        member = await session.get(FamilyMember, uuid.UUID(case["mid"]))
        owner_id = uuid.UUID((await client.get("/me", headers=_auth(case["owner"]))).json()["id"])
        owner = await session.get(User, owner_id)
        if condition in ("member", "viewer", "pending_role"):
            actor = case["claimant"]
            expected = 403
        elif condition == "unverified_issuer":
            owner.email_verified_at = None
        elif condition == "unverified_claimant":
            claimant.email_verified_at = None
        elif condition == "inactive_claimant":
            claimant.is_active = False
        elif condition == "pending_claimant":
            session.add(
                ErasureRequest(
                    scope="login",
                    target_user_id=claimant.id,
                    requested_by=owner_id,
                    status="accepted",
                    requested_via="self",
                    accepted_at=dt.datetime.now(dt.UTC),
                    next_attempt_at=dt.datetime.now(dt.UTC),
                )
            )
        elif condition == "owned":
            member.user_id = owner_id
        elif condition == "unknown_age":
            member.birth_year = None
        elif condition == "child_year":
            member.birth_year = dt.datetime.now(dt.UTC).year - 10
        elif condition == "child_dob":
            member.birth_year = None
            member.birth_date = dt.date.today().replace(year=dt.date.today().year - 10)
        elif condition == "contradictory":
            member.birth_date = dt.date.today().replace(year=dt.date.today().year - 10)
        elif condition == "sealed":
            member.journal_author_user_id = owner_id
            session.add(
                JournalEntry(
                    family_id=member.family_id,
                    member_id=member.id,
                    entry_date=dt.date.today(),
                    payload_ciphertext=b"sealed",
                )
            )
        elif condition == "pending_person":
            member.erasure_requested_at = dt.datetime.now(dt.UTC)
            expected = 404
        await session.commit()
    if condition == "viewer":
        changed = await client.patch(
            f"/families/{case['fid']}/memberships/{case['uid']}",
            headers=_auth(case["owner"]),
            json={"role": "viewer"},
        )
        assert changed.status_code == 200, changed.text
    if condition == "pending_role":
        from tests.test_claim_self import _add_co_member

        actor = await _add_co_member(
            client,
            case["owner"],
            case["fid"],
            f"pending-admin-{uuid.uuid4().hex}@example.com",
            "admin",
            mail=mail,
        )
    if condition == "linked":
        await link_claim_target(client, case)
    if condition in ("foreign_claimant", "foreign_person"):
        other, fid = await _ctx(client, f"foreign-{uuid.uuid4().hex}@example.com")
        me = (await client.get("/me", headers=_auth(other))).json()
        if condition == "foreign_claimant":
            case["uid"] = me["id"]
        else:
            case["mid"] = (
                await client.get(f"/families/{fid}/members", headers=_auth(other))
            ).json()[0]["id"]
            expected = 404
    if condition == "absent_person":
        case["mid"] = str(uuid.uuid4())
        expected = 404
    before = await _rows()
    response = await client.post(
        person_url(case) + "/claim-grants",
        headers=_auth(actor),
        json={"claimant_user_id": case["uid"], "current_password": PASSWORD},
    )
    assert response.status_code == expected, response.text
    assert await _rows() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "password,code,detail",
    [
        (None, None, "password_required: send your current password to confirm"),
        ("wrong", "wrong", "current password is incorrect"),
        (PASSWORD, None, "two-factor code is required"),
        (PASSWORD, "wrong", "invalid two-factor code"),
    ],
)
async def test_bad_mint_authentication_changes_nothing(client, mail, password, code, detail):

    case = await claim_case(client, mail)
    await owner_factor(client, case)
    before = await _rows()
    response = await client.post(
        person_url(case) + "/claim-grants",
        headers=_auth(case["owner"]),
        json={"claimant_user_id": case["uid"], "current_password": password, "totp_code": code},
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == detail
    assert await _rows() == before


@pytest.mark.asyncio
async def test_recovery_factor_consumes_only_on_committed_mint(client, mail, monkeypatch):
    import json

    from app.api import auth as auth_api
    from app.models.user import User

    case = await claim_case(client, mail)
    _, code = await owner_factor(client, case)
    body = {"claimant_user_id": case["uid"], "current_password": PASSWORD, "totp_code": code}
    uid = uuid.UUID((await client.get("/me", headers=_auth(case["owner"]))).json()["id"])

    async def recovery():
        async with db.SessionLocal() as session:
            return (await session.get(User, uid)).totp_recovery

    before = await recovery()
    original = auth_api.consume_mutation_reauthentication

    async def fail_after_consumption(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError("rollback injection")

    with monkeypatch.context() as patch:
        patch.setattr(auth_api, "consume_mutation_reauthentication", fail_after_consumption)
        injected = await client.post(
            person_url(case) + "/claim-grants", headers=_auth(case["owner"]), json=body
        )
        assert injected.status_code == 500
    assert await recovery() == before
    assert (
        await client.post(
            person_url(case) + "/claim-grants", headers=_auth(case["owner"]), json=body
        )
    ).status_code == 201
    assert len(json.loads(await recovery())) == len(json.loads(before)) - 1
    replay = await client.post(
        person_url(case) + "/claim-grants", headers=_auth(case["owner"]), json=body
    )
    assert replay.status_code == 400, replay.text
    assert replay.json()["detail"] == "invalid two-factor code"


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["purpose", "password", "factor", "version", "expired"])
async def test_mutation_proof_rejects_changed_authority(client, mail, mutation, monkeypatch):
    from app.api import auth as auth_api
    from app.deps import CurrentUser
    from app.models.user import User
    from app.schemas import OwnerProofRequest
    from app.security.principal import Principal
    from tests.test_auth_step_up import PROOF, MemoryRedis

    case = await claim_case(client, mail)
    uid = uuid.UUID((await client.get("/me", headers=_auth(case["owner"]))).json()["id"])
    redis = MemoryRedis()
    monkeypatch.setattr("app.api.opaque_auth.check_credential_proof", AsyncMock(return_value=True))
    async with db.SessionLocal() as session:
        user = await session.get(User, uid)
        current = CurrentUser(user=user, principal=Principal.user(str(uid)))
        proof = await auth_api.prepare_mutation_reauthentication(
            session,
            current,
            request=Request({"type": "http", "headers": []}),
            totp_code=None,
            purpose="claim_grant",
            redis=redis,
            redis_degraded=False,
            owner_proof=OwnerProofRequest(**PROOF),
        )
        purpose = "claim_grant"
        if mutation == "purpose":
            purpose = "close_account"
        if mutation == "password":
            user.opaque_record = b"changed"
        if mutation == "factor":
            user.totp_enabled = True
        if mutation == "version":
            user.token_version += 1
        if mutation == "expired":
            from dataclasses import replace

            proof = replace(proof, verified_at=proof.verified_at - dt.timedelta(seconds=301))
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as refused:
            await auth_api.consume_mutation_reauthentication(
                user, proof, session=session, purpose=purpose, redis=redis, redis_degraded=False
            )
        assert refused.value.status_code == 409
        assert refused.value.detail == (
            "Your sign-in settings changed. Please try again."
            if mutation == "password"
            else "reauthentication_required: confirm this action again"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["mint", "revoke"])
async def test_functional_grant_budget_is_closed_and_precedes_effects(
    client, mail, operation, monkeypatch
):
    from scripts.route_policy import OperationKey
    from tests.route_policy_evidence import AdmissionEvidence, regression_node
    from tests.test_auth_step_up import MemoryRedis

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    node = regression_node.get()
    await _check_grant_budget(client, mail, operation, monkeypatch, MemoryRedis())
    key = OperationKey(
        "POST" if operation == "mint" else "DELETE",
        "/families/{family_id}/members/{member_id}/claim-grants",
    )
    expected = {("api", "claim.mutation", key)}
    if operation == "mint":
        expected.add(("api", "auth.claim_grant.account", key))
    assert expected <= evidence.observations[node]
    assert not evidence.violations


@pytest.mark.pg
@pytest.mark.security_foundation
@pytest.mark.foundation_redis
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["mint", "revoke"])
async def test_grant_budget_is_closed_and_precedes_effects(
    pg_race, pg_client, mail, operation, monkeypatch
):
    """Referenced strict evidence keeps real Redis and the family KDF lease."""
    import ipaddress
    import os

    from redis.asyncio import Redis

    redis_url = os.environ.get("DM_TEST_REDIS_URL")
    if not redis_url:
        pytest.fail("Explicit scratch Redis DM_TEST_REDIS_URL is required")
    transport = pg_client._transport
    peer = transport.client
    transport.client = (str(ipaddress.IPv6Address(uuid.uuid4().int)), 12345)
    try:
        async with Redis.from_url(redis_url) as store:
            await _check_grant_budget(pg_client, mail, operation, monkeypatch, store)
    finally:
        transport.client = peer


async def _check_grant_budget(client, mail, operation, monkeypatch, store):
    from app.api import units as units_api
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import PROOF

    # The proof itself is stood in for: starting 30 of them is a budget of its own.
    monkeypatch.setattr("app.api.opaque_auth.check_credential_proof", AsyncMock(return_value=True))
    work = []
    original_lock = units_api.acquire_family_crypto_lock

    async def counted_lock(*args, **kwargs):
        work.append("lock")
        return await original_lock(*args, **kwargs)

    case = await claim_case(client, mail)
    app.dependency_overrides[get_redis] = lambda: store
    monkeypatch.setattr(units_api, "acquire_family_crypto_lock", counted_lock)
    url = person_url(case) + "/claim-grants"

    async def request():
        if operation == "mint":
            return await client.post(
                url,
                headers=_auth(case["owner"]),
                json={"claimant_user_id": case["uid"], **PROOF},
            )
        return await client.delete(url, headers=_auth(case["owner"]))

    for _ in range(30):
        assert (await request()).status_code == (201 if operation == "mint" else 204)
    assert work == ["lock"] * 30
    before_work = list(work)
    before = await _rows()
    limited = await request()
    assert limited.status_code == 429 and limited.headers["retry-after"] == "60"
    assert limited.json()["detail"]["code"] == "rate_limited"
    assert await _rows() == before
    assert work == before_work
    app.dependency_overrides[get_redis] = lambda: None
    unavailable = await request()
    assert unavailable.status_code == 503 and unavailable.headers["retry-after"] == "5"
    assert await _rows() == before
    assert work == before_work


@pytest.mark.asyncio
async def test_claim_storage_lifecycle(client, mail, monkeypatch):
    from sqlalchemy import select

    from app.services.erasure.sweep import capability_tables, sweep_person_rows
    from app.services.retention import run_retention_sweep

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    now = dt.datetime.now(dt.UTC)
    async with db.SessionLocal() as session:
        original = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        ids = []
        for days in (29, 30, 31):
            row = ClaimGrant(
                family_id=original.family_id,
                member_id=original.member_id,
                issuer_user_id=original.issuer_user_id,
                claimant_user_id=original.claimant_user_id,
                token_hash=hash_token(str(days)),
                expires_at=now - dt.timedelta(days=days),
            )
            session.add(row)
            await session.flush()
            ids.append(row.id)
        await session.commit()
    counts = await run_retention_sweep(now=now)
    assert counts["claim_grants"] == 1
    assert (await run_retention_sweep(now=now))["claim_grants"] == 0
    async with db.SessionLocal() as session:
        assert set((await session.scalars(select(ClaimGrant.id))).all()) == {
            uuid.UUID(grant["id"]),
            *ids[:2],
        }
        assert "claim_grants" in {t.name for t in capability_tables()}
        await sweep_person_rows(
            session, uuid.UUID(case["fid"]), uuid.UUID(case["mid"]), keep_hereditary_records=False
        )
        await session.commit()
        assert not (await session.scalars(select(ClaimGrant.id))).all()


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["issuer", "claimant"])
async def test_login_deletion_removes_claim_authority(client, mail, target):
    from sqlalchemy import delete, select

    from app.models.user import User

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    async with db.SessionLocal() as session:
        row = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        uid = row.issuer_user_id if target == "issuer" else row.claimant_user_id
        # Exercise the common cascade-aware erasure delete, including history FKs.
        from app.services.erasure.sweep import delete_rows

        await delete_rows(session, delete(User).where(User.id == uid))
        await session.commit()
        assert not (await session.scalars(select(ClaimGrant.id))).all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [None, {}, {"grant_token": None}, {"grant_token": ""}, {"grant_token": "wrong"}]
)
async def test_old_or_unproven_claim_changes_nothing(client, mail, body):
    case = await claim_case(client, mail)
    headers = _auth(case["claimant"])
    roster = f"/families/{case['fid']}/members"
    before = (await client.get(roster, headers=headers)).json()
    response = await client.post(
        person_url(case) + "/claim-self",
        headers=headers,
        **({} if body is None else {"json": body}),
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "code": "claim_unavailable",
        "message": "This claim permission is missing or no longer available. Ask a family owner or admin for a new code.",
    }
    assert (await client.get(roster, headers=headers)).json() == before


@pytest.mark.asyncio
async def test_grant_claims_once_and_keeps_one_root(client, mail):
    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    response = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["user_id"] == case["uid"] and response.json()["is_self"] is True
    async with db.SessionLocal() as session:
        row = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        consumed = row.consumed_at
        assert consumed is not None
    replay = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "person_has_login"
    async with db.SessionLocal() as session:
        current_grant = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        assert current_grant.consumed_at == consumed
        assert current_grant.revoked_at is None

    cancelled = await client.delete(
        person_url(case) + "/claim-grants", headers=_auth(case["owner"])
    )
    assert cancelled.status_code == 204
    async with db.SessionLocal() as session:
        current_grant = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        assert current_grant.consumed_at == consumed and current_grant.revoked_at is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "patch", [{"birth_year": None}, {"birth_year": 1991}, {"birth_date": "1990-01-01"}]
)
async def test_any_age_evidence_change_revokes_outstanding_grant(client, mail, patch):
    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    edited = await client.patch(person_url(case), headers=_auth(case["owner"]), json=patch)
    assert edited.status_code == 200, edited.text
    response = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "claim_unavailable"
    assert (await client.get(person_url(case), headers=_auth(case["owner"]))).json()[
        "user_id"
    ] is None


@pytest.mark.asyncio
async def test_clearing_a_childs_year_does_not_allow_a_new_grant(client, mail):
    case = await claim_case(client, mail)
    child_year = dt.datetime.now(dt.UTC).year - 10
    for value in (child_year, None):
        edited = await client.patch(
            person_url(case), headers=_auth(case["owner"]), json={"birth_year": value}
        )
        assert edited.status_code == 200
        response = await client.post(
            person_url(case) + "/claim-grants",
            headers=_auth(case["owner"]),
            json={"claimant_user_id": case["uid"], "current_password": PASSWORD},
        )
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "claim_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "cancel",
        "expired",
        "wrong_claimant",
        "wrong_person",
        "wrong_family",
        "issuer_demote",
        "claimant_demote",
        "claimant_leave_rejoin",
        "unverified",
        "inactive",
        "pending_person",
        "pending_login",
        "busy",
        "sealed",
        "linked",
    ],
)
async def test_claim_rechecks_current_authority_and_rolls_back(client, mail, change, monkeypatch):
    from app.models.erasure import ErasureRequest
    from app.models.family import FamilyMember
    from app.models.user import User
    from tests.erasure_helpers import _add_record

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    headers = _auth(case["claimant"])
    expected = 409
    if change == "cancel":
        assert (
            await client.delete(person_url(case) + "/claim-grants", headers=_auth(case["owner"]))
        ).status_code == 204
    elif change == "issuer_demote":
        # A genuinely confirmed second owner demotes the issuer via the production endpoint.
        issuer = await add_claim_issuer(client, mail, case["owner"], case["fid"], role="owner")
        owner_id = (await client.get("/me", headers=_auth(case["owner"]))).json()["id"]
        response = await client.patch(
            f"/families/{case['fid']}/memberships/{owner_id}",
            headers=_auth(issuer),
            json={"role": "member"},
        )
        assert response.status_code == 200, response.text
    elif change == "claimant_demote":
        response = await client.patch(
            f"/families/{case['fid']}/memberships/{case['uid']}",
            headers=_auth(case["owner"]),
            json={"role": "viewer"},
        )
        assert response.status_code == 200, response.text
        expected = 403
    elif change == "busy":
        person = await client.post(
            f"/families/{case['fid']}/members",
            headers=_auth(case["owner"]),
            json={"display_name": "Existing profile", "birth_year": 1990},
        )
        # Give the claimant a real person with data through a first independent claim.
        other_case = {**case, "mid": person.json()["id"]}
        other_grant = await issue_grant(client, other_case)
        assert (
            await client.post(
                person_url(other_case) + "/claim-self",
                headers=headers,
                json={"grant_token": other_grant["token"]},
            )
        ).status_code == 200
        await _add_record(
            client, case["claimant"], case["fid"], other_case["mid"], "Existing history"
        )
    elif change == "linked":
        await link_claim_target(client, case)
    elif change == "claimant_leave_rejoin":
        email = (await client.get("/me", headers=headers)).json()["email"]
        response = await client.delete(
            f"/families/{case['fid']}/memberships/{case['uid']}", headers=_auth(case["owner"])
        )
        assert response.status_code == 204, response.text
        async with db.SessionLocal() as session:
            assert (await session.get(ClaimGrant, uuid.UUID(grant["id"]))).revoked_at is not None
        from tests.claim_helpers import advance_mail_budget_window

        advance_mail_budget_window(monkeypatch)
        invitation = await client.post(
            f"/units/{case['fid']}/invitations",
            headers=_auth(case["owner"]),
            json={"email": email, "role": "member"},
        )
        assert invitation.status_code == 201, invitation.text
        from tests.invitation_helpers import complete_invite_accept

        response = await complete_invite_accept(
            client, mail, headers=headers, body={"token": invitation.json()["token"]}
        )
        assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        row = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        member = await session.get(FamilyMember, uuid.UUID(case["mid"]))
        user = await session.get(User, uuid.UUID(case["uid"]))
        if change == "expired":
            row.expires_at = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)
        if change == "unverified":
            user.email_verified_at = None
        if change == "inactive":
            user.is_active = False
            expected = 401
        if change == "pending_person":
            member.erasure_requested_at = dt.datetime.now(dt.UTC)
            expected = 404
        if change == "pending_login":
            session.add(
                ErasureRequest(
                    scope="login",
                    target_user_id=user.id,
                    requested_by=user.id,
                    requested_via="self",
                    accepted_at=dt.datetime.now(dt.UTC),
                    next_attempt_at=dt.datetime.now(dt.UTC),
                )
            )
            expected = 409
        if change == "sealed":
            from app.models.journal import JournalEntry

            issuer = await session.get(User, row.issuer_user_id)
            member.journal_author_user_id = issuer.id
            session.add(
                JournalEntry(
                    family_id=member.family_id,
                    member_id=member.id,
                    entry_date=dt.date.today(),
                    payload_ciphertext=b"sealed",
                )
            )
        await session.commit()
    if change == "wrong_claimant":
        headers = _auth(case["owner"])
    if change == "wrong_person":
        person = await client.post(
            f"/families/{case['fid']}/members",
            headers=_auth(case["owner"]),
            json={"display_name": "Other adult", "birth_year": 1990},
        )
        case["mid"] = person.json()["id"]
    if change == "wrong_family":
        from tests.erasure_helpers import _ctx

        token, fid = await _ctx(client, f"other-{uuid.uuid4().hex}@example.com")
        case["fid"] = fid
        headers = _auth(token)
        expected = 404
    before = await _rows()
    response = await client.post(
        person_url(case) + "/claim-self", headers=headers, json={"grant_token": grant["token"]}
    )
    assert response.status_code == expected, response.text
    if change in ("busy", "sealed", "linked"):
        assert str(response.json()["detail"]).startswith(
            {"busy": "self_not_empty", "sealed": "person_reserved", "linked": "person_linked"}[
                change
            ]
        )
    assert await _rows() == before
    async with db.SessionLocal() as session:
        assert (await session.get(ClaimGrant, uuid.UUID(grant["id"]))).consumed_at is None


@pytest.mark.asyncio
@pytest.mark.parametrize("patch", [{"birth_year": 1990}, {"display_name": "Renamed"}])
async def test_noop_or_name_patch_keeps_grant(client, mail, patch):
    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    assert (
        await client.patch(person_url(case), headers=_auth(case["owner"]), json=patch)
    ).status_code == 200
    claimed = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    from sqlalchemy import select

    from app.models.family import FamilyMember

    async with db.SessionLocal() as session:
        members = (
            await session.scalars(
                select(FamilyMember).where(FamilyMember.family_id == uuid.UUID(case["fid"]))
            )
        ).all()
        assert sum(m.is_self for m in members) == 1
        assert not next(m for m in members if str(m.id) == case["mid"]).is_self


@pytest.mark.asyncio
@pytest.mark.parametrize("point", ["journal", "audit"])
async def test_claim_failure_rolls_back_all_identity_and_permission_writes(
    client, mail, monkeypatch, point
):
    from app.services import units

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    from tests.test_journal_visibility import _set_visibility, _write

    await _write(client, case["owner"], case["fid"], case["mid"], "Kept before claiming")
    shared = await _set_visibility(client, case["owner"], case["fid"], case["mid"], "family")
    assert shared.status_code == 200, shared.text
    before = await _rows()

    async def fail(*args, **kwargs):
        raise RuntimeError("claim rollback")

    monkeypatch.setattr(units, "claim_journal_for" if point == "journal" else "record_audit", fail)
    injected = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert injected.status_code == 500
    assert await _rows() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tz,now,adult",
    [
        ("Europe/London", "2026-03-28T23:30:00+00:00", False),
        ("Europe/London", "2026-03-29T23:30:00+00:00", True),
        ("Asia/Kathmandu", "2026-03-28T18:14:59+00:00", False),
        ("Asia/Kathmandu", "2026-03-28T18:15:00+00:00", True),
        ("UTC", "2026-02-28T12:00:00+00:00", False),
        ("UTC", "2026-03-01T00:00:00+00:00", True),
    ],
)
async def test_claim_age_calendar_and_leap_boundary(client, mail, monkeypatch, tz, now, adult):
    from app.models.family import FamilyMember
    from app.models.user import User
    from app.services import claim_grants

    case = await claim_case(client, mail)
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(case["mid"]))
        member.birth_year = None
        member.birth_date = dt.date(2008, 2, 29) if tz == "UTC" else dt.date(2008, 3, 29)
        user = await session.get(User, uuid.UUID(case["uid"]))
        user.timezone = tz
        await session.commit()
    monkeypatch.setattr(claim_grants, "_now", lambda: dt.datetime.fromisoformat(now))
    result = await client.post(
        person_url(case) + "/claim-grants",
        headers=_auth(case["owner"]),
        json={"claimant_user_id": case["uid"], "current_password": PASSWORD},
    )
    assert result.status_code == (201 if adult else 409), result.text
    if adult:
        claim = await client.post(
            person_url(case) + "/claim-self",
            headers=_auth(case["claimant"]),
            json={"grant_token": result.json()["token"]},
        )
        assert claim.status_code == 200, claim.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", ["claim", "accept", "graduate_no_connection", "graduate_connection"]
)
async def test_successful_identity_change_retires_other_grants(client, mail, operation):
    from tests.account_acceptance import valid_acceptance
    from tests.invitation_helpers import complete_invite_signup

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    second = await issue_grant(client, case)
    if operation == "claim":
        response = await client.post(
            person_url(case) + "/claim-self",
            headers=_auth(case["claimant"]),
            json={"grant_token": grant["token"]},
        )
        assert response.status_code == 200, response.text
    else:
        email = f"identity-{uuid.uuid4().hex}@example.com"
        if operation == "accept":
            url = f"/units/{case['fid']}/invitations"
            body = {"email": email, "role": "member", "member_id": case["mid"]}
            path = "/auth/register-and-accept"
        else:
            url = person_url(case) + "/graduation-invite"
            body = {
                "email": email,
                "retention": "full_copy",
                "create_connection": operation == "graduate_connection",
            }
            path = "/auth/register-and-graduate"
        invitation = await client.post(url, headers=_auth(case["owner"]), json=body)
        assert invitation.status_code == 201, invitation.text
        response = await complete_invite_signup(
            client,
            mail,
            path=path,
            body={
                "token": invitation.json()["token"],
                "password": PASSWORD,
                "country": "GB",
                "acceptance": valid_acceptance(),
            },
        )
        assert response.status_code == 201, response.text
    async with db.SessionLocal() as session:
        first = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        other = await session.get(ClaimGrant, uuid.UUID(second["id"]))
        assert (first.consumed_at is not None) == (operation == "claim")
        assert (first.revoked_at is None) == (operation == "claim")
        assert other.revoked_at is not None and other.consumed_at is None
    if operation == "graduate_no_connection":
        old = await client.post(
            person_url(case) + "/claim-self",
            headers=_auth(case["claimant"]),
            json={"grant_token": grant["token"]},
        )
        assert old.status_code == 409 and old.json()["detail"]["code"] == "claim_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "initial,patch",
    [
        ({"birth_year": None, "birth_date": "1990-01-01"}, {"birth_date": None}),
        ({"birth_year": 1990, "birth_date": "1990-01-01"}, {"birth_date": None}),
        ({"birth_year": 1990, "birth_date": "1990-01-01"}, {"birth_year": None}),
    ],
)
async def test_clearing_either_age_field_revokes_even_if_other_remains(
    client, mail, initial, patch
):
    case = await claim_case(client, mail)
    assert (
        await client.patch(person_url(case), headers=_auth(case["owner"]), json=initial)
    ).status_code == 200
    grant = await issue_grant(client, case)
    assert (
        await client.patch(person_url(case), headers=_auth(case["owner"]), json=patch)
    ).status_code == 200
    refused = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "claim_unavailable"


@pytest.mark.asyncio
async def test_expiry_is_unavailable_at_exact_boundary(client, mail, monkeypatch):
    from app.services import claim_grants

    now = dt.datetime.now(dt.UTC)
    case = await claim_case(client, mail)
    monkeypatch.setattr(claim_grants, "_now", lambda: now)
    grant = await issue_grant(client, case)
    monkeypatch.setattr(claim_grants, "_now", lambda: now + dt.timedelta(hours=24))
    refused = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "claim_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["person", "family"])
async def test_erasure_removes_live_claim_authority(client, mail, scope, tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))
    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    if scope == "person":
        result = await client.request(
            "DELETE",
            person_url(case),
            json={"password": "correct horse battery staple"},
            headers=_auth(case["owner"]),
        )
    else:
        result = await client.post(
            f"/families/{case['fid']}/erase",
            headers=_auth(case["owner"]),
            json={"password": PASSWORD, "confirm": "DELETE"},
        )
    assert result.status_code == 202, result.text
    async with db.SessionLocal() as session:
        assert await session.get(ClaimGrant, uuid.UUID(grant["id"])) is None


@pytest.mark.asyncio
async def test_direct_service_rejects_stale_authenticated_version(client, mail):
    from fastapi import HTTPException
    from sqlalchemy import update

    from app.models.user import User
    from app.services.units import claim_self_member

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    async with db.SessionLocal() as stale:
        user = await stale.get(User, uuid.UUID(case["uid"]))
        async with db.SessionLocal() as writer:
            await writer.execute(
                update(User).where(User.id == user.id).values(token_version=User.token_version + 1)
            )
            await writer.commit()
        with pytest.raises(HTTPException) as refusal:
            await claim_self_member(
                stale,
                family_id=uuid.UUID(case["fid"]),
                member_id=uuid.UUID(case["mid"]),
                user=user,
                grant_token=grant["token"],
            )
        assert refusal.value.status_code == 401
        await stale.rollback()
    async with db.SessionLocal() as observer:
        assert (await observer.get(ClaimGrant, uuid.UUID(grant["id"]))).consumed_at is None


@pytest.mark.asyncio
async def test_family_cut_removes_grants_before_worker_sweep(client, mail):
    from app.models.family import Family
    from app.services.erasure.cut import cut_family

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    uid = uuid.UUID((await client.get("/me", headers=_auth(case["owner"]))).json()["id"])
    async with db.SessionLocal() as session:
        await cut_family(
            session, uuid.UUID(case["fid"]), requested_by=uid, via="owner", actor_id=str(uid)
        )
        assert await session.get(ClaimGrant, uuid.UUID(grant["id"]), populate_existing=True) is None
        assert await session.get(Family, uuid.UUID(case["fid"])) is not None
        await session.rollback()


@pytest.mark.asyncio
@pytest.mark.parametrize("actor", ["issuer", "claimant"])
async def test_role_cycle_never_revives_old_permission(client, mail, actor):
    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    if actor == "issuer":
        owner = await add_claim_issuer(client, mail, case["owner"], case["fid"], role="owner")
        uid = (await client.get("/me", headers=_auth(case["owner"]))).json()["id"]
        roles = ("member", "owner")
    else:
        owner = case["owner"]
        uid = case["uid"]
        roles = ("viewer", "member")
    for role in roles:
        result = await client.patch(
            f"/families/{case['fid']}/memberships/{uid}", headers=_auth(owner), json={"role": role}
        )
        assert result.status_code == 200, result.text
    result = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert result.status_code == 409 and result.json()["detail"]["code"] == "claim_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["mint", "revoke"])
async def test_unavailable_targets_cannot_bypass_grant_admission(
    client, mail, operation, monkeypatch
):
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import PROOF, MemoryRedis

    case = await claim_case(client, mail)
    case["mid"] = str(uuid.uuid4())
    # The proof itself is stood in for: starting 30 of them is a budget of its own.
    monkeypatch.setattr("app.api.opaque_auth.check_credential_proof", AsyncMock(return_value=True))
    store = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store

    async def request():
        if operation == "mint":
            return await client.post(
                person_url(case) + "/claim-grants",
                headers=_auth(case["owner"]),
                json={"claimant_user_id": case["uid"], **PROOF},
            )
        return await client.delete(person_url(case) + "/claim-grants", headers=_auth(case["owner"]))

    for _ in range(30):
        assert (await request()).status_code == 404
    refused = await request()
    assert refused.status_code == 429, refused.text
    app.dependency_overrides[get_redis] = lambda: None
    unavailable = await request()
    assert unavailable.status_code == 503, unavailable.text


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["local", "review", "service"])
@pytest.mark.parametrize("demographics", [{"birth_year": 1991}, {"birth_date": "1991-02-03"}])
async def test_intake_age_change_revokes_claim_permission(client, mail, path, demographics):
    from app.security.principal import Principal
    from app.services.intake import apply_intake, mint_intake_link, submit_intake_link

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(case["owner"]))).json()["id"])
    if path == "local":
        changed = await client.post(
            person_url(case) + "/intake-submissions",
            headers=_auth(case["owner"]),
            json={"answers": {"demographics": demographics}},
        )
        assert changed.status_code == 201, changed.text
    else:
        async with db.SessionLocal() as session:
            if path == "service":
                await apply_intake(
                    session,
                    family_id=uuid.UUID(case["fid"]),
                    member_id=uuid.UUID(case["mid"]),
                    answers={"demographics": demographics},
                    principal=Principal.worker("test-intake"),
                )
            else:
                link, _ = await mint_intake_link(
                    session,
                    family_id=uuid.UUID(case["fid"]),
                    member_id=uuid.UUID(case["mid"]),
                    expires_in_days=7,
                    created_by_user_id=owner_id,
                    principal=Principal.user(str(owner_id)),
                )
                await session.flush()
                submission = await submit_intake_link(
                    session,
                    link_id=link.id,
                    family_id=uuid.UUID(case["fid"]),
                    expected_password_hash=link.password_hash,
                    answers={"demographics": demographics},
                    principal=Principal.worker("test-intake"),
                )
                submission_id = submission.id
            await session.commit()
        if path == "review":
            changed = await client.post(
                f"/families/{case['fid']}/intake-submissions/{submission_id}/apply",
                headers=_auth(case["owner"]),
            )
            assert changed.status_code == 200, changed.text
    async with db.SessionLocal() as session:
        row = await session.get(ClaimGrant, uuid.UUID(grant["id"]))
        assert row.revoked_at is not None
        assert row.consumed_at is None
    refused = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "claim_unavailable"


@pytest.mark.asyncio
async def test_invitation_observer_excludes_direct_claim_setup_logins(client, mail):
    """Run the PG assertion's non-concurrent body against the functional store too."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from tests.invitation_helpers import seed_pg_invitation_case
    from tests.test_invitation_proof_pg import (
        test_direct_current_target_claim_invalidates_delivered_proof as check_direct_claim,
    )

    class FunctionalObserver:
        engine = None

        @asynccontextmanager
        async def observer(self):
            async with db.SessionLocal() as session:
                yield session

        @asynccontextmanager
        async def participant(self, name):
            async with db.SessionLocal() as session:
                yield SimpleNamespace(session=session)

    observer = FunctionalObserver()
    case = await seed_pg_invitation_case(client, mail, None, observer, kind="join")
    await check_direct_claim(observer, case)


@pytest.mark.asyncio
async def test_intake_refreshes_demographics_after_acquiring_family_lock(client, mail):
    from app.models.family import FamilyMember
    from app.security.principal import Principal
    from app.services.intake import apply_intake

    case = await claim_case(client, mail)
    async with db.SessionLocal() as session:
        stale = await session.get(FamilyMember, uuid.UUID(case["mid"]))
        assert stale.birth_year == 1990
        changed = await client.patch(
            person_url(case), headers=_auth(case["owner"]), json={"birth_year": 1991}
        )
        assert changed.status_code == 200, changed.text
        grant = await issue_grant(client, case)
        await apply_intake(
            session,
            family_id=uuid.UUID(case["fid"]),
            member_id=stale.id,
            answers={"demographics": {"birth_year": 1990}},
            principal=Principal.worker("test-intake"),
        )
        await session.commit()
    async with db.SessionLocal() as session:
        assert (await session.get(ClaimGrant, uuid.UUID(grant["id"]))).revoked_at is not None
        assert (await session.get(FamilyMember, uuid.UUID(case["mid"]))).birth_year == 1990


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["wrong-password", "invalid-factor"])
async def test_mint_refusals_keep_shared_failure_accounting(
    client, mail, mutation, memory_auth_policy
):
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis

    case = await claim_case(client, mail)
    if mutation == "invalid-factor":
        await owner_factor(client, case)
    from app.services.ratelimit import auth_account_key

    email = (await client.get("/me", headers=_auth(case["owner"]))).json()["email"]
    account = auth_account_key(email)
    redis = MemoryRedis()
    before = await _rows()
    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: redis
    try:
        body = {
            "claimant_user_id": case["uid"],
            "current_password": "wrong" if mutation == "wrong-password" else PASSWORD,
            "totp_code": "wrong",
        }
        for attempt in range(1, 6 if mutation == "wrong-password" else 4):
            response = await client.post(
                person_url(case) + "/claim-grants", headers=_auth(case["owner"]), json=body
            )
            assert response.status_code == 400, response.text
            assert response.json()["detail"] == (
                "current password is incorrect"
                if mutation == "wrong-password"
                else "invalid two-factor code"
            )
            # A wrong code spends the started proof and counts as a guess of its own.
            assert memory_auth_policy.failures[account]["count"] == (
                attempt if mutation == "wrong-password" else 2 * attempt
            )
        capped = await client.post(
            person_url(case) + "/claim-grants", headers=_auth(case["owner"]), json=body
        )
        assert capped.status_code == 429, capped.text
        assert capped.json()["detail"]["code"] == "rate_limited"
        assert capped.headers["Retry-After"] == "2"
        # The refused start charges nothing.
        assert memory_auth_policy.failures[account]["count"] == (
            5 if mutation == "wrong-password" else 6
        )
        assert await _rows() == before
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous


@pytest.mark.asyncio
async def test_mint_expired_proof_returns_conflict_without_ending_session(
    client, mail, monkeypatch
):
    from dataclasses import replace

    from app.api import auth as auth_api

    case = await claim_case(client, mail)
    before = await _rows()
    prepare = auth_api.prepare_mutation_reauthentication

    async def expire(*args, **kwargs):
        proof = await prepare(*args, **kwargs)
        return replace(proof, verified_at=proof.verified_at - dt.timedelta(seconds=301))

    monkeypatch.setattr(auth_api, "prepare_mutation_reauthentication", expire)
    refused = await client.post(
        person_url(case) + "/claim-grants",
        headers=_auth(case["owner"]),
        json={"claimant_user_id": case["uid"], "current_password": PASSWORD},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == "reauthentication_required: confirm this action again"
    assert await _rows() == before
    assert (await client.get("/me", headers=_auth(case["owner"]))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("demographics", [{"birth_year": 1990}, {"sex": "female"}])
async def test_intake_unchanged_age_keeps_claim_permission(client, mail, demographics):
    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    changed = await client.post(
        person_url(case) + "/intake-submissions",
        headers=_auth(case["owner"]),
        json={"answers": {"demographics": demographics}},
    )
    assert changed.status_code == 201, changed.text
    claimed = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text


@pytest.mark.asyncio
async def test_intake_failure_rolls_back_age_and_grant_revocation(client, mail, monkeypatch):
    from app.services import intake

    case = await claim_case(client, mail)
    grant = await issue_grant(client, case)
    before = await _rows()

    async def fail_audit(*args, **kwargs):
        raise RuntimeError("rollback injection after demographics revocation")

    with monkeypatch.context() as patch:
        patch.setattr(intake, "record_audit", fail_audit)
        changed = await client.post(
            person_url(case) + "/intake-submissions",
            headers=_auth(case["owner"]),
            json={"answers": {"demographics": {"birth_year": 1991}}},
        )
        assert changed.status_code == 500
    assert await _rows() == before
    assert (await client.get(person_url(case), headers=_auth(case["owner"]))).json()[
        "birth_year"
    ] == 1990
    claimed = await client.post(
        person_url(case) + "/claim-self",
        headers=_auth(case["claimant"]),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text


@pytest.mark.asyncio
async def test_mint_factor_spent_after_preflight_returns_bad_request(
    client, mail, monkeypatch, memory_auth_policy
):
    from app.api import auth as auth_api
    from app.deps import get_redis
    from app.main import app
    from app.models.user import User
    from tests.test_auth_step_up import MemoryRedis

    case = await claim_case(client, mail)
    _, code = await owner_factor(client, case)
    uid = uuid.UUID((await client.get("/me", headers=_auth(case["owner"]))).json()["id"])
    prepare = auth_api.prepare_mutation_reauthentication
    redis = MemoryRedis()
    before = await _rows()

    async def spend_factor(*args, **kwargs):
        proof = await prepare(*args, **kwargs)
        async with db.SessionLocal() as session:
            user = await session.get(User, uid)
            from app.security import totp as totp_lib

            hashes = json.loads(user.totp_recovery)
            hashes.remove(totp_lib.hash_recovery_code(code))
            user.totp_recovery = json.dumps(hashes)
            await session.commit()
        return proof

    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = lambda: redis
    monkeypatch.setattr(auth_api, "prepare_mutation_reauthentication", spend_factor)
    try:
        refused = await client.post(
            person_url(case) + "/claim-grants",
            headers=_auth(case["owner"]),
            json={"claimant_user_id": case["uid"], "current_password": PASSWORD, "totp_code": code},
        )
        assert refused.status_code == 400, refused.text
        assert (
            refused.json()["detail"]
            == "That recovery code has already been used. Try another code."
        )
        # Successful preflight was admitted once; losing the locked consumption race
        # is not another password/factor guess in the shared failure ledger.
        assert not memory_auth_policy.failures
        # Finding the person opened their sealed name, which is audited like any other.
        after = await _rows()
        new = [action.value for row, action, _ in after[1] if row not in {b[0] for b in before[1]}]
        assert new == ["key_unwrap"]
        assert (after[0], after[2], after[3]) == (before[0], before[2], before[3])
        assert (await client.get("/me", headers=_auth(case["owner"]))).status_code == 200
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_redis, None)
        else:
            app.dependency_overrides[get_redis] = previous


@pytest.mark.asyncio
async def test_claim_race_seed_has_real_authority_and_complete_observer_inputs(
    client, mail, monkeypatch
):
    """Functional fixture feedback only; this does not simulate or prove a PG race."""
    from contextlib import asynccontextmanager

    from redis.asyncio import Redis
    from sqlalchemy import select

    from app.models.family import Membership
    from tests.claim_helpers import ClaimRaceCase
    from tests.invitation_helpers import invitation_committed_state
    from tests.test_auth_step_up import MemoryRedis
    from tests.test_cost_admission import ScriptClient

    class SeedStore(MemoryRedis):
        async def eval(self, *args):
            return await ScriptClient().eval(*args)

        async def ping(self):
            return True

        async def aclose(self):
            pass

    class FixtureSessions:
        engine = db.SessionLocal.kw["bind"]

        @asynccontextmanager
        async def observer(self):
            async with db.SessionLocal() as session:
                yield session

    monkeypatch.setenv("DM_TEST_REDIS_URL", "redis://fixture.invalid/15")
    monkeypatch.setattr(Redis, "from_url", lambda _: SeedStore())
    sessions = FixtureSessions()
    async with ClaimRaceCase.seed(sessions, client, mail) as case:
        observed = await invitation_committed_state(sessions, case.data)
        assert observed["new_users"] == observed["new_memberships"] == 0
        assert observed["partial_rows"] == 0
        assert len(set(case.claimant_ids)) == len(set(case.issuer_ids)) == 2
        async with sessions.observer() as session:
            for row in case.grants:
                grant = await session.get(ClaimGrant, uuid.UUID(row["id"]))
                assert grant.issuer_user_id != grant.claimant_user_id
                assert await session.scalar(
                    select(Membership.id).where(
                        Membership.family_id == grant.family_id,
                        Membership.user_id == grant.claimant_user_id,
                    )
                )
