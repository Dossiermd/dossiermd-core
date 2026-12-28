"""Real inbox-proven logins and independent claim permissions for HTTP tests."""

import json
import uuid
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from starlette.requests import Request

from app.config import get_settings
from tests.erasure_helpers import _add_co_member, _auth, _ctx

PASSWORD = "correct horse battery staple"


async def verify_current_login(client, mail, token):
    settings = get_settings()
    previous = settings.email_verification
    settings.email_verification = True
    try:
        me = (await client.get("/me", headers=_auth(token))).json()
        if me["email_status"] == "verified":
            return
        email = me["email"]
        started = await client.post("/auth/email/verify", headers=_auth(token))
        if started.status_code == 409:
            assert started.json()["detail"]["code"] == "already_verified"
            return
        assert started.status_code == 202, started.text
        await mail.flush()
        confirmed = await client.post(
            "/auth/email/confirm", headers=_auth(token), json={"code": mail.last_code(email)}
        )
        assert confirmed.status_code == 204, confirmed.text
    finally:
        settings.email_verification = previous


async def claim_case(client, mail):
    suffix = uuid.uuid4().hex
    owner, fid = await _ctx(client, f"grant-owner-{suffix}@example.com")
    claimant = await _add_co_member(
        client, owner, fid, f"grant-user-{suffix}@example.com", mail=mail
    )
    # Verification-off registration is deliberately not real email proof.
    await verify_current_login(client, mail, owner)
    uid = (await client.get("/me", headers=_auth(claimant))).json()["id"]
    response = await client.post(
        f"/families/{fid}/members",
        headers=_auth(owner),
        json={"display_name": "Synthetic adult", "birth_year": 1990},
    )
    assert response.status_code == 201, response.text
    return {
        "owner": owner,
        "claimant": claimant,
        "uid": uid,
        "fid": fid,
        "mid": response.json()["id"],
    }


async def owner_factor(client, case):
    """Turn the owner's authenticator app on. The enable ends every session, so the
    case moves to the owner's fresh token. Returns ``(secret, recovery_code)``."""
    from tests.test_auth_step_up import _pat_factor

    headers = _auth(case["owner"])
    out = await _pat_factor(client, headers)
    case["owner"] = headers["Authorization"].removeprefix("Bearer ")
    return out


def person_url(case):
    return f"/families/{case['fid']}/members/{case['mid']}"


async def issue_grant(client, case):
    response = await client.post(
        person_url(case) + "/claim-grants",
        headers=_auth(case["owner"]),
        json={
            "claimant_user_id": case["uid"],
            "current_password": PASSWORD,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def add_claim_issuer(client, mail, owner, family_id, *, role="admin"):
    """A distinct inbox-proven login elevated by an existing owner."""
    await verify_current_login(client, mail, owner)
    issuer = await _add_co_member(
        client, owner, family_id, f"issuer-{uuid.uuid4().hex}@example.com", mail=mail
    )
    uid = (await client.get("/me", headers=_auth(issuer))).json()["id"]
    elevated = await client.patch(
        f"/families/{family_id}/memberships/{uid}", headers=_auth(owner), json={"role": role}
    )
    assert elevated.status_code == 200, elevated.text
    return issuer


async def authorize_claim(
    client, mail, claimant, family_id, member_id, *, issuer=None, adult_year=None
):
    """Mint real authority for existing functional fixtures; optional age is explicit."""
    await verify_current_login(client, mail, claimant)
    if issuer is None:
        issuer = await add_claim_issuer(client, mail, claimant, family_id)
    else:
        await verify_current_login(client, mail, issuer)
    if adult_year is not None:
        changed = await client.patch(
            f"/families/{family_id}/members/{member_id}",
            headers=_auth(issuer),
            json={"birth_year": adult_year},
        )
        assert changed.status_code == 200, changed.text
    uid = (await client.get("/me", headers=_auth(claimant))).json()["id"]
    return await issue_grant(
        client, dict(owner=issuer, claimant=claimant, fid=family_id, mid=member_id, uid=uid)
    )


async def link_claim_target(client, case):
    other, other_fid = await _ctx(client, f"linked-{uuid.uuid4().hex}@example.com")
    other_mid = (await client.get(f"/families/{other_fid}/members", headers=_auth(other))).json()[
        0
    ]["id"]
    connection = await client.post(
        f"/units/{case['fid']}/connections",
        headers=_auth(case["owner"]),
        json={"target_family_id": other_fid},
    )
    assert connection.status_code == 201, connection.text
    cid = connection.json()["id"]
    accepted = await client.post(f"/connections/{cid}/accept", headers=_auth(other))
    assert accepted.status_code == 200, accepted.text
    link = await client.post(
        f"/families/{case['fid']}/connections/{cid}/links",
        headers=_auth(case["owner"]),
        json={"member_id": case["mid"]},
    )
    assert link.status_code == 201, link.text
    confirmed = await client.post(
        f"/families/{other_fid}/links/{link.json()['id']}/confirm",
        headers=_auth(other),
        json={"member_id": other_mid},
    )
    assert confirmed.status_code == 200, confirmed.text


def advance_mail_budget_window(monkeypatch):
    """Later-visit lifecycle fixtures keep real mail admission, in its next hourly window."""
    import time
    from types import SimpleNamespace

    from app.services import email_budgets

    later = time.time() + 3601
    monkeypatch.setattr(email_budgets, "time", SimpleNamespace(time=lambda: later))


# Test-only scheduling/evidence; every mutation below calls the production handler/service.


@dataclass(frozen=True)
class ClaimRaceResult:
    statuses: dict[str, int]
    blocking_edge_verified: bool
    partial_rows: int
    consumed_grants: int
    revoked_grants: int
    claim_audits: int
    erasure_requests: int
    identity_winners: int
    target_user_id: uuid.UUID | None
    winner_user_id: uuid.UUID | None
    journal_author_user_id: uuid.UUID | None
    loser_profile_unchanged: bool
    new_users: int
    new_memberships: int
    new_families: int
    new_keys: int
    phrases_returned: int
    invitation_proof_consumed: bool
    minted_grants: tuple[dict[str, Any], ...] = field(default=(), repr=False)


@dataclass
class ClaimRaceCase:
    data: dict[str, Any]
    claimant_ids: tuple[uuid.UUID, uuid.UUID]
    issuer_ids: tuple[uuid.UUID, uuid.UUID]
    grants: tuple[dict[str, Any], dict[str, Any]]
    profiles: dict[uuid.UUID, tuple]
    owned_users: set[uuid.UUID] = field(default_factory=set)

    @classmethod
    @asynccontextmanager
    async def seed(cls, race, client, mail, *, kind="join"):
        import asyncio
        import ipaddress
        import os

        from fastapi import Request
        from redis.asyncio import Redis
        from sqlalchemy import select

        from app.deps import get_redis
        from app.main import app
        from app.models.family import FamilyMember
        from tests.invitation_helpers import start_pg_invite
        from tests.pg_races import validate_redis_url

        redis = Redis.from_url(validate_redis_url(os.environ.get("DM_TEST_REDIS_URL")))
        previous = app.dependency_overrides.get(get_redis)
        peer = client._transport.client
        client._transport.client = (str(ipaddress.IPv6Address(uuid.uuid4().int)), 12345)
        app.dependency_overrides[get_redis] = lambda: redis
        case = None
        budget_patch = None
        try:
            async with asyncio.timeout(5):
                await redis.ping()
            base = await claim_case(client, mail)
            issuer = await add_claim_issuer(client, mail, base["owner"], base["fid"])
            owner_id = uuid.UUID(
                (await client.get("/me", headers=_auth(base["owner"]))).json()["id"]
            )
            issuer_id = uuid.UUID((await client.get("/me", headers=_auth(issuer))).json()["id"])
            # Two independent issuers grant two distinct, inbox-proven claimants.
            second_token = await _add_co_member(
                client,
                base["owner"],
                base["fid"],
                f"claim-second-{uuid.uuid4().hex}@example.com",
                mail=mail,
            )
            second_id = uuid.UUID(
                (await client.get("/me", headers=_auth(second_token))).json()["id"]
            )
            first = await issue_grant(client, {**base, "owner": issuer})
            second = await issue_grant(client, {**base, "uid": str(second_id)})
            data = {
                "client": client,
                "mail": mail,
                "redis": redis,
                "engine": race.engine,
                "family_id": uuid.UUID(base["fid"]),
                "inviter_id": owner_id,
                "member_id": uuid.UUID(base["mid"]),
                "headers": _auth(base["owner"]),
                "prepared_ids": [],
                "emails": [],
                "base": base,
                "kind": "join",
                "tokens": (base["claimant"], second_token),
                "issuer_tokens": (issuer, base["owner"]),
                "connected": kind == "graduation-connected",
                "request": Request(
                    {
                        "type": "http",
                        "method": "POST",
                        "path": "/auth/invitations/verify",
                        "headers": [],
                        "client": client._transport.client,
                        "scheme": "http",
                        "server": ("test", 80),
                    }
                ),
            }
            ids = (uuid.UUID(base["uid"]), second_id)
            async with race.observer() as observer:
                profiles = {}
                for uid in ids:
                    rows = (
                        await observer.scalars(
                            select(FamilyMember).where(
                                FamilyMember.family_id == data["family_id"],
                                FamilyMember.user_id == uid,
                            )
                        )
                    ).all()
                    profiles[uid] = tuple(
                        (m.id, m.user_id, m.is_self, m.journal_author_user_id, m.display_name)
                        for m in rows
                    )
            case = cls(
                data,
                ids,
                (issuer_id, owner_id),
                (first, second),
                profiles,
                {owner_id, issuer_id, *ids},
            )
            # The three setup invitations used this sender's hourly mail allowance.
            # Move only the mail clock to a later visit, as the existing rejoin fixtures do.
            import time
            from types import SimpleNamespace
            from unittest.mock import patch

            from app.services import email_budgets

            budget_patch = patch.object(email_budgets, "time", SimpleNamespace(time=lambda: later))
            later = time.time() + 3601
            budget_patch.start()
            # A different, new invitee is completed only by its genuine delivered proof.
            data.update(
                await start_pg_invite(
                    data,
                    kind="join",
                    email=f"pg-claim-invite-{uuid.uuid4().hex}@example.com",
                    member_id=data["member_id"],
                )
            )
            data["emails"].append(data["email"])
            yield case
        finally:
            try:
                if case is not None:
                    await case.cleanup(race)
                await mail.flush()
            finally:
                if budget_patch is not None:
                    budget_patch.stop()
                client._transport.client = peer
                if previous is None:
                    app.dependency_overrides.pop(get_redis, None)
                else:
                    app.dependency_overrides[get_redis] = previous
                await redis.aclose()

    async def cleanup(self, race):
        from sqlalchemy import select

        from app.models.family import Family
        from app.models.user import User
        from app.services.erasure.login import erase_login
        from app.tasks import InlineDispatcher

        async with race.observer() as session:
            self.owned_users.update(
                await session.scalars(select(User.id).where(User.email.in_(self.data["emails"])))
            )
        # The real login engine deactivates each subject before any family cut. Direct
        # family cuts would provision fresh personal families for active test survivors.
        for uid in sorted(self.owned_users):
            async with race.observer() as session:
                user = await session.get(User, uid)
                if user is not None:
                    await erase_login(session, user, via="cli", actor_id=str(uid))
                    await session.commit()
            await InlineDispatcher().wake_erasure()
        async with race.observer() as session:
            assert not await session.scalar(select(User.id).where(User.id.in_(self.owned_users)))
            assert not await session.scalar(
                select(Family.id).where(
                    Family.id.in_({self.data["family_id"], *self.data["prepared_ids"]})
                )
            )


async def run_claim_authority_race(
    race, case: ClaimRaceCase, *, competitor: str, first: str
) -> ClaimRaceResult:
    from unittest.mock import patch

    from fastapi import HTTPException, Response
    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import AsyncSession

    from app import deps
    from app.api import auth
    from app.api import members as members_api
    from app.api import units as units_api
    from app.deps import CurrentUser, require_locked_family_admin, require_locked_family_member
    from app.models.audit import AuditAction, AuditLog
    from app.models.claim_grant import ClaimGrant
    from app.models.erasure import ErasureRequest
    from app.models.family import FamilyMember, Role
    from app.models.user import User
    from app.schemas import ClaimGrantCreate, ClaimSelfRequest, FamilyMemberUpdate, MembershipUpdate
    from app.security.locks import acquire_family_crypto_lock
    from app.security.principal import Principal
    from app.services import claim_grants, units
    from app.services.inbound_mail import retention
    from app.tasks import InlineDispatcher
    from tests.invitation_helpers import (
        _prepared_final,
        invitation_committed_state,
        proof_parts,
        start_pg_invite,
    )

    data = case.data
    fid, mid = data["family_id"], data["member_id"]
    if competitor == "graduate":
        # Use the same source target and independent invitee, with the full-copy source placeholder.
        data.update(
            await start_pg_invite(
                data,
                kind="graduation",
                email=f"pg-claim-grad-{uuid.uuid4().hex}@example.com",
                member_id=mid,
                create_connection=data["connected"],
            )
        )
        data["emails"].append(data["email"])
    await data["mail"].flush()
    mail_before = len(data["mail"].sent)
    holder, waiter = race.checkpoint("claim-holder"), race.checkpoint("claim-waiter")
    holder.start.set()
    waiter.start.set()
    waiter.release.set()
    second = "other" if first == "claim" else "claim"
    pids, statuses, errors, results, minted = {}, {}, {}, [], {}
    edge = False

    async def gated_lock(session, family_id, **kwargs):
        name = session.info.get("claim_race_actor")
        gate = name is not None and family_id == fid and not session.info.get("claim_race_locked")
        if gate:
            # Mint rolls back after the proof, so its initial checkout may no longer be this backend.
            pids[name] = await session.scalar(text("SELECT pg_backend_pid()"))
        if gate and name == second:
            await holder.arrived.wait()
            await waiter.pause()
        acquired = await acquire_family_crypto_lock(session, family_id, **kwargs)
        if gate:
            session.info["claim_race_locked"] = True
            if name == first:
                await holder.pause()
        return acquired

    class HeldDispatcher(InlineDispatcher):
        async def wake_erasure(self):
            pass  # Observe the accepted cut before the real worker drains it below.

    async def coordinate():
        nonlocal edge
        await holder.arrived.wait()
        await waiter.arrived.wait()
        assert pids[second] != pids[first]
        await race.assert_blocked(pids[second], pids[first])
        edge = True
        holder.release.set()

    @asynccontextmanager
    async def actor_session(name):
        if competitor == "mint":
            # Match get_session, whose session may move to another connection after a rollback.
            async with AsyncSession(bind=race.engine, expire_on_commit=False) as session:
                yield session
        else:
            async with race.participant(name) as participant:
                yield participant.session

    async with AsyncExitStack() as stack:
        prepared = (
            await stack.enter_async_context(_prepared_final(data, data))
            if competitor in ("accept", "graduate")
            else None
        )

        async def actor(name):
            async with actor_session(name) as session:
                session.info["claim_race_actor"] = name
                # Strong references keep the pre-lock identity-map snapshots alive: removing
                # populate_existing from a waiting operation must not go unnoticed.
                cached_target = await session.get(FamilyMember, mid)
                assert cached_target is not None and cached_target.user_id is None
                uid = (
                    case.claimant_ids[0]
                    if name == "claim" or competitor == "replay"
                    else case.claimant_ids[1]
                )
                if name == "other" and competitor in ("revoke", "delete", "age", "demote"):
                    uid = case.issuer_ids[1]
                user = await session.get(User, uid)
                current = CurrentUser(user, Principal.user(str(uid)))
                try:
                    if competitor == "mint":
                        if name == second:
                            await holder.arrived.wait()
                        issuer = await session.get(
                            User, case.issuer_ids[0 if name == "claim" else 1]
                        )
                        current = CurrentUser(issuer, Principal.user(str(issuer.id)))
                        grant = await units_api.create_claim_grant(
                            fid,
                            mid,
                            ClaimGrantCreate(claimant_user_id=uid),
                            Request(
                                {"type": "http", "headers": [(b"authorization", b"Bearer race")]}
                            ),
                            Response(),
                            current,
                            session,
                            data["redis"],
                            False,
                        )
                        minted[name] = grant.model_dump(mode="json")
                        statuses[name] = 201
                    elif name == "claim" or competitor in ("claim", "replay"):
                        grant = case.grants[0 if name == "claim" or competitor == "replay" else 1]
                        await units_api.claim_self(
                            fid,
                            mid,
                            ClaimSelfRequest(grant_token=grant["token"]),
                            current,
                            session,
                            data["redis"],
                        )
                        statuses[name] = 200
                    elif competitor in ("accept", "graduate"):
                        offer, proof, secret, account = proof_parts(data["proof"])
                        result = await auth._finish_proved_invitation(
                            session,
                            data["request"],
                            offer,
                            proof,
                            secret,
                            prepared=prepared,
                            redis=data["redis"],
                            dispatcher=HeldDispatcher(),
                            response=Response(),
                            opaque=account,
                        )
                        results.append(json.loads(result.body))
                        statuses[name] = 201
                    elif competitor == "revoke":
                        await units_api.revoke_claim_grants(
                            fid, mid, current, session, data["redis"]
                        )
                        statuses[name] = 204
                    elif competitor == "delete":
                        await deps.require_locked_family_access(fid, current, session)
                        await require_locked_family_admin(fid, current, session)
                        # The route's password proof is the HTTP lane's subject; this
                        # race is about lock order, so the proof is waived here.
                        with (
                            patch.object(members_api, "prepare_reauth", AsyncMock()),
                            patch.object(members_api, "recheck_owner_session", AsyncMock()),
                            patch.object(members_api, "recheck_reauth", AsyncMock()),
                        ):
                            await members_api.delete_member(
                                None,
                                fid,
                                mid,
                                None,
                                current,
                                session,
                                data["redis"],
                                False,
                                HeldDispatcher(),
                            )
                        statuses[name] = 202
                    elif competitor == "age":
                        await deps.require_locked_family_access(fid, current, session)
                        await require_locked_family_member(fid, current, session)
                        await members_api.update_member(
                            fid,
                            mid,
                            FamilyMemberUpdate(birth_year=None),
                            current,
                            session,
                            data["redis"],
                            HeldDispatcher(),
                        )
                        statuses[name] = 200
                    elif competitor == "demote":
                        await deps.require_locked_family_access(fid, current, session)
                        await require_locked_family_admin(fid, current, session)
                        await units_api.update_membership(
                            fid,
                            case.issuer_ids[0],
                            MembershipUpdate(role=Role.member),
                            current,
                            session,
                        )
                        statuses[name] = 200
                    else:
                        raise AssertionError(competitor)
                except HTTPException as exc:
                    if competitor == "mint":
                        raise AssertionError(
                            f"{name} mint refused before serialization: {exc.status_code}"
                        ) from exc
                    statuses[name] = exc.status_code
                    errors[name] = exc.detail
                    await session.rollback()

        # Wrap the actual shared advisory lock call at every relevant imported binding.
        for module in (deps, units, units_api, retention, claim_grants):
            stack.enter_context(patch.object(module, "acquire_family_crypto_lock", gated_lock))
        if competitor == "mint":
            # The issuer's proof is the HTTP lane's subject; this race is about lock order.
            proof = AsyncMock(return_value=SimpleNamespace(credential_epoch=None))
            for name, stand_in in (
                ("prepare_mutation_reauthentication", proof),
                ("consume_mutation_reauthentication", AsyncMock()),
            ):
                stack.enter_context(patch.object(auth, name, stand_in))
        await race.run(lambda: actor("claim"), lambda: actor("other"), coordinate)
    await data["mail"].flush()
    # Claim, cancellation, age edit and successful proof do not send mail. Demotion may
    # notify the surviving recovery holder; invitation failure must never send another proof.
    if competitor != "demote":
        assert len(data["mail"].sent) == mail_before
    observed = await invitation_committed_state(race, data)
    async with race.observer() as observer:
        target = await observer.get(FamilyMember, mid)
        grants = list(
            await observer.scalars(
                select(ClaimGrant).where(
                    ClaimGrant.id.in_([uuid.UUID(g["id"]) for g in case.grants])
                )
            )
        )
        if competitor == "mint":
            all_grants = list(
                await observer.scalars(
                    select(ClaimGrant).where(
                        ClaimGrant.family_id == fid, ClaimGrant.member_id == mid
                    )
                )
            )
            assert len(all_grants) == 4
            assert {g.issuer_user_id for g in all_grants} == set(case.issuer_ids)
            assert all(g.consumed_at is None and g.revoked_at is None for g in all_grants)
        audits = list(
            await observer.scalars(
                select(AuditLog).where(
                    AuditLog.family_id == fid, AuditLog.action == AuditAction.member_claim_self
                )
            )
        )
        erasures = list(
            await observer.scalars(
                select(ErasureRequest).where(ErasureRequest.target_member_id == mid)
            )
        )
        target_uid = target.user_id if target else None
        winner = target_uid or next(iter(observed["new_user_ids"]), None)
        loser_uid = next((uid for uid in case.claimant_ids if uid != winner), None)
        loser_rows = list(
            await observer.scalars(
                select(FamilyMember).where(
                    FamilyMember.family_id == fid, FamilyMember.user_id == loser_uid
                )
            )
        )
        loser_unchanged = tuple(
            (m.id, m.user_id, m.is_self, m.journal_author_user_id, m.display_name)
            for m in loser_rows
        ) == case.profiles.get(loser_uid, ())
        result = ClaimRaceResult(
            statuses,
            edge,
            observed["partial_rows"],
            sum(g.consumed_at is not None for g in grants),
            sum(g.revoked_at is not None for g in grants),
            len(audits),
            len(erasures),
            int(target_uid is not None) + observed["new_families"],
            target_uid,
            winner,
            target.journal_author_user_id if target else None,
            loser_unchanged,
            observed["new_users"],
            observed["new_memberships"],
            observed["new_families"],
            observed["new_keys"],
            sum(bool(r.get("recovery_code")) for r in results),
            observed["challenge_consumed"],
            tuple(minted[name] for name in ("claim", "other")) if competitor == "mint" else (),
        )
    if competitor != "mint":
        # Reconstruct a fresh service/session after commit; spent authority is durable.
        async with race.participant("restart") as participant:
            user = await participant.session.get(User, case.claimant_ids[0])
            try:
                await units.claim_self_member(
                    participant.session,
                    family_id=fid,
                    member_id=mid,
                    user=user,
                    grant_token=case.grants[0]["token"],
                )
            except HTTPException as exc:
                assert exc.status_code == (
                    404 if competitor == "delete" and first == "other" else 409
                )
                if target_uid is None and not (competitor == "delete" and first == "other"):
                    assert exc.detail["code"] == "claim_unavailable"
            else:
                raise AssertionError("Spent/revoked permission survived a new service instance")
    if competitor == "graduate" and first == "other":
        assert errors["claim"]["code"] == "claim_unavailable"
    if competitor == "delete" and first == "claim":
        assert errors["other"]["code"] == "person_has_login"
    if competitor == "delete" and first == "other":
        await InlineDispatcher().wake_erasure()
        async with race.observer() as observer:
            assert await observer.get(FamilyMember, mid) is None
            assert not await observer.scalar(
                select(ClaimGrant.id).where(ClaimGrant.member_id == mid)
            )
    return result
