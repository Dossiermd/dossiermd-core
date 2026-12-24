"""Explicit inbox ceremonies for functional fixtures; no fabricated verified state."""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import re
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from typing import Any, Literal, cast
from unittest.mock import patch

import httpx
import pytest
from fastapi import HTTPException, Request, Response
from pydantic import PrivateAttr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import auth, units
from app.api import capabilities as capability_api
from app.deps import CurrentUser
from app.models.audit import AuditAction, AuditLog
from app.models.email_challenge import EmailChallenge
from app.models.family import Family, FamilyMember, Invitation, Membership, Role
from app.models.family_key import FamilyKey
from app.models.user import User
from app.schemas import (
    CapabilityInvitationAcceptRequest,
    InvitationVerifyRequest,
    MembershipUpdate,
)
from app.security.locks import acquire_family_crypto_lock
from app.security.passwords import hash_password
from app.security.principal import Principal
from app.security.recovery import PreparedRecoveryWrap
from app.services import capabilities as caps
from app.services import cost_admission
from app.services.invitations import get_valid_invitation_by_hash
from app.services.moveout import PreparedMoveOut, prepare_move_out
from app.tasks import InlineDispatcher
from tests.account_acceptance import valid_acceptance
from tests.capability_client import (
    HANDLE,
    handle_headers,
    open_capability,
)
from tests.pg_races import PgRaceHarness

_PG_PASSWORD = "recipient chooses a scratch invitation password"


class PgInviteProof(InvitationVerifyRequest):
    """A delivered invitation proof as the browser holds it now that tokens ride only fragments: the
    ``/auth/invitations/verify`` body plus, out of band, the opened offer handle (sent as
    ``X-Capability-Handle``) and the offer reference that handle names (for the direct
    handler-core races). ``model_dump`` yields only the wire body."""

    _handle: str = PrivateAttr()
    _offer: caps.OfferReference = PrivateAttr()

    def headers(self) -> dict[str, str]:
        return {HANDLE: self._handle}

    def with_code(self, code: str) -> PgInviteProof:
        copy = self.model_copy(update={"code": code})
        copy._handle, copy._offer = self._handle, self._offer
        return copy


async def opened_offer(client: httpx.AsyncClient, token: str) -> tuple[str, caps.OfferReference]:
    """Open a raw invitation offer exactly as the browser does, and the reference its handle
    names: the real hash lookup (``app.services.capabilities``), never a forged handle."""
    import app.db as db

    opened = await open_capability(client, "invite", token)
    assert opened.status_code == 200, opened.text
    async with db.SessionLocal() as session:
        # A graduation link also carries its transfer key ("&gk="), which the server never sees.
        reference = await caps._open_invite(session, token.partition("&")[0])
    assert reference is not None and reference.kind == "invite_offer"
    return opened.json()["handle"], caps.offer_reference(reference)


def _sent_code(mail: Any, email: str | None) -> str:
    """The newest code mailed to ``email``, else a code that cannot match. The capture also
    holds the invite email itself, so "any mail arrived" does not mean a code was sent: a
    refused start answers the same 202 and mails nothing."""
    for message in reversed(mail.to(email) if email else []):
        hit = re.search(r"code: (\d{6})\b", message["subject"])
        if hit:
            return hit.group(1)
    return "000000"


async def _opened(client: httpx.AsyncClient, token: str) -> tuple[dict[str, str] | None, Any]:
    """Open the raw offer ONCE (every open spends the per-network open budget) and read the
    preview through that handle: (handle headers, email), or (None, the refused open)."""
    headers = await handle_headers(client, "invite", token)
    if isinstance(headers, httpx.Response):
        return None, headers
    preview = await client.post("/capabilities/invite/preview", json={}, headers=headers)
    return headers, preview.json().get("email") if preview.status_code == 200 else None


async def complete_invite_signup(
    client: httpx.AsyncClient, mail: Any, *, path: str, body: dict[str, Any]
) -> httpx.Response:
    """The offer travels as an opened handle; ``body["token"]`` is the raw offer
    the inviter received, never sent in a request body."""
    if path not in ("/auth/register-and-accept", "/auth/register-and-graduate"):
        return await client.post(path, json=body)
    handle, email = await _opened(client, body["token"])
    if handle is None:
        return cast(httpx.Response, email)
    clean = {k: v for k, v in body.items() if k != "token"}
    started = await client.post(path, json=clean, headers=handle)
    if started.status_code != 202:
        return started
    assert set(started.json()) == {"status", "challenge_id"}
    assert started.json()["status"] == "verification_sent"
    await mail.flush()
    code = _sent_code(mail, email)
    return await client.post(
        "/auth/invitations/verify",
        json={
            "challenge_id": started.json()["challenge_id"],
            "password": body["password"],
            "code": code,
        },
        headers=handle,
    )


async def complete_invite_accept(
    client: httpx.AsyncClient, mail: Any, *, body: dict[str, Any], headers: dict[str, str]
) -> httpx.Response:
    handle, email = await _opened(client, body["token"])
    if handle is None:
        return cast(httpx.Response, email)
    both = {**headers, **handle}
    started = await client.post("/invitations/accept/start", json={}, headers=both)
    if started.status_code != 202:
        return started
    await mail.flush()
    code = _sent_code(mail, email)
    return await client.post(
        "/capabilities/invite/accept",
        json={"challenge_id": started.json()["challenge_id"], "code": code},
        headers=both,
    )


async def start_pg_invite(
    case: dict[str, Any],
    *,
    kind: str,
    email: str,
    member_id: uuid.UUID | None,
    create_connection: bool = False,
) -> dict[str, Any]:
    client = case["client"]
    if kind == "graduation":
        url = f"/families/{case['family_id']}/members/{member_id}/graduation-invite"
        body = {"email": email, "create_connection": create_connection, "retention": "full_copy"}
    else:
        url = f"/units/{case['family_id']}/invitations"
        body = {"email": email, "member_id": str(member_id) if member_id else None}
    response = await client.post(url, headers=case["headers"], json=body)
    assert response.status_code == 201, response.text
    invitation = response.json()
    await case["mail"].flush()
    mailed_before = len(case["mail"].to(email))
    path = "/auth/register-and-graduate" if kind == "graduation" else "/auth/register-and-accept"
    handle, offer = await opened_offer(client, invitation["token"])
    response = await client.post(
        path,
        headers={HANDLE: handle},
        json={
            "password": _PG_PASSWORD,
            "country": "GB",
            "display_name": "Scratch recipient",
            "acceptance": valid_acceptance(),
        },
    )
    assert response.status_code == 202, response.text
    assert set(response.json()) == {"status", "challenge_id"}
    await case["mail"].flush()
    # Only a code mailed for THIS start: a suppressed send must not hand back an earlier one.
    codes = [
        hit.group(1)
        for message in case["mail"].to(email)[mailed_before:]
        if (hit := re.search(r"code: (\d{6})\b", message["subject"]))
    ]
    assert codes, "no proof code was mailed for this start"
    proof = PgInviteProof(
        challenge_id=response.json()["challenge_id"], password=_PG_PASSWORD, code=codes[-1]
    )
    proof._handle, proof._offer = handle, offer
    return {
        "kind": kind,
        "email": email,
        "invite_id": uuid.UUID(invitation["id"]),
        "proof": proof,
    }


async def seed_pg_invitation_case(
    client: httpx.AsyncClient, mail: Any, redis: Any, race: PgRaceHarness, *, kind: str
) -> dict[str, Any]:
    suffix = uuid.uuid4().hex
    response = await client.post(
        "/auth/register",
        json={
            "email": f"pg-inviter-{suffix}@example.com",
            "password": _PG_PASSWORD,
            "display_name": "Scratch inviter",
            "family_name": "Scratch family",
            "country": "GB",
            "acceptance": valid_acceptance(),
        },
    )
    assert response.status_code == 201, response.text
    headers = {"Authorization": "Bearer " + response.json()["access_token"]}
    response = await client.get("/me", headers=headers)
    assert response.status_code == 200, response.text
    me = response.json()
    family_id = uuid.UUID(me["units"][0]["id"])
    response = await client.post(
        f"/families/{family_id}/members",
        headers=headers,
        json={"display_name": "Scratch managed adult"},
    )
    assert response.status_code == 201, response.text
    case = {
        "client": client,
        "mail": mail,
        "redis": redis,
        "engine": race.engine,
        "family_id": family_id,
        "member_id": uuid.UUID(response.json()["id"]),
        "inviter_id": uuid.UUID(me["id"]),
        "owner_email": me["email"],
        "headers": headers,
        "request": Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/auth/invitations/verify",
                "headers": [],
                "client": (str(ipaddress.IPv6Address(uuid.UUID(suffix).int)), 12345),
                "scheme": "http",
                "server": ("test", 80),
            }
        ),
        "emails": [],
        "prepared_ids": [],
    }
    case.update(
        await start_pg_invite(
            case, kind=kind, email=f"pg-recipient-{suffix}@example.com", member_id=case["member_id"]
        )
    )
    case["emails"].append(case["email"])
    return case


class HeldDispatcher(InlineDispatcher):
    async def wake_erasure(self) -> None:
        # A graduation commits its erasure intent and wakes the worker. Inline, that drain
        # would run inside this participant and queue on the locks the race holds; the
        # race observes the accepted cut and leaves the drain to the real worker.
        return None


def proof_parts(req: PgInviteProof) -> tuple[caps.OfferReference, auth.InviteProofInput, str]:
    """The (offer, proof, password) triple ``invitation_proof_inputs`` hands the handler core
    for an offer handle plus the emailed code."""
    proof = auth.InviteProofInput(req.challenge_id, code=req.code)
    return req._offer, proof, req.password


@asynccontextmanager
async def _prepared_final(
    case: dict[str, Any], actor: dict[str, Any]
) -> AsyncIterator[tuple[str, PreparedMoveOut | None]]:
    # The same proof check and admitted KDF as HTTP, completed before domain locks.
    # Keep each real preparation alive, but prepare sequentially: two HTTP
    # graduation requests cannot both pass the one-family admission lease.
    async with AsyncSession(bind=case["engine"], expire_on_commit=False) as session:
        req = actor["proof"]
        invitation = await auth._proof_invitation(session, req._offer, lock=False)
        _, proof, password = proof_parts(req)
        await auth._check_registration_proof(session, invitation, proof, password)
        await session.commit()
        password_hash = await auth._invitation_kdf(
            lambda: hash_password(req.password), family_id=case["family_id"], engine=case["engine"]
        )
        if actor["kind"] == "join":
            yield password_hash, None
        else:

            async def recovery_kdf(
                operation: Callable[[], PreparedRecoveryWrap],
            ) -> PreparedRecoveryWrap:
                return await auth._invitation_kdf(
                    operation, family_id=case["family_id"], engine=case["engine"]
                )

            async with prepare_move_out(
                session,
                family_id=case["family_id"],
                member_id=case["member_id"],
                principal=Principal.worker("graduation"),
                lock_families=None,
                recovery_kdf=recovery_kdf,
            ) as prepared:
                case["prepared_ids"].append(prepared.wrapping.family_id)
                yield password_hash, prepared


async def invitation_committed_state(race: PgRaceHarness, case: dict[str, Any]) -> dict[str, Any]:
    """Read committed rows using a new observer, never a participant's identity map."""
    async with race.observer() as session:
        users = list(await session.scalars(select(User).where(User.email.in_(case["emails"]))))
        user_ids = {user.id for user in users}
        memberships = list(
            await session.scalars(select(Membership).where(Membership.user_id.in_(user_ids)))
        )
        family_ids = {case["family_id"], *case["prepared_ids"]} | {
            row.family_id for row in memberships
        }
        families = list(await session.scalars(select(Family).where(Family.id.in_(family_ids))))
        keys = list(
            await session.scalars(select(FamilyKey).where(FamilyKey.family_id.in_(family_ids)))
        )
        people = list(
            await session.scalars(
                select(FamilyMember).where(FamilyMember.family_id.in_(family_ids))
            )
        )
        target = next((person for person in people if person.id == case["member_id"]), None)
        invite = await session.get(Invitation, case["invite_id"])
        challenge = await session.get(EmailChallenge, case["proof"].challenge_id)
        # Removing the target person sweeps its invitation with it, so the row may be gone.
        assert challenge is not None
        new_families = [family for family in families if family.id != case["family_id"]]
        new_keys = [key for key in keys if key.family_id != case["family_id"]]
        new_people = [person for person in people if person.family_id != case["family_id"]]
        source_key = next(key for key in keys if key.family_id == case["family_id"])
        inviter_role = await session.scalar(
            select(Membership.role).where(
                Membership.family_id == case["family_id"],
                Membership.user_id == case["inviter_id"],
            )
        )
        role_audits = list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.family_id == case["family_id"],
                    AuditLog.action == AuditAction.membership_role_change,
                    AuditLog.resource == str(case["inviter_id"]),
                )
            )
        )
        account_audits = list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.account_acceptance,
                    AuditLog.actor_id.in_([str(uid) for uid in user_ids]),
                )
            )
        )
        move_audits = list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.family_id == case["family_id"],
                    AuditLog.action == AuditAction.member_moveout,
                    AuditLog.resource == str(case["member_id"]),
                )
            )
        )
        partial = sum(
            user.email_verified_at is None
            or sum(row.user_id == user.id for row in memberships) != 1
            for user in users
        )
        partial += sum(key.family_id not in {row.id for row in families} for key in keys)
        partial += sum(
            sum(key.family_id == family.id for key in keys) != 1 for family in new_families
        )
        partial += sum(person.user_id not in user_ids for person in new_people)
        for user in users:
            assigned = [person for person in people if person.user_id == user.id]
            partial += len(assigned) != 1
            if len(assigned) == 1:
                partial += not any(
                    row.user_id == user.id and row.family_id == assigned[0].family_id
                    for row in memberships
                )
        ghost_audits = list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.family_id.in_(set(case["prepared_ids"]) - {row.id for row in families})
                )
            )
        )
        assert ghost_audits == []
        assert len(account_audits) == len(users)
        assert len(move_audits) == len(new_families)
        assert len(new_keys) == len(new_families) == len(new_people)
        for key in new_keys:
            assert key.recovery_phrase_disclosed is False
            assert key.recovery_holder_user_id in user_ids
            assert key.recovery_wrapped_dek and key.recovery_salt and key.wrapped_dek
        result = {
            "new_users": len(users),
            "new_user_ids": user_ids,
            "new_families": len(new_families),
            "new_memberships": len(memberships),
            "new_keys": len(new_keys),
            "new_people": len(new_people),
            "partial_rows": partial,
            "challenge_consumed": challenge.consumed_at is not None,
            "invite_status": invite.status if invite is not None else None,
            "target_user_id": target.user_id if target else None,
            "target_has_two_logins": len({p.user_id for p in people if p.user_id in user_ids}) > 1,
            "claimed_and_graduated": bool(target and target.user_id and new_families),
            "source_holder": source_key.recovery_holder_user_id,
            "source_disclosed": source_key.recovery_phrase_disclosed,
            "inviter_role": inviter_role,
            "role_audits": len(role_audits),
        }
        if challenge.consumed_at is not None:
            assert challenge.payload is None
        if "other_actor" in case:
            other = case["other_actor"]
            other_invite = await session.get(Invitation, other["invite_id"])
            other_challenge = await session.get(EmailChallenge, other["proof"].challenge_id)
            assert other_invite is not None and other_challenge is not None
            result["other_invite_status"] = other_invite.status
            result["other_challenge_consumed"] = other_challenge.consumed_at is not None
        return result


async def run_invite_race(
    pg_race: PgRaceHarness,
    case: dict[str, Any],
    *,
    competitor: Literal["consume", "revoke", "graduate"],
    first: Literal["proof", "other"],
) -> dict[str, Any]:
    other = case
    revoker_id = None
    if competitor == "graduate":
        assert case["kind"] == "join"
        other = await start_pg_invite(
            case,
            kind="graduation",
            email=f"pg-graduate-{uuid.uuid4().hex}@example.com",
            member_id=case["member_id"],
        )
        case["other_actor"] = other
        case["emails"].append(other["email"])
    elif competitor == "revoke":
        # A second real, confirmed owner can demote the inviter without violating
        # the last-owner rule. The racing actor calls the real HTTP handler core.
        response = await case["client"].post(
            f"/units/{case['family_id']}/invitations",
            headers=case["headers"],
            json={"email": f"pg-revoker-{uuid.uuid4().hex}@example.com", "role": "owner"},
        )
        assert response.status_code == 201, response.text
        response = await complete_invite_signup(
            case["client"],
            case["mail"],
            path="/auth/register-and-accept",
            body={
                "token": response.json()["token"],
                "password": _PG_PASSWORD,
                "display_name": "Scratch revoker",
                "country": "GB",
                "acceptance": valid_acceptance(),
            },
        )
        assert response.status_code == 201, response.text
        revoker_headers = {"Authorization": "Bearer " + response.json()["access_token"]}
        response = await case["client"].get("/me", headers=revoker_headers)
        assert response.status_code == 200, response.text
        revoker_id = uuid.UUID(response.json()["id"])
        response = await case["client"].post(
            f"/families/{case['family_id']}/memberships/{revoker_id}/confirm-role",
            headers=case["headers"],
        )
        assert response.status_code == 200, response.text
    await case["mail"].flush()
    mail_before = len(case["mail"].sent)
    holder = pg_race.checkpoint("holder-under-final-family-lock")
    waiter = pg_race.checkpoint("waiter-before-final-family-lock")
    holder.start.set()
    waiter.start.set()
    second = "other" if first == "proof" else "proof"
    pids: dict[str, int] = {}
    statuses: dict[str, int] = {}
    results: list[dict[str, Any]] = []
    edge: dict[str, Any] = {}
    execute = AsyncSession.execute

    async def before_lock(name: str) -> None:
        if name == second:
            await holder.arrived.wait()
            waiter.release.set()
            await waiter.pause()

    async def after_lock(name: str) -> None:
        if name == first:
            await holder.pause()

    async def checked_execute(
        session: AsyncSession, statement: Any, *args: Any, **kwargs: Any
    ) -> Any:
        name = session.info.get("invite_race_actor")
        params = args[0] if args else kwargs.get("params")
        # Graduation takes its complete source/destination set before the final
        # invitation lookup. Coordinate at the actual source advisory-lock SQL,
        # so the waiter announces its attempt before either path can block.
        source_lock = (
            name is not None
            and str(getattr(statement, "text", "")).startswith(
                "SELECT pg_advisory_xact_lock(hashtext(:key))"
            )
            and isinstance(params, dict)
            and params.get("key") == f"dm_family_crypto:{case['family_id']}"
        )
        if source_lock:
            assert isinstance(name, str)
            await before_lock(name)
        result = await execute(session, statement, *args, **kwargs)
        if source_lock:
            assert isinstance(name, str)
            await after_lock(name)
        return result

    async def coordinate() -> None:
        await holder.arrived.wait()
        await waiter.arrived.wait()
        await pg_race.assert_blocked(pids[second], pids[first])
        async with pg_race.observer() as observer:
            edge["observer_pid"] = await observer.scalar(text("SELECT pg_backend_pid()"))
        edge["blocking_edge_verified"] = True
        holder.release.set()

    async with AsyncExitStack() as stack:
        proof_context = await stack.enter_async_context(_prepared_final(case, case))
        other_context = (
            await stack.enter_async_context(_prepared_final(case, other))
            if competitor != "revoke"
            else None
        )

        async def actor(name: str) -> None:
            async with pg_race.participant(name) as participant:
                session = participant.session
                session.info["invite_race_actor"] = name
                pids[name] = participant.pid
                if name == "other" and competitor == "revoke":
                    await acquire_family_crypto_lock(session, case["family_id"], blocking=True)
                    user = await session.get(User, revoker_id)
                    assert user is not None
                    await units.update_membership(
                        case["family_id"],
                        case["inviter_id"],
                        MembershipUpdate(role=Role.viewer),
                        CurrentUser(user, Principal.user(str(user.id))),
                        session,
                    )
                    statuses[name] = 200
                    return
                prepared_context = proof_context if name == "proof" else other_context
                assert prepared_context is not None
                password_hash, prepared = prepared_context
                try:
                    offer, proof, password = proof_parts(
                        (case if name == "proof" else other)["proof"]
                    )
                    result = await auth._finish_proved_invitation(
                        session,
                        case["request"],
                        offer,
                        proof,
                        password,
                        password_hash=password_hash,
                        prepared=prepared,
                        redis=case["redis"],
                        dispatcher=HeldDispatcher(),
                        response=Response(),
                    )
                    results.append(json.loads(result.body))
                    statuses[name] = 201
                except HTTPException as exc:
                    statuses[name] = exc.status_code

        with patch.object(AsyncSession, "execute", checked_execute):
            await pg_race.run(lambda: actor("proof"), lambda: actor("other"), coordinate)
    await case["mail"].flush()
    # Only demotion sends a replacement-phrase notice to the surviving owner.
    assert len(case["mail"].sent) - mail_before == (competitor == "revoke")
    result = await invitation_committed_state(pg_race, case)
    assert result["inviter_role"] == (Role.viewer if competitor == "revoke" else Role.owner)
    assert result["role_audits"] == (competitor == "revoke")
    assert result["source_disclosed"] is False
    if competitor != "revoke":
        assert result["source_holder"] == case["inviter_id"]
    result.update(edge, pids=pids, statuses=statuses)
    result["phrases_returned"] = sum(bool(row.get("recovery_code")) for row in results)
    assert result["phrases_returned"] == result["new_families"]
    assert result["new_keys"] == result["new_people"] == result["new_families"]
    return result


async def run_invite_guess_race(
    pg_race: PgRaceHarness,
    case: dict[str, Any],
    *,
    first: Literal["miss", "correct"],
    authenticated: bool,
) -> dict[str, Any]:
    # A known account's anonymous ceremony must consume valid proof only to send
    # them to normal sign-in. Its short proof check locks only the challenge row,
    # so this race proves that row lock, independently of final family locks.
    known = await start_pg_invite(case, kind="join", email=case["owner_email"], member_id=None)
    offer_proof: PgInviteProof = known["proof"]
    handle = offer_proof.headers()
    req: PgInviteProof | CapabilityInvitationAcceptRequest = offer_proof
    path = "/auth/invitations/verify"
    if authenticated:
        response = await case["client"].post(
            "/invitations/accept/start", headers={**case["headers"], **handle}, json={}
        )
        assert response.status_code == 202, response.text
        await case["mail"].flush()
        req = CapabilityInvitationAcceptRequest(
            challenge_id=response.json()["challenge_id"],
            code=case["mail"].last_code(case["owner_email"]),
        )
        path = "/capabilities/invite/accept"
    wrong = "000000" if req.code != "000000" else "111111"
    miss = (
        offer_proof.with_code(wrong)
        if isinstance(req, PgInviteProof)
        else req.model_copy(update={"code": wrong})
    )
    for _ in range(4):
        response = await case["client"].post(
            path,
            json=miss.model_dump(mode="json", exclude_unset=True),
            headers={**case["headers"], **handle} if authenticated else handle,
        )
        assert response.status_code == 400, response.text
    async with pg_race.observer() as session:
        user = await session.get(User, case["inviter_id"])
        assert user is not None
        credentials = (
            user.password_hash,
            user.email_verified_at,
            user.totp_secret,
            user.token_version,
        )
        challenge = await session.get(EmailChallenge, req.challenge_id)
        assert challenge is not None and challenge.attempts == 4
    await case["mail"].flush()
    mail_before = len(case["mail"].sent)
    lock_name = "existing-accept-family-lock" if authenticated else "challenge-row-lock"
    holder = pg_race.checkpoint(f"holder-under-{lock_name}")
    waiter = pg_race.checkpoint(f"waiter-before-{lock_name}")
    holder.start.set()
    waiter.start.set()
    second = "correct" if first == "miss" else "miss"
    pids: dict[str, int] = {}
    statuses: dict[str, int] = {}
    scalar = AsyncSession.scalar
    edge = False

    async def checked_scalar(
        session: AsyncSession, statement: Any, *args: Any, **kwargs: Any
    ) -> Any:
        name = session.info.get("invite_guess_actor")
        descriptions = getattr(statement, "column_descriptions", [])
        challenge_lock = (
            not authenticated
            and name is not None
            and getattr(statement, "_for_update_arg", None) is not None
            and descriptions
            and descriptions[0].get("entity") is EmailChallenge
        )
        if challenge_lock and name == second:
            await holder.arrived.wait()
            waiter.release.set()
            await waiter.pause()
        result = await scalar(session, statement, *args, **kwargs)
        if challenge_lock and name == first:
            await holder.pause()
        return result

    async def checked_invitation(
        session: AsyncSession, token_hash: str, **kwargs: Any
    ) -> Invitation:
        name = session.info.get("invite_guess_actor")
        final = kwargs.get("lock", True) and name is not None
        if final and name == second:
            await holder.arrived.wait()
            waiter.release.set()
            await waiter.pause()
        invitation = await get_valid_invitation_by_hash(session, token_hash, **kwargs)
        if final and name == first:
            await holder.pause()
        return invitation

    async def actor(name: str) -> None:
        async with pg_race.participant(name) as participant:
            pids[name] = participant.pid
            participant.session.info["invite_guess_actor"] = name
            try:
                if authenticated:
                    user = await participant.session.get(User, case["inviter_id"])
                    assert user is not None
                    await capability_api.invite_accept(
                        miss if name == "miss" else req,
                        case["request"],
                        x_capability_handle=handle[HANDLE],
                        current=CurrentUser(user, Principal.user(str(user.id))),
                        session=participant.session,
                        redis=case["redis"],
                    )
                    statuses[name] = 200
                else:
                    await auth.verify_invitation(
                        miss if name == "miss" else req,
                        case["request"],
                        Response(),
                        participant.session,
                        case["redis"],
                        HeldDispatcher(),
                        x_capability_handle=handle[HANDLE],
                    )
                    pytest.fail("Known-account proof bypassed ordinary sign-in")
            except HTTPException as exc:
                statuses[name] = exc.status_code
                if exc.status_code == 409:
                    assert isinstance(exc.detail, dict)
                    assert exc.detail["code"] == "sign_in_required"

    async def coordinate() -> None:
        nonlocal edge
        await holder.arrived.wait()
        await waiter.arrived.wait()
        await pg_race.assert_blocked(pids[second], pids[first])
        edge = True
        holder.release.set()

    with (
        patch.object(AsyncSession, "scalar", checked_scalar),
        patch.object(capability_api, "get_valid_invitation_by_hash", checked_invitation),
    ):
        await pg_race.run(lambda: actor("miss"), lambda: actor("correct"), coordinate)
    async with pg_race.observer() as session:
        challenge = await session.get(EmailChallenge, req.challenge_id)
        invite = await session.get(Invitation, known["invite_id"])
        user = await session.get(User, case["inviter_id"])
        assert user is not None and challenge is not None and invite is not None
        assert (credentials[0], credentials[2], credentials[3]) == (
            user.password_hash,
            user.totp_secret,
            user.token_version,
        )
        accepted = authenticated and first == "correct"
        if accepted:
            assert user.email_verified_at is not None
        else:
            assert user.email_verified_at == credentials[1]
        assert invite.status.value == ("accepted" if accepted else "pending")
        if challenge.consumed_at is not None:
            assert challenge.payload is None
        else:
            assert challenge.expires_at <= dt.datetime.now(dt.UTC)
        result = {
            "pids": pids,
            "statuses": statuses,
            "blocking_edge_verified": edge,
            "attempts": challenge.attempts,
            "consumed": challenge.consumed_at is not None,
        }
    await case["mail"].flush()
    assert len(case["mail"].sent) == mail_before
    return result


async def run_invite_admission_race(
    pg_race: PgRaceHarness,
    case: dict[str, Any],
    *,
    first: Literal["proof", "other"],
    resource: Literal["slot", "kdf"],
) -> dict[str, Any]:
    if resource == "slot":
        # Its own address: the join already spent part of that recipient's invitation-mail
        # budget (3/hour, invite emails and proof codes together).
        case.update(
            await start_pg_invite(
                case,
                kind="graduation",
                email=f"pg-graduate-{uuid.uuid4().hex}@example.com",
                member_id=case["member_id"],
            )
        )
        case["emails"].append(case["email"])
    holder = pg_race.checkpoint("holder-under-real-admission-lease")
    waiter = pg_race.checkpoint("waiter-before-admission-attempt")
    holder.start.set()
    waiter.start.set()
    name_in_context: ContextVar[str] = ContextVar("invite_admission_actor", default="")
    second = "other" if first == "proof" else "proof"
    statuses: dict[str, int] = {}
    pids: dict[str, int] = {}
    work_module, work_name = (
        (auth, "_invitation_kdf") if resource == "slot" else (cost_admission, "_thread_work")
    )
    original_work = getattr(work_module, work_name)
    paused = False

    async def checked_work(operation: Callable[[], Any], **kwargs: Any) -> Any:
        nonlocal paused
        result = await original_work(operation, **kwargs)
        if name_in_context.get() == first and not paused:
            paused = True
            # Hold the resource being tested before source/destination preparation.
            # Graduation pauses after KDF cleanup: two actors + the graduation
            # holder leave a connection for the loser's real lease attempt.
            await holder.pause()
        return result

    async def actor(name: str) -> None:
        token = name_in_context.set(name)
        try:
            async with pg_race.participant(name) as participant:
                pids[name] = participant.pid
                try:
                    if name == second:
                        await holder.arrived.wait()
                        waiter.release.set()
                        await waiter.pause()
                        # This actor has a distinct PG connection; probe the real lease
                        # without spending another checkout from the bounded pool.
                        key = "dm_invite_graduation" if resource == "slot" else "dm_kdf"
                        assert (
                            await participant.session.scalar(
                                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                                {"key": f"{key}:{case['family_id']}"},
                            )
                            is False
                        )
                    result = await auth.verify_invitation(
                        case["proof"],
                        case["request"],
                        Response(),
                        participant.session,
                        case["redis"],
                        HeldDispatcher(),
                        x_capability_handle=case["proof"]._handle,
                    )
                    body = json.loads(result.body)
                    assert body["access_token"] and body["refresh_token"]
                    statuses[name] = 201
                except HTTPException as exc:
                    statuses[name] = exc.status_code
                    if name == second:
                        assert exc.status_code == 503
                        assert exc.detail["code"] == (
                            "resource_busy" if resource == "slot" else "kdf_busy"
                        )
                        assert exc.headers and exc.headers.get("Retry-After")
                finally:
                    if name == second:
                        holder.release.set()
        finally:
            name_in_context.reset(token)

    # Admission is deliberately nonblocking: its loser must return 503, so no
    # pg_blocking_pids edge is claimed here. The actual lease is checked above.
    with patch.object(work_module, work_name, checked_work):
        await pg_race.run(lambda: actor("proof"), lambda: actor("other"))
    response = await case["client"].post(
        "/auth/invitations/verify",
        json=case["proof"].model_dump(mode="json", exclude_unset=True),
        headers=case["proof"].headers(),
    )
    assert response.status_code == 400, response.text
    result = await invitation_committed_state(pg_race, case)
    result.update(pids=pids, statuses=statuses, retry_status=response.status_code)
    return result
