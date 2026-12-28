"""Break-glass emergency access — grants, requests, and the delayed release.

Every path here preserves the two invariants (see app/models/breakglass.py):
the data owner pre-authorised the access (an active ``BreakGlassGrant``), and the
owner had a veto window before anything released. Release reuses the physician
report-link machinery (report_share.create_report_link) — a break-glass release
is just a report link the owner authorised in advance, minted after the window.

Nothing here publishes realtime hints: the API layer commits first, then publishes to
both families (a hint sent before commit can make a client refetch stale state).
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import AuditDetails, record_audit
from app.models.audit import ActorType, AuditAction
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.family import FamilyMember, Membership, Role
from app.models.report import ProfileShareLink
from app.models.schedule import Notification
from app.schemas import REPORT_SECTIONS
from app.security.principal import Principal
from app.services.email import capability_link
from app.services.erasure.guard import pending_erasure_predicate, subject_erasure_pending
from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy
from app.services.integration_authority import subject_live
from app.services.private_egress import lock_source_egress_families
from app.services.report_sections import LEGACY_DEFAULT_SECTIONS, ReportSelectionError
from app.services.report_share import REPORT_UNAVAILABLE, create_report_link, link_sections


async def retire_grant_blobs(session: AsyncSession, grant: BreakGlassGrant, *, reason: str) -> int:
    """Every sealed copy of a grant (snapshot and released copies); see app.services.outward."""
    from app.services import outward

    return await outward.retire_grant_blobs(session, grant, reason=reason)


RELEASE_PRINCIPAL = Principal.worker("break-glass")


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


def _aware(dt: datetime.datetime) -> datetime.datetime:
    return dt.replace(tzinfo=datetime.UTC) if dt.tzinfo is None else dt


def emergency_unavailable() -> HTTPException:
    """The ONE grantee-facing refusal for emergency access. An unknown or foreign
    request or person, a switched-off grant, an ended connection, a lapsed link and a
    pending erasure all answer this same 404, so the grantee can never tell an erasure
    from a revocation. Fixed copy: web/Android/iOS ``REPORT_UNAVAILABLE_MESSAGE``."""
    return HTTPException(404, REPORT_UNAVAILABLE)


async def _self_member(session: AsyncSession, family_id: uuid.UUID) -> FamilyMember | None:
    rows = list(
        (
            await session.execute(select(FamilyMember).where(FamilyMember.family_id == family_id))
        ).scalars()
    )
    return next((m for m in rows if m.is_self), None) or (rows[0] if rows else None)


async def active_grant_for(
    session: AsyncSession,
    *,
    owner_family_id: uuid.UUID,
    connection_id: uuid.UUID,
    member_id: uuid.UUID,
) -> BreakGlassGrant | None:
    return (
        await session.execute(
            select(BreakGlassGrant).where(
                BreakGlassGrant.family_id == owner_family_id,
                BreakGlassGrant.connection_id == connection_id,
                BreakGlassGrant.member_id == member_id,
                BreakGlassGrant.active.is_(True),
                # An erasing person's grant reads as switched off: the same cheap refusal.
                ~pending_erasure_predicate(family_id=owner_family_id, member_id=member_id),
            )
        )
    ).scalar_one_or_none()


async def create_request(
    session: AsyncSession,
    *,
    connection: UnitConnection,
    grant: BreakGlassGrant,
    requested_by_user_id: uuid.UUID,
    reason: str | None,
) -> BreakGlassRequest:
    """Invoke a grant. Assumes the caller has already verified the connection is accepted,
    involves the caller's family, and that ``grant`` is the active grant for the target."""
    locked_grant, locked_connection = await _locked_grant(session, grant.id)
    if (
        locked_grant is None
        or locked_connection is None
        or not await _grant_allowed(session, locked_grant, locked_connection, requested_by_user_id)
    ):
        raise emergency_unavailable()
    grant, connection = locked_grant, locked_connection
    # One live request per grant — if a pending one exists, return it (idempotent).
    # Serialise invocations of this grant first: without the lock two concurrent requests
    # (a double tap, a retry racing its original) both saw "none pending" and both inserted.
    # On Postgres the second waits here until the first commits, and its lookup below is a
    # fresh READ COMMITTED statement that sees the committed row. SQLite renders no
    # FOR UPDATE; its single writer serialises anyway. The unique index
    # uq_break_glass_requests_pending_grant holds the same rule in the database. It can't be
    # violated here: inserting a request takes a key share lock on its grant row, so nothing
    # else can add one while this lock is held.
    await session.execute(
        select(BreakGlassGrant.id).where(BreakGlassGrant.id == grant.id).with_for_update()
    )
    existing = await session.scalar(
        select(BreakGlassRequest).where(
            BreakGlassRequest.grant_id == grant.id, BreakGlassRequest.status == "pending"
        )
    )
    if existing is not None:
        return existing
    if is_sealed_grant(grant) and (grant.epoch_released or grant.created_by_user_id is None):
        # The recovery service would refuse this hold: the epoch was already released, or the
        # sealed Share B names a login and address that no longer match (the creator changed
        # their address, or their login is gone). Refuse before a request and its bell exist;
        # the owner family's list already reads "needs new keys".
        raise emergency_unavailable()

    member = await session.get(FamilyMember, grant.member_id)
    req = BreakGlassRequest(
        grant_id=grant.id,
        family_id=grant.family_id,  # owner family
        requested_by_user_id=requested_by_user_id,
        reason=(reason or "").strip()[:300] or None,
        veto_deadline=_now() + datetime.timedelta(hours=grant.delay_hours),
        status="pending",
        # The history's snapshot: a later rename or edit never reaches the grantee.
        # A device-held family's name lives in display_name_ciphertext; the plaintext column is
        # "" at rest and only RAM may hold the decrypted name, so it is never copied into this
        # Tier-0 column (the history falls back to the live value, as for a pre-snapshot row).
        member_name=member.display_name
        if member is not None and not member.display_name_ciphertext
        else None,
        sections=grant.sections or "",
        include_private=grant.include_private,
    )
    session.add(req)
    await session.flush()
    if grant.wrapped_share_b is not None:
        from app.models.user import User
        from app.services.recovery_hsm_client import get_recovery_hsm_client

        owner_user = (
            await session.get(User, grant.created_by_user_id)
            if grant.created_by_user_id is not None
            else None
        )
        if owner_user is None:
            owner_user = await session.scalar(
                select(User)
                .join(Membership, Membership.user_id == User.id)
                .where(Membership.family_id == grant.family_id, Membership.role == Role.owner)
                .limit(1)
            )
        if owner_user is None:
            raise emergency_unavailable()
        hsm = get_recovery_hsm_client()
        if await session.scalar(
            select(BreakGlassRequest.id)
            .where(BreakGlassRequest.grant_id == grant.id, BreakGlassRequest.status == "cancelled")
            .limit(1)
        ):
            # A timer that outlived its cancelled request (a key change) would block this one.
            await hsm.veto_breakglass_grant(grant_id=grant.id)
        await hsm.start_breakglass_hold(
            request_id=req.id,
            grant_id=grant.id,
            wrapped_share_b=grant.wrapped_share_b,
            owner_email=owner_user.email,
            # A device-sealed grant's Share B is the v5 frame, bound to its key epoch and to
            # the login whose address is sent.
            epoch=grant.key_epoch if is_sealed_grant(grant) else None,
            owner_user_id=owner_user.id if is_sealed_grant(grant) else None,
        )

    # Notify the OWNER — they can veto during the window. member_id is the grant's person
    # (a member of the owner family); no owner health data is stored on the notification.
    session.add(
        Notification(
            family_id=grant.family_id,
            member_id=grant.member_id,
            kind="break_glass",
            source_record_id=req.id,
            due_on=datetime.date.today(),
        )
    )
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(requested_by_user_id),
        action=AuditAction.break_glass_request,
        family_id=grant.family_id,
        resource=str(grant.member_id),
        reason=f"emergency access requested via connection {connection.id}",
    )
    return req


async def _open_tno_breakglass_2of2(
    grant: BreakGlassGrant, req: BreakGlassRequest, grantee_family_id: uuid.UUID
) -> Any:
    """Reconstruct the owner's scoped ``VaultKeyBundle`` in RAM from Share A + Share B."""
    import struct

    import httpx
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    from app.security.envelope import unwrap_key_from_xwing
    from app.security.grant_context import resolve_vault_bundle_for_family
    from app.security.vault_grant import VaultKeyBundle
    from app.security.xwing import xwing_keygen_derand
    from app.services.recovery_hsm_client import get_recovery_hsm_client

    if not (grant.wrapped_share_a and grant.wrapped_share_b and grant.wrapped_vault_bundle):
        return None
    grantee_bundle = resolve_vault_bundle_for_family(grantee_family_id)
    try:
        if grantee_bundle.priv_vault_seed is None:
            return None
        kp = xwing_keygen_derand(bytes(grantee_bundle.priv_vault_seed))
    finally:
        grantee_bundle.zeroize()
    try:
        share_a = unwrap_key_from_xwing(
            kp, grant.wrapped_share_a, aad=f"dm-bg-share-a-v3|{grant.id}".encode("ascii")
        )
    finally:
        kp.zeroize()
    try:
        share_b = await get_recovery_hsm_client().release_breakglass_share_b(
            request_id=req.id, grant_id=grant.id
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 425:
            return "too_early"
        if exc.response.status_code in (404, 409):
            return "vetoed_or_missing"
        raise
    aad = f"dm-bg-2of2-v3|{grant.family_id}|{grant.id}".encode("ascii")
    combo_key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"dm-bg-2of2|" + aad
    ).derive(share_a + share_b)
    nonce, ct = grant.wrapped_vault_bundle[:12], grant.wrapped_vault_bundle[12:]
    pt = AESGCM(combo_key).decrypt(nonce, ct, aad)
    key_epoch, flags = struct.unpack(">HB", pt[:3])
    off = 3
    dk_std = bytearray(pt[off : off + 32])
    off += 32
    dk_priv = None
    if flags & 0x01:
        dk_priv = bytearray(pt[off : off + 32])
        off += 32
    pv_seed = None
    if flags & 0x02:
        pv_seed = bytearray(pt[off : off + 32])
        off += 32
    pvp_seed = None
    if flags & 0x04:
        pvp_seed = bytearray(pt[off : off + 32])
        off += 32
    return VaultKeyBundle(
        family_id=grant.family_id,
        key_epoch=key_epoch,
        dk_standard=dk_std,
        dk_private=dk_priv,
        priv_vault_seed=pv_seed,
        priv_vault_private_seed=pvp_seed,
    )


async def veto_request(
    session: AsyncSession, *, req: BreakGlassRequest, actor_user_id: uuid.UUID
) -> None:
    if req.status != "pending":
        return
    req.status = "vetoed"
    from app.services.recovery_hsm_client import get_recovery_hsm_client

    await get_recovery_hsm_client().veto_breakglass_hold(request_id=req.id)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(actor_user_id),
        action=AuditAction.break_glass_veto,
        family_id=req.family_id,
        resource=str(req.id),
    )


async def _locked_grant(
    session: AsyncSession, grant_id: uuid.UUID
) -> tuple[BreakGlassGrant | None, UnitConnection | None]:
    """Freeze the owner's full egress set before grant/request locks or revocation."""
    binding = (
        await session.execute(
            select(
                BreakGlassGrant.family_id,
                UnitConnection.requester_family_id,
                UnitConnection.addressee_family_id,
            )
            .join(BreakGlassGrant, BreakGlassGrant.connection_id == UnitConnection.id)
            .where(BreakGlassGrant.id == grant_id)
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    if binding is None:
        return None, None
    owner_family_id, *bridge_families = binding
    families = set(bridge_families)
    await lock_source_egress_families(
        session,
        family_id=owner_family_id,
        sources=(),
        additional_family_ids=frozenset(families),
    )
    grant = await session.scalar(
        select(BreakGlassGrant)
        .where(BreakGlassGrant.id == grant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    connection = (
        await session.get(UnitConnection, grant.connection_id, populate_existing=True)
        if grant
        else None
    )
    if (
        grant is None
        or grant.family_id != owner_family_id
        or connection is None
        or {connection.requester_family_id, connection.addressee_family_id} != families
    ):
        return None, None
    return grant, connection


async def lock_grant(
    session: AsyncSession, grant_id: uuid.UUID
) -> tuple[BreakGlassGrant | None, UnitConnection | None]:
    """The owner's grant writes (edit, switch-off, delete) take the cut's order: the full
    family freeze, then the grant row, then its links and requests. ``(None, None)`` when the
    grant or its connection binding is gone."""
    return await _locked_grant(session, grant_id)


async def break_glass_enabled(
    session: AsyncSession,
    user_id: uuid.UUID | None,
    family_id: uuid.UUID,
    *,
    write: bool = True,
) -> bool:
    """The operator's ``break_glass`` switch for this login and family."""
    return (
        await evaluate_target_policy(
            session,
            PolicyActor(user_id),
            family_id,
            "break_glass",
            PolicyAction("execute" if write else "read", "family"),
        )
    ).allowed


async def _grant_allowed(
    session: AsyncSession,
    grant: BreakGlassGrant,
    connection: UnitConnection,
    requester_id: uuid.UUID | None,
) -> bool:
    if not grant.active or connection.status != ConnectionStatus.accepted:
        return False
    if grant.family_id not in {connection.requester_family_id, connection.addressee_family_id}:
        return False
    if not await subject_live(session, family_id=grant.family_id, member_id=grant.member_id):
        return False
    # Switching the feature off stops releases on either side, not just the client UI.
    if not await break_glass_enabled(
        session, grant.created_by_user_id, grant.family_id
    ) or not await break_glass_enabled(
        session, requester_id, connection.other_family(grant.family_id)
    ):
        return False
    for user_id, family_id, feature in (
        (grant.created_by_user_id, grant.family_id, "reports"),
        (requester_id, connection.other_family(grant.family_id), None),
    ):
        if not (
            await evaluate_target_policy(
                session,
                PolicyActor(user_id),
                family_id,
                feature,
                PolicyAction("execute", "report" if feature else "family"),
            )
        ).allowed:
            return False
        if not await _administers(session, user_id, family_id):
            return False
    return True


async def _administers(
    session: AsyncSession, user_id: uuid.UUID | None, family_id: uuid.UUID
) -> bool:
    role = await session.scalar(
        select(Membership.role).where(
            Membership.user_id == user_id,
            Membership.family_id == family_id,
            Membership.pending_role.is_(None),
        )
    )
    return role in (Role.owner, Role.admin)


async def resolve_request(
    session: AsyncSession,
    *,
    req: BreakGlassRequest,
    actor_user_id: uuid.UUID,
    released: dict[uuid.UUID, Any] | None = None,
) -> tuple[BreakGlassRequest, str | None]:
    """Advance a pending request whose veto window has elapsed. Returns
    ``(request, raw_token)`` — raw_token only when a link is freshly minted this call.
    A device-held family's release mints no live link: its ``EmergencyReleaseOut`` goes
    into ``released`` (keyed by request id) and raw_token stays ``None``.

    Safe to call repeatedly / lazily (idempotent): only a still-``pending`` request past its
    deadline, whose grant is still active and connection still accepted, releases. A withdrawn
    grant (or a severed connection) cancels the request instead of releasing.

    ``actor_user_id`` is who receives the link. Their role in the requesting family is checked
    again under the locks: without it nothing happens, and the request waits for an admin. The
    audit row names them; the request's own row names who asked.
    """
    grant, connection = await _locked_grant(session, req.grant_id)
    current = await session.scalar(
        select(BreakGlassRequest)
        .where(BreakGlassRequest.id == req.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if current is None:
        return req, None
    req = current
    if req.status != "pending":
        return req, None
    if (
        grant is not None
        and connection is not None
        and not await _administers(session, actor_user_id, connection.other_family(grant.family_id))
    ):
        return req, None
    # Pending erasure retires the request at once: never wait for the veto deadline,
    # and never say why (the grantee sees an ordinary cancellation with no link).
    if grant is not None and await subject_erasure_pending(
        session, family_id=grant.family_id, member_id=grant.member_id
    ):
        req.status = "cancelled"
        await session.execute(
            delete(Notification).where(
                Notification.kind == "break_glass", Notification.source_record_id == req.id
            )
        )
        return req, None
    if _now() < _aware(req.veto_deadline):
        return req, None

    if (
        grant is None
        or connection is None
        or req.family_id != grant.family_id
        or req.grant_id != grant.id
        or not await _grant_allowed(session, grant, connection, req.requested_by_user_id)
    ):
        req.status = "cancelled"
        return req, None

    from app.security.tno_metadata import is_tno_v3_family

    # A device-held family: the server holds no key to build the report, so the release hands
    # over the sealed snapshot instead (ADR-0061). A grant still carrying a pre-ADR bundle takes
    # the same path: the server never joins the shares, so that bundle is never opened again.
    if await is_tno_v3_family(session, grant.family_id):
        return await _release_sealed(
            session,
            req=req,
            grant=grant,
            connection=connection,
            actor_user_id=actor_user_id,
            released=released,
        )
    # An empty grant keeps its emergency meaning (every section except cycle), resolved here and
    # never by the ordinary new-input default.
    sections = grant_sections(grant)
    caller_family_id = connection.other_family(grant.family_id)
    from contextlib import nullcontext

    from app.security.grant_context import peek_vault_bundle_for_family, with_vault_bundle
    from app.security.vault_grant import VaultKeyBundle

    already_unlocked = peek_vault_bundle_for_family(grant.family_id)
    if already_unlocked is not None:
        already_unlocked.zeroize()
    reconstructed = None
    if already_unlocked is None and grant.wrapped_vault_bundle is not None:
        reconstructed = await _open_tno_breakglass_2of2(grant, req, caller_family_id)
        if reconstructed == "too_early":
            return req, None
        if reconstructed == "vetoed_or_missing":
            req.status = "cancelled"
            return req, None
    scope_cm = (
        with_vault_bundle(reconstructed)
        if isinstance(reconstructed, VaultKeyBundle)
        else nullcontext()
    )
    try:
        with scope_cm:
            link, raw_token = await create_report_link(
                session,
                family_id=grant.family_id,
                member_id=grant.member_id,
                sections=sections,
                expires_in_days=grant.link_expires_days,
                created_by_user_id=grant.created_by_user_id,
                principal=RELEASE_PRINCIPAL,
                password=None,  # emergency access is frictionless — pre-auth + window protect it
                include_tier2=grant.include_private,
            )
    except ReportSelectionError:
        # A grant whose stored scope this server no longer knows releases nothing (never a
        # broader report, never a 500): the same outcome as a withdrawn grant.
        req.status = "cancelled"
        return req, None
    finally:
        if isinstance(reconstructed, VaultKeyBundle):
            reconstructed.zeroize()
    await session.flush()
    req.status = "released"
    req.released_at = _now()
    req.released_link_id = link.id
    # The history shows what was minted, in the same transaction as the mint.
    req.sections = grant.sections or ""
    req.include_private = grant.include_private
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(actor_user_id),
        action=AuditAction.break_glass_release,
        family_id=grant.family_id,
        resource=str(grant.member_id),
        reason=(
            f"emergency report released [{','.join(sections) or 'all'}], "
            f"private={'yes' if grant.include_private else 'no'}"
        ),
        details=AuditDetails(related_ids=(link.id,)),
    )

    # Notify the grantee family that the link is ready (bell; the API publishes after commit).
    caller_family_id = connection.other_family(grant.family_id)
    grantee_member = await _self_member(session, caller_family_id)
    if grantee_member is not None:
        session.add(
            Notification(
                family_id=caller_family_id,
                member_id=grantee_member.id,
                kind="break_glass",
                source_record_id=req.id,
                due_on=datetime.date.today(),
            )
        )
    return req, raw_token


def grant_sections(grant: BreakGlassGrant) -> list[str]:
    """The sections a release under this grant carries. An empty grant keeps its emergency
    meaning (every section except cycle), resolved here and never by the ordinary new-input
    default."""
    return [s for s in (grant.sections or "").split(",") if s] or list(LEGACY_DEFAULT_SECTIONS)


def link_exceeds(grant: BreakGlassGrant, link: ProfileShareLink) -> bool:
    """Whether a released link goes beyond the grant's CURRENT terms: it carries private
    items the grant no longer includes, or a section the grant no longer covers. A scope this
    server no longer knows (``link_sections`` reads ``[]``) always counts as beyond. Twin of the
    clients' ``editEndsReleasedLink`` (tests/fixtures/break_glass_live_link_v1.json)."""
    if link.include_tier2 and not grant.include_private:
        return True
    sections = link_sections(link)
    return not sections or not set(sections) <= set(grant_sections(grant))


async def live_released_links(
    session: AsyncSession, grant_id: uuid.UUID
) -> list[tuple[uuid.UUID, ProfileShareLink]]:
    """``(request id, link)`` for every emergency link released under a grant that still opens:
    not revoked and not expired."""
    rows = (
        await session.execute(
            select(BreakGlassRequest.id, BreakGlassRequest.released_link_id).where(
                BreakGlassRequest.grant_id == grant_id,
                BreakGlassRequest.released_link_id.is_not(None),
            )
        )
    ).all()
    now = _now()
    live: list[tuple[uuid.UUID, ProfileShareLink]] = []
    for request_id, link_id in rows:
        link = await session.get(ProfileShareLink, link_id) if link_id is not None else None
        if link is not None and link.revoked_at is None and _aware(link.expires_at) > now:
            live.append((request_id, link))
    return live


async def end_links_beyond_terms(
    session: AsyncSession, grant: BreakGlassGrant, *, principal: Principal
) -> int:
    """Rule A: after the owner changes a grant's sections or private opt-in, end every
    live released link that goes beyond the new terms, so a narrowed grant never keeps (or, by a
    reissue, re-mints) the wider copy. A widening, or a veto-window or link-lifetime change,
    leaves live links alone. The request keeps its ``released`` status, as when the owner revokes
    a link directly; its "link ready" bell goes. Runs under the caller's grant lock. Returns the
    number of links ended."""
    ended = [
        (request_id, link)
        for request_id, link in await live_released_links(session, grant.id)
        if link_exceeds(grant, link)
    ]
    for _, link in ended:
        link.revoked_at = _now()
        await record_audit(
            session,
            actor_type=principal.actor_type,
            actor_id=principal.actor_id,
            action=AuditAction.report_link_revoke,
            family_id=grant.family_id,
            resource=str(link.member_id),
            reason=str(link.id),
        )
    if ended:
        await session.execute(
            delete(Notification)
            .where(
                Notification.kind == "break_glass",
                Notification.source_record_id.in_([request_id for request_id, _ in ended]),
            )
            .execution_options(synchronize_session="fetch")
        )
    return len(ended)


async def revoke_grant_links(session: AsyncSession, grant_id: uuid.UUID) -> int:
    """Revoke any emergency report link already released under a grant. Called when the owner
    deletes or deactivates the grant — the released link is password-less and may carry Tier-2
    data, so cutting the grant MUST also cut the outstanding link (not just block new requests).
    Returns the number of links revoked."""
    link_ids = [
        lid
        for (lid,) in (
            await session.execute(
                select(BreakGlassRequest.released_link_id).where(
                    BreakGlassRequest.grant_id == grant_id,
                    BreakGlassRequest.released_link_id.is_not(None),
                )
            )
        ).all()
        if lid is not None
    ]
    revoked = 0
    for lid in link_ids:
        link = await session.get(ProfileShareLink, lid)
        if link is not None and link.revoked_at is None:
            link.revoked_at = _now()
            revoked += 1
    return revoked


async def retire_grant_requests(
    session: AsyncSession, grant_id: uuid.UUID, *, reason: str | None = None, veto: bool = True
) -> None:
    """Switching a grant off retires its requests at once, as an erasure cut and a
    disconnect do: pending ones are cancelled and their break-glass bells go. Whatever
    ended access, the grantee then sees one ``cancelled`` state. Metadata only.

    ``veto=False`` tells the recovery service nothing yet: its veto is final, so a transaction
    that may still roll back leaves it to the grant's next request."""
    from app.services.recovery_hsm_client import get_recovery_hsm_client

    del reason
    rows = (
        await session.execute(
            select(BreakGlassRequest.id, BreakGlassRequest.status).where(
                BreakGlassRequest.grant_id == grant_id
            )
        )
    ).all()
    request_ids = [rid for rid, _ in rows]
    pending_ids = [rid for rid, st in rows if st == "pending"]
    if not request_ids:
        return
    await session.execute(
        update(BreakGlassRequest)
        .where(BreakGlassRequest.id.in_(request_ids), BreakGlassRequest.status == "pending")
        .values(status="cancelled")
        .execution_options(synchronize_session="fetch")
    )
    await session.execute(
        delete(Notification)
        .where(Notification.kind == "break_glass", Notification.source_record_id.in_(request_ids))
        .execution_options(synchronize_session="fetch")
    )
    hsm = get_recovery_hsm_client()
    if pending_ids and veto:
        await hsm.veto_breakglass_grant(grant_id=grant_id)


async def sever_emergency_access(
    session: AsyncSession,
    *,
    family_a: uuid.UUID,
    family_b: uuid.UUID,
    actor_user_id: uuid.UUID | None = None,
    principal: Principal | None = None,
) -> int:
    """Disconnect ends emergency access between two families in BOTH directions: every grant
    on any connection between the pair (current and historical — a grant a pre-fix disconnect
    left alive on an older connection is caught too) is switched off, still-pending requests
    are cancelled and already-released (password-less, possibly Tier-2) report links are
    revoked. Grants are deactivated, not deleted, so the request history keeps its trail.
    Access-reducing only; never decrypts, never publishes. Returns the number of grants
    changed."""
    if principal is None:
        if actor_user_id is None:
            raise ValueError("emergency revocation actor required")
        principal = Principal.user(str(actor_user_id))
    pair = (family_a, family_b)
    pair_connections = select(UnitConnection.id).where(
        UnitConnection.requester_family_id.in_(pair),
        UnitConnection.addressee_family_id.in_(pair),
    )
    grants = list(
        (
            await session.execute(
                select(BreakGlassGrant).where(BreakGlassGrant.connection_id.in_(pair_connections))
            )
        ).scalars()
    )
    changed = 0
    for grant in grants:
        links = await revoke_grant_links(session, grant.id)
        requests = list(
            (
                await session.execute(
                    select(BreakGlassRequest).where(BreakGlassRequest.grant_id == grant.id)
                )
            ).scalars()
        )
        from app.services.recovery_hsm_client import get_recovery_hsm_client

        hsm = get_recovery_hsm_client()
        cancelled = 0
        for req in requests:
            if req.status == "pending":
                req.status = "cancelled"
                cancelled += 1
        if cancelled:
            await hsm.veto_breakglass_grant(grant_id=grant.id)
        if requests:
            # The owner's "review/veto" and the grantee's "ready" bell entries would otherwise
            # deep-link to an emergency panel that no longer exists for this pair.
            await session.execute(
                delete(Notification).where(
                    Notification.kind == "break_glass",
                    Notification.source_record_id.in_([r.id for r in requests]),
                )
            )
        was_active = grant.active
        grant.active = False
        clear_emergency_keys(grant)
        await retire_grant_blobs(session, grant, reason="emergency access severed")
        if links or cancelled or was_active:
            await record_audit(
                session,
                actor_type=principal.actor_type,
                actor_id=principal.actor_id,
                action=AuditAction.break_glass_grant_revoke,
                family_id=grant.family_id,
                resource=str(grant.id),
                reason=(
                    f"connection revoked; {links} released link(s) revoked; "
                    f"{cancelled} pending request(s) cancelled"
                ),
            )
            changed += 1
    return changed


async def reissue_release(
    session: AsyncSession,
    *,
    req: BreakGlassRequest,
    grant: BreakGlassGrant,
    old_link: ProfileShareLink,
    actor_user_id: uuid.UUID,
) -> str:
    """Replace a released emergency link whose one-time URL was lost (a dropped response or a
    refresh used to strand it, leaving only a NEW request with a NEW veto window mid-emergency).

    The previous link stops working. The replacement copies the RELEASED link's scope
    (sections, conditions, Tier-2 opt-in, window) — never the grant's current terms — and its
    expiry, so a reissue can never widen what was released or keep it open longer. A released
    link that goes beyond the grant's current terms is never replaced: narrowing the grant
    ends such a link, and this refuses one that survived. No new veto window: the owner already
    let this release through. The caller has checked eligibility
    (connection accepted, grant active, request released, link live). Returns the raw token
    (shown once; only its hash is stored); never publishes."""
    current_grant, connection = await _locked_grant(session, grant.id)
    if (
        current_grant is None
        or connection is None
        # An erasing subject's release is never replaced, and is refused exactly
        # like a revoked one: the same refusal for every reason.
        or await subject_erasure_pending(
            session, family_id=current_grant.family_id, member_id=current_grant.member_id
        )
        or not await _grant_allowed(session, current_grant, connection, actor_user_id)
    ):
        raise emergency_unavailable()
    grant = current_grant
    current = await session.get(BreakGlassRequest, req.id, populate_existing=True)
    current_link = await session.get(ProfileShareLink, old_link.id, populate_existing=True)
    if (
        current is None
        or current.status != "released"
        or current_link is None
        or current.released_link_id != current_link.id
        or current.grant_id != grant.id
        or current_link.revoked_at is not None
        or _aware(current_link.expires_at) <= _now()
    ):
        raise emergency_unavailable()
    req = current
    old_link = current_link
    # An unknown-only stored scope is unavailable, and a scope beyond the grant's
    # current terms is never re-minted: refuse before retiring the old link.
    sections = link_sections(old_link)
    if not sections or link_exceeds(grant, old_link):
        raise emergency_unavailable()
    from app.security.tno_metadata import is_tno_v3_family

    # A device-held family's pre-ADR-0061 link could only be rebuilt by joining the shares on
    # the server, which no longer happens: it ends like any other unavailable link.
    if await is_tno_v3_family(session, grant.family_id):
        raise emergency_unavailable()
    old_link.revoked_at = _now()
    caller_family_id = connection.other_family(grant.family_id)
    from contextlib import nullcontext

    from app.security.grant_context import peek_vault_bundle_for_family, with_vault_bundle
    from app.security.vault_grant import VaultKeyBundle

    already_unlocked = peek_vault_bundle_for_family(grant.family_id)
    if already_unlocked is not None:
        already_unlocked.zeroize()
    reconstructed = None
    if already_unlocked is None and grant.wrapped_vault_bundle is not None:
        reconstructed = await _open_tno_breakglass_2of2(grant, req, caller_family_id)
        if reconstructed in ("too_early", "vetoed_or_missing"):
            raise emergency_unavailable()
    scope_cm = (
        with_vault_bundle(reconstructed)
        if isinstance(reconstructed, VaultKeyBundle)
        else nullcontext()
    )
    try:
        with scope_cm:
            link, raw_token = await create_report_link(
                session,
                family_id=grant.family_id,
                member_id=grant.member_id,
                sections=sections,
                expires_in_days=grant.link_expires_days,
                created_by_user_id=grant.created_by_user_id,
                principal=RELEASE_PRINCIPAL,
                password=None,
                condition_ids=[uuid.UUID(c) for c in old_link.condition_ids.split(",") if c]
                or None,
                include_tier2=old_link.include_tier2,
                window_days=old_link.window_days,
                expires_at=_aware(old_link.expires_at),  # never extended
            )
    except ReportSelectionError:
        raise emergency_unavailable() from None
    finally:
        if isinstance(reconstructed, VaultKeyBundle):
            reconstructed.zeroize()
    await session.flush()
    req.released_link_id = link.id
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(actor_user_id),
        action=AuditAction.break_glass_release,
        family_id=grant.family_id,
        resource=str(grant.member_id),
        reason="emergency link reissued; previous link revoked",
        details=AuditDetails(related_ids=(link.id,)),
    )
    return raw_token


# --- device-sealed emergency copies (ADR-0061) ----------------------------------------

# Exact sizes of the device-made values: Share A wrapped to the contact's vault key, the v5
# Share B frame wrapped to the recovery service, and K_emergency sealed under a family key.
_XWING_WRAP_OVERHEAD = 1120 + 12 + 16
SHARE_A_WRAPPED_LEN = _XWING_WRAP_OVERHEAD + 32
SHARE_B_WRAPPED_LEN = _XWING_WRAP_OVERHEAD + 110
EMERGENCY_KEY_WRAPPED_LEN = 1 + 12 + 32 + 16
# How long an unreleased snapshot is kept when no device refreshes it.
SNAPSHOT_LIFETIME = datetime.timedelta(days=90)


def _conflict(code: str, message: str) -> HTTPException:
    from app.services.outward import outward_error

    return outward_error(409, code, message)


def is_sealed_grant(grant: BreakGlassGrant) -> bool:
    """A grant whose emergency copy is sealed on a device (it has emergency keys)."""
    return grant.wrapped_emergency_key is not None


def clear_emergency_keys(grant: BreakGlassGrant) -> None:
    """Switching a grant off or severing it drops every key it held. The epoch number stays,
    so a later set of keys must move past it."""
    grant.wrapped_share_a = None
    grant.wrapped_share_b = None
    grant.wrapped_vault_bundle = None
    grant.wrapped_emergency_key = None
    grant.sealed_approval = None


async def retire_grant_snapshot(
    session: AsyncSession,
    grant: BreakGlassGrant,
    *,
    reason: str,
    keep: uuid.UUID | None = None,
) -> int:
    """The grant's unreleased snapshot (and any reservation, except ``keep``) goes; a
    released copy stays with its link until that link is revoked or expires."""
    from app.models.outward import BLOB_RELEASED, OutwardBlob
    from app.services.outward import PURPOSE_EMERGENCY, retire_blobs

    ids = set(
        await session.scalars(
            select(OutwardBlob.id).where(
                OutwardBlob.family_id == grant.family_id,
                OutwardBlob.purpose == PURPOSE_EMERGENCY,
                OutwardBlob.owner_id == grant.id,
                OutwardBlob.state != BLOB_RELEASED,
            )
        )
    )
    if keep is not None:
        ids.discard(keep)
    return await retire_blobs(session, ids, reason=reason, family_id=grant.family_id)


async def apply_emergency_keys(
    session: AsyncSession,
    grant: BreakGlassGrant,
    *,
    epoch: int,
    wrapped_share_a: bytes,
    wrapped_share_b: bytes,
    wrapped_emergency_key: bytes,
    approval: bytes,
    grantee_family_id: uuid.UUID,
) -> None:
    """Store one emergency key epoch made on the owner's device, with the sealed
    approval of the settings it was made for. The caller holds the grant lock.
    The server checks shapes and the slot only; it can open none of them."""
    from app.models.family_key import FamilyKey
    from app.security import outward_seal as seal

    if epoch <= grant.key_epoch:
        raise _conflict("emergency_epoch_stale", "These emergency keys are out of date. Try again.")
    if (
        len(wrapped_share_a) != SHARE_A_WRAPPED_LEN
        or len(wrapped_share_b) != SHARE_B_WRAPPED_LEN
        or len(wrapped_emergency_key) != EMERGENCY_KEY_WRAPPED_LEN
        or not 1 <= len(approval) <= seal.APPROVAL_MAX_LEN
    ):
        raise HTTPException(
            422, {"code": "emergency_keys_invalid", "message": "These emergency keys are invalid."}
        )
    expected = seal.SLOT_PRIVATE if grant.include_private else seal.SLOT_STANDARD
    if (
        seal.wrapped_value_slot(wrapped_emergency_key) != expected
        or seal.wrapped_value_slot(approval) != expected
    ):
        raise HTTPException(
            422,
            {
                "code": "emergency_key_slot",
                "message": "Seal the emergency key with the family key this access covers.",
            },
        )
    # The HSM hold of a pending request carries the current epoch's Share B: a new epoch now
    # would leave that request unreleasable.
    pending = await session.scalar(
        select(BreakGlassRequest.id)
        .where(BreakGlassRequest.grant_id == grant.id, BreakGlassRequest.status == "pending")
        .limit(1)
    )
    if pending is not None:
        raise _conflict(
            "emergency_request_pending",
            "An emergency request is waiting. Decide on it before changing the keys.",
        )
    grantee_fk = await session.scalar(
        select(FamilyKey).where(FamilyKey.family_id == grantee_family_id)
    )
    if grantee_fk is None or grantee_fk.pub_vault is None:
        raise _conflict(
            "grantee_vault_missing", "The other family can't receive emergency access yet."
        )
    grant.wrapped_share_a = wrapped_share_a
    grant.wrapped_share_b = wrapped_share_b
    grant.wrapped_emergency_key = wrapped_emergency_key
    grant.sealed_approval = approval
    grant.wrapped_vault_bundle = None
    grant.key_epoch = epoch
    grant.epoch_released = False
    await retire_grant_snapshot(session, grant, reason="emergency keys replaced")


async def mark_creator_grants_for_rekey(session: AsyncSession, user_id: uuid.UUID) -> None:
    """A sealed grant's Share B is bound to its creator's login and address at keying time, so
    a change of address leaves every such grant unable to release. Mark them as needing new
    keys (the approval stays): the creator's device makes them on its next pass. The caller
    commits."""
    await session.execute(
        update(BreakGlassGrant)
        .where(
            BreakGlassGrant.created_by_user_id == user_id,
            BreakGlassGrant.wrapped_emergency_key.is_not(None),
        )
        .values(epoch_released=True)
    )


async def _share_b_release(
    session: AsyncSession,
    grant: BreakGlassGrant,
    req: BreakGlassRequest,
    grantee_family_id: uuid.UUID,
    epoch: int,
) -> bytes | str:
    """Ask the recovery service for Share B and rewrap it at once to the contact family's
    vault key. The plaintext share is wiped before returning. Returns
    the wrap, or ``"too_early"`` / ``"vetoed_or_missing"`` / ``"no_vault"``."""
    import httpx

    from app.models.family_key import FamilyKey
    from app.security import outward_seal as seal
    from app.security.boundary import verify_pub_vault_mac
    from app.security.envelope import SLOT_STANDARD, wrap_key_to_xwing
    from app.services.recovery_hsm_client import get_recovery_hsm_client

    grantee_fk = await session.scalar(
        select(FamilyKey).where(FamilyKey.family_id == grantee_family_id)
    )
    if grantee_fk is None or grantee_fk.pub_vault is None:
        return "no_vault"
    try:
        await verify_pub_vault_mac(
            grantee_family_id,
            key_epoch=grantee_fk.key_epoch,
            slot=SLOT_STANDARD,
            pub_vault=grantee_fk.pub_vault,
            stored_sig=grantee_fk.pub_vault_sig,
        )
    except PermissionError:
        return "no_vault"
    try:
        raw = await get_recovery_hsm_client().release_breakglass_share_b(
            request_id=req.id, grant_id=grant.id
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 425:
            return "too_early"
        if exc.response.status_code in (404, 409):
            return "vetoed_or_missing"
        raise
    share_b = bytearray(raw)
    try:
        if len(share_b) != 32:
            return "vetoed_or_missing"
        return wrap_key_to_xwing(
            grantee_fk.pub_vault,
            bytes(share_b),
            aad=seal.share_b_release_aad(grant.id, req.id, epoch),
        )
    finally:
        for i in range(len(share_b)):
            share_b[i] = 0


async def _move_snapshot_to_release(
    session: AsyncSession, grant: BreakGlassGrant
) -> tuple[ProfileShareLink, str, Any] | None:
    """The current snapshot MOVES to the release (its envelope
    binds its own blob id, so it is never copied). A token-bearing sealed link is minted
    for it. ``None`` when no ready snapshot of the current epoch exists."""
    from app.models.outward import BLOB_READY, BLOB_RELEASED, EmergencySnapshot, OutwardBlob
    from app.services.outward import SEALING_V1, blob_servable, manifest_eligible

    snapshot = await session.get(EmergencySnapshot, grant.id, populate_existing=True)
    if snapshot is None or snapshot.epoch != grant.key_epoch:
        return None
    blob = await session.scalar(
        select(OutwardBlob)
        .where(OutwardBlob.id == snapshot.blob_id, OutwardBlob.family_id == grant.family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        blob is None
        or blob.state != BLOB_READY
        or not blob_servable(blob, grant.family_id)
        or not await manifest_eligible(session, blob)
    ):
        return None
    link, raw_token = await create_report_link(
        session,
        family_id=grant.family_id,
        member_id=grant.member_id,
        sections=grant_sections(grant),
        expires_in_days=grant.link_expires_days,
        created_by_user_id=grant.created_by_user_id,
        principal=RELEASE_PRINCIPAL,
        password=None,
        include_tier2=grant.include_private,
    )
    link.sealing = SEALING_V1
    link.blob_id = blob.id
    link.activated_at = _now()
    blob.state = BLOB_RELEASED
    blob.expires_at = link.expires_at
    await session.delete(snapshot)
    await session.flush()
    return link, raw_token, blob


async def _release_sealed(
    session: AsyncSession,
    *,
    req: BreakGlassRequest,
    grant: BreakGlassGrant,
    connection: UnitConnection,
    actor_user_id: uuid.UUID,
    released: dict[uuid.UUID, Any] | None,
) -> tuple[BreakGlassRequest, None]:
    """The release of a device-held family's grant: Share B rewrapped to the
    contact, the snapshot moved to a released copy, and the epoch closed. The server never
    holds both shares and never mints a live link."""
    from app.schemas import EmergencyReleaseOut, EmergencySnapshotLink
    from app.security import outward_seal as seal

    caller_family_id = connection.other_family(grant.family_id)
    out: EmergencyReleaseOut | None = None
    link = None
    if not set(grant_sections(grant)) <= set(REPORT_SECTIONS):
        # The sealed copy may hold a section this server no longer knows, so its link could not
        # name it: release nothing, before the recovery service hands over its share.
        req.status = "cancelled"
        return req, None
    if is_sealed_grant(grant) and grant.wrapped_share_a is not None:
        epoch = grant.key_epoch
        wrapped_b = await _share_b_release(session, grant, req, caller_family_id, epoch)
        if wrapped_b == "too_early":
            return req, None
        if isinstance(wrapped_b, str):
            req.status = "cancelled"
            return req, None
        moved = await _move_snapshot_to_release(session, grant)
        snapshot = None
        if moved is not None:
            link, token, blob = moved
            snapshot = EmergencySnapshotLink(
                token=token,
                url=capability_link("report", token),
                as_of=_aware(blob.as_of),
                expires_at=_aware(link.expires_at),
            )
        grant.epoch_released = True
        req.release_epoch = epoch
        out = EmergencyReleaseOut(
            request_id=req.id,
            owner_family_id=grant.family_id,
            epoch=epoch,
            wrapped_share_a=seal.b64u(bytes(grant.wrapped_share_a)),
            wrapped_share_b_release=seal.b64u(wrapped_b),
            snapshot=snapshot,
        )
    else:
        # No emergency keys (a pre-ADR grant the owner's device has not rebuilt): nothing
        # is handed over, and the grantee is told so explicitly.
        out = EmergencyReleaseOut(request_id=req.id, owner_family_id=grant.family_id)
    req.status = "released"
    req.released_at = _now()
    req.released_link_id = link.id if link is not None else None
    if link is not None:
        # The history shows what was minted, in the same transaction as the mint.
        req.sections = grant.sections or ""
        req.include_private = grant.include_private
    if out.epoch is not None:  # without emergency keys nobody received anything
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(actor_user_id),
            action=AuditAction.break_glass_release,
            family_id=grant.family_id,
            resource=str(grant.member_id),
            reason=(
                f"emergency copy released [{','.join(grant_sections(grant))}], "
                f"private={'yes' if grant.include_private else 'no'}, "
                f"copy={'yes' if link is not None else 'no'}"
            ),
            details=AuditDetails(related_ids=(link.id,)) if link is not None else None,
        )
    grantee_member = await _self_member(session, caller_family_id)
    if grantee_member is not None:
        session.add(
            Notification(
                family_id=caller_family_id,
                member_id=grantee_member.id,
                kind="break_glass",
                source_record_id=req.id,
                due_on=datetime.date.today(),
            )
        )
    if released is not None and out is not None:
        released[req.id] = out
    return req, None


async def reissue_sealed_release(
    session: AsyncSession,
    *,
    req: BreakGlassRequest,
    grant: BreakGlassGrant,
    old_link: ProfileShareLink,
    actor_user_id: uuid.UUID,
) -> Any:
    """The same released copy under a new token, the same expiry, the
    previous token revoked, and a fresh Share B wrap. Unavailable once the owner has set a
    new epoch (its Share A is gone). Returns ``EmergencyReleaseOut``."""
    from app.models.outward import BLOB_RELEASED, OutwardBlob
    from app.schemas import EmergencyReleaseOut, EmergencySnapshotLink
    from app.security import outward_seal as seal
    from app.services.outward import SEALING_V1, blob_servable

    current_grant, connection = await _locked_grant(session, grant.id)
    if (
        current_grant is None
        or connection is None
        or await subject_erasure_pending(
            session, family_id=current_grant.family_id, member_id=current_grant.member_id
        )
        or not await _grant_allowed(session, current_grant, connection, actor_user_id)
    ):
        raise emergency_unavailable()
    grant = current_grant
    current = await session.get(BreakGlassRequest, req.id, populate_existing=True)
    current_link = await session.get(ProfileShareLink, old_link.id, populate_existing=True)
    if (
        current is None
        or current.status != "released"
        or current_link is None
        or current.released_link_id != current_link.id
        or current.grant_id != grant.id
        or current_link.revoked_at is not None
        or current_link.blob_id is None
        or _aware(current_link.expires_at) <= _now()
        or current.release_epoch is None
        or current.release_epoch != grant.key_epoch
        or grant.wrapped_share_a is None
    ):
        raise emergency_unavailable()
    req, old_link = current, current_link
    blob = await session.scalar(
        select(OutwardBlob)
        .where(OutwardBlob.id == old_link.blob_id, OutwardBlob.family_id == grant.family_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if blob is None or blob.state != BLOB_RELEASED or not blob_servable(blob, grant.family_id):
        raise emergency_unavailable()
    epoch = grant.key_epoch  # equal to req.release_epoch, checked above
    wrapped_b = await _share_b_release(
        session, grant, req, connection.other_family(grant.family_id), epoch
    )
    if isinstance(wrapped_b, str):
        raise emergency_unavailable()
    sections = link_sections(old_link)
    # As for a live link: a scope beyond the grant's current terms is never re-minted.
    if not sections or link_exceeds(grant, old_link):
        raise emergency_unavailable()
    link, raw_token = await create_report_link(
        session,
        family_id=grant.family_id,
        member_id=grant.member_id,
        sections=sections,
        expires_in_days=grant.link_expires_days,
        created_by_user_id=grant.created_by_user_id,
        principal=RELEASE_PRINCIPAL,
        password=None,
        include_tier2=old_link.include_tier2,
        window_days=old_link.window_days,
        expires_at=_aware(old_link.expires_at),  # never extended
    )
    # The copy moves to the new token; the old row lets go of it first, so revoking it
    # cannot retire the copy.
    old_link.blob_id = None
    old_link.revoked_at = _now()
    link.sealing = SEALING_V1
    link.blob_id = blob.id
    link.activated_at = _now()
    await session.flush()
    req.released_link_id = link.id
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(actor_user_id),
        action=AuditAction.break_glass_release,
        family_id=grant.family_id,
        resource=str(grant.member_id),
        reason="emergency link reissued; previous link revoked",
        details=AuditDetails(related_ids=(link.id,)),
    )
    return EmergencyReleaseOut(
        request_id=req.id,
        owner_family_id=grant.family_id,
        epoch=epoch,
        wrapped_share_a=seal.b64u(bytes(grant.wrapped_share_a)),
        wrapped_share_b_release=seal.b64u(wrapped_b),
        snapshot=EmergencySnapshotLink(
            token=raw_token,
            url=capability_link("report", raw_token),
            as_of=_aware(blob.as_of),
            expires_at=_aware(link.expires_at),
        ),
    )
