"""Containment an operator decides on, shared by the console and the CLI.

Secure account locks like `admin_update_user`, never through `lock_credential_user`: that helper
answers 401 for a missing or inactive row, and the console would read that as its own session
ending. The password wraps no key, so invalidating it costs no data, and a mailbox reset is the way
back. Passkey sign-in never reads the password, so passkeys end here too, or an attacker's added
passkey would survive. A pending email change ends for the same reason: its link needs no session,
and it would hand the mailbox reset to whoever started it. TOTP survives, and the notice says so.

What the account planted that works without a session (share links, intake links, connection codes,
claim grants, invitations, report schedules, emergency access grants) ends in `after_secure`, one
family or one grant per transaction: those rows sit behind family locks, which come before the user
row lock this action holds. Left on purpose: a login that already joined a family through one of
the account's invitations (it may be a real relative's, so removing it is the owner's call and the
notice names where to look), unit connections and records already shared to another family (the
other side holds them, and ending them is the owner's call), emergency access another admin set up
and this account changed (ending it could cut access a family counts on, so the operator sees a list
and the family gets a notice to check it), device and app connections (they only
bring readings in), the email-in address (it only takes mail in), and a reissued recovery phrase.
`tests/test_secops_response.py` lists every such table with its reason.
"""

from __future__ import annotations

import asyncio
import logging
import os
from base64 import b64encode
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from http import HTTPStatus
from secrets import token_bytes
from typing import Any, Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import and_, delete, func, or_, select, true, union, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app import db
from app.audit.log import AuditDetails, record_audit
from app.models.api_key import PersonalAccessToken
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.claim_grant import ClaimGrant
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.connection_code import ConnectionCode
from app.models.document import DocumentShareLink
from app.models.family import FamilyMember, Invitation, InvitationStatus, Membership
from app.models.intake import IntakeLink
from app.models.passkey import WebauthnCredential
from app.models.report import ProfileShareLink, ReportSchedule
from app.models.schedule import Notification
from app.models.user import User
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services import auth_links, sessions
from app.services import email_verification as ev
from app.services.api_key import revoke_all_for_user, revoke_token
from app.services.breakglass import (
    clear_emergency_keys,
    is_sealed_grant,
    lock_grant,
    retire_grant_blobs,
    retire_grant_requests,
    revoke_grant_links,
)
from app.services.email import (
    EMAIL_WAIT_S,
    MailIntent,
    email_delivery_configured,
    send_email,
    spawn_email,
)
from app.services.erasure.guard import pending_login_erasure
from app.services.passkeys import revoke_all_passkeys
from app.services.recovery_hsm_client import get_recovery_hsm_client
from app.services.secops.actors import Actor
from app.services.secops.mutes import as_utc
from app.services.units import ACCESS_PAUSED_STATUS

logger = logging.getLogger(__name__)
NoticeOutcome = Literal["sent", "failed", "not_configured", "uncertain", "pending"]

SECURED_SUBJECT = "We secured your DossierMD account"
PLANTED_ENDED = (
    "We also ended any share links, intake links, connection codes, claim permissions, "
    "invitations and emergency access you set up or asked for, and paused your scheduled reports."
)
PLANTED_UNFINISHED = (
    "We also tried to end any share links, intake links, connection codes, claim permissions, "
    "invitations and emergency access you set up or asked for, and to pause your scheduled "
    "reports, but couldn't finish, so some of them may still work."
)
JOINED_CHECK = (
    "Check Users & access as well: anyone who accepted an invitation has their own sign-in, and "
    "securing your account does not remove them, so remove anyone you don't recognise."
)
_SECURED_TEMPLATE = (
    "We saw activity on your DossierMD account that may not be yours, so we stepped in.\n\n"
    "What ended: every signed-in device and app, your API tokens and your passkeys. "
    "Your password no longer works. {planted}\n\n"
    "What did not change: your health records and your two-factor setup.\n\n"
    'What to do: choose "Forgot password" on the sign-in page to set a new password. '
    "Entries saved on a phone but not yet sent may be lost. Then check Settings > Security "
    "for anything you don't recognise. Check your shared links, invitations, emergency access "
    "and scheduled reports too: remove anything you don't recognise, and resume or switch back "
    "on only what you set up yourself. If you changed emergency access that someone else set up, "
    "we left it as it was, so check that too. {joined}\n\n"
    "If you weren't expecting this, contact support."
)
SECURED_TEXT = _SECURED_TEMPLATE.format(planted=PLANTED_ENDED, joined=JOINED_CHECK)
SECURED_PARTIAL_TEXT = _SECURED_TEMPLATE.format(planted=PLANTED_UNFINISHED, joined=JOINED_CHECK)
TOKEN_REVOKED_SUBJECT = "An API token on your DossierMD account was revoked"  # noqa: S105 - copy
TOKEN_REVOKED_TEXT = (
    "We revoked an API token on your DossierMD account because it may have been misused. "  # noqa: S105 - copy
    "Apps using it will stop working. Your other tokens and your sign-in are unchanged.\n\n"
    "If you still need one, create a new token in Settings > Developer."
)
_NOTICES = {
    "secured": (SECURED_SUBJECT, SECURED_TEXT),
    "secured_partial": (SECURED_SUBJECT, SECURED_PARTIAL_TEXT),
    "token_revoked": (TOKEN_REVOKED_SUBJECT, TOKEN_REVOKED_TEXT),
}


@dataclass(frozen=True)
class SecuredAccount:
    user_id: UUID
    email: str = field(repr=False)
    link_epoch: str = field(repr=False)
    tokens_revoked: int
    passkeys_removed: int
    actor: Actor
    alert_id: UUID | None


@dataclass(frozen=True)
class EmergencyChange:
    """Emergency access another admin set up and the secured account changed. Ids only: an
    operator never learns whom it covers or on what terms."""

    family_id: UUID
    grant_id: UUID
    state: Literal["on", "off", "deleted"]
    changed_at: datetime


@dataclass(frozen=True)
class PlantedEnded:
    """What `after_secure` ended that works without a session. `failed` means a family's or a
    grant's step rolled back, or what to end could not be found; like a failed notice, the secure
    stands, and the patient notice must be `secured_partial`."""

    document_links: int = 0
    report_links: int = 0
    intake_links: int = 0
    connection_codes: int = 0
    claim_grants: int = 0
    invitations: int = 0
    schedules_paused: int = 0
    emergency_grants: int = 0
    emergency_requests: int = 0
    failed: bool = False
    # What stays as the account left it. None: it could not be read, and no family was told.
    emergency_changes: tuple[EmergencyChange, ...] | None = ()


# Ordinary audit actions a security response writes as it ends what an account set up. Only a
# response writes them with an operator or the CLI as the actor, so /admin/audit hides those rows
# from support the way it hides secops_* rows (review: they name the secured account and alert).
RESPONSE_SIDE_ACTIONS = frozenset(
    {
        AuditAction.share_link_revoke,
        AuditAction.report_link_revoke,
        AuditAction.intake_link_revoke,
        AuditAction.unit_update,
        AuditAction.claim_grant_revoke,
        AuditAction.invitation_cancel,
        AuditAction.report_schedule_update,
        AuditAction.break_glass_grant_revoke,
        AuditAction.break_glass_veto,
        AuditAction.api_token_revoke,
    }
)


@dataclass(frozen=True)
class _Planted:
    counted_as: str
    model: Any
    live: ColumnElement[bool]
    ended: dict[str, Any]
    action: AuditAction


def _planted(
    user_id: UUID,
    now: datetime,
    since: datetime | None = None,
    changed_schedules: tuple[UUID, ...] = (),
) -> tuple[_Planted, ...]:
    """Each capability the account made, in the form its owner's own revoke or pause leaves it.
    An expired row authenticates nothing, so it is neither ended nor counted. ``since`` (the
    account rescue) keeps only rows made at or after it, plus the
    ``changed_schedules`` this login edited since then, whoever made them."""
    kinds = _planted_all(user_id, now)
    if since is None:
        return kinds
    narrowed = tuple(
        _Planted(
            kind.counted_as,
            kind.model,
            and_(kind.live, kind.model.created_at >= since),
            kind.ended,
            kind.action,
        )
        for kind in kinds
    )
    if not changed_schedules:
        return narrowed
    return (
        *narrowed,
        _Planted(
            "schedules_paused",
            ReportSchedule,
            and_(ReportSchedule.id.in_(changed_schedules), ReportSchedule.active.is_(True)),
            _SCHEDULE_PAUSED,
            AuditAction.report_schedule_update,
        ),
    )


# A schedule paused by containment drops its password and device-sealed key, which the attacker
# may have set: resuming it needs a new password from the owner first.
_SCHEDULE_PAUSED: dict[str, Any] = {
    "active": False,
    "last_status": ACCESS_PAUSED_STATUS,
    "kdf_salt": None,
    "kdf_params": None,
    "auth_verifier": None,
    "wrapped_schedule_key": None,
}


async def _changed_since(
    session: AsyncSession, user_id: UUID, since: datetime
) -> tuple[tuple[UUID, ...], tuple[UUID, ...]]:
    """For the account rescue review: the schedules and live emergency grants this login edited
    since ``since``, found by its own audit rows. A schedule's row names the schedule; a grant's
    names the person it covers, so only a grant of that person changed since then matches."""
    mine = and_(AuditLog.actor_id == str(user_id), AuditLog.created_at >= since)
    schedules = tuple(
        UUID(resource)
        for resource in set(
            await session.scalars(
                select(AuditLog.resource).where(
                    mine, AuditLog.action == AuditAction.report_schedule_update
                )
            )
        )
        if resource
    )
    edited = {
        (family_id, resource)
        for family_id, resource in await session.execute(
            select(AuditLog.family_id, AuditLog.resource).where(
                mine, AuditLog.action == AuditAction.break_glass_grant
            )
        )
    }
    if not edited:
        return schedules, ()
    candidates = await session.execute(
        select(BreakGlassGrant.id, BreakGlassGrant.family_id, BreakGlassGrant.member_id).where(
            BreakGlassGrant.active.is_(True), BreakGlassGrant.updated_at >= since
        )
    )
    grants = tuple(
        grant_id
        for grant_id, family_id, member_id in candidates
        if (family_id, str(member_id)) in edited
    )
    return schedules, grants


def _planted_all(user_id: UUID, now: datetime) -> tuple[_Planted, ...]:
    revoked = {"revoked_at": now}
    return (
        _Planted(
            "document_links",
            DocumentShareLink,
            and_(
                DocumentShareLink.created_by_user_id == user_id,
                DocumentShareLink.revoked_at.is_(None),
                DocumentShareLink.expires_at > now,
            ),
            revoked,
            AuditAction.share_link_revoke,
        ),
        _Planted(
            "report_links",
            ProfileShareLink,
            and_(
                or_(
                    ProfileShareLink.created_by_user_id == user_id,
                    # An emergency link is minted in the granting family under its grant's
                    # creator, but handed to the admin who received it, and the person who asked
                    # may be someone else.
                    ProfileShareLink.id.in_(
                        select(BreakGlassRequest.released_link_id).where(
                            BreakGlassRequest.released_link_id.is_not(None),
                            or_(
                                BreakGlassRequest.requested_by_user_id == user_id,
                                BreakGlassRequest.received_by_user_id == user_id,
                            ),
                        )
                    ),
                ),
                ProfileShareLink.revoked_at.is_(None),
                ProfileShareLink.expires_at > now,
            ),
            revoked,
            AuditAction.report_link_revoke,
        ),
        _Planted(
            "intake_links",
            IntakeLink,
            and_(
                IntakeLink.created_by_user_id == user_id,
                IntakeLink.revoked_at.is_(None),
                IntakeLink.expires_at > now,
            ),
            revoked,
            AuditAction.intake_link_revoke,
        ),
        _Planted(
            "connection_codes",
            ConnectionCode,
            and_(
                ConnectionCode.created_by_user_id == user_id,
                ConnectionCode.revoked_at.is_(None),
                ConnectionCode.expires_at > now,
            ),
            revoked,
            AuditAction.unit_update,
        ),
        _Planted(
            "claim_grants",
            ClaimGrant,
            and_(
                ClaimGrant.issuer_user_id == user_id,
                ClaimGrant.consumed_at.is_(None),
                ClaimGrant.revoked_at.is_(None),
                ClaimGrant.expires_at > now,
            ),
            revoked,
            AuditAction.claim_grant_revoke,
        ),
        _Planted(
            "invitations",
            Invitation,
            and_(
                Invitation.invited_by_user_id == user_id,
                Invitation.status == InvitationStatus.pending,
                Invitation.expires_at > now,
            ),
            {"status": InvitationStatus.revoked},
            AuditAction.invitation_cancel,
        ),
        _Planted(
            "schedules_paused",
            ReportSchedule,
            and_(ReportSchedule.created_by_user_id == user_id, ReportSchedule.active.is_(True)),
            _SCHEDULE_PAUSED,
            AuditAction.report_schedule_update,
        ),
    )


def _b64_no_pad(value: bytes) -> str:
    return b64encode(value).decode().rstrip("=")


def unusable_password_hash() -> str:
    """A well-formed Argon2id string no password matches, so a refusal costs a full KDF like any
    wrong password. A sentinel would fail fast in `verify_password` and be a timing oracle."""
    return (
        "$argon2id$v=19$m=65536,t=3,p=4$"
        + _b64_no_pad(token_bytes(16))
        + "$"
        + _b64_no_pad(token_bytes(32))
    )


async def lock_user_for_response(session: AsyncSession, user_id: UUID) -> User:
    user = (
        await session.execute(
            select(User)
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(HTTPStatus.NOT_FOUND, "account_not_found")
    return user


def _principal(actor: Actor) -> Principal:
    return Principal(actor.actor_type, actor.actor_id)


async def secure_account_locked(
    session: AsyncSession, user: User, *, actor: Actor, alert_id: UUID | None, now: datetime
) -> SecuredAccount:
    """The caller holds `user` FOR UPDATE and commits. `alert_id` is evidence on the audit row."""
    if user.is_demo:
        raise HTTPException(HTTPStatus.CONFLICT, "demo_account")
    if await session.scalar(select(pending_login_erasure(user.id))):
        raise HTTPException(HTTPStatus.CONFLICT, "erasure_pending")

    link_epoch = auth_links.auth_credential_epoch(user)
    locked = await sessions.lock_user_session_state_locked(session, user=user)
    tokens_revoked = await revoke_all_for_user(
        session, user.id, principal=_principal(actor), reason="security response"
    )
    passkeys_removed = await session.scalar(
        select(func.count())
        .select_from(WebauthnCredential)
        .where(WebauthnCredential.user_id == user.id)
    )
    await revoke_all_passkeys(session, user.id)
    await ev.discard_user_challenges(session, user.id)
    user.password_hash = unusable_password_hash()
    if user.opaque_record is not None:
        user.opaque_cred_version = (user.opaque_cred_version or 1) + 1
        user.opaque_record = os.urandom(158)
    await sessions.revoke_user_sessions_locked(
        session, user=user, now=now, reason="security_response", locked=locked
    )
    await record_audit(
        session,
        actor_type=actor.actor_type,
        actor_id=actor.actor_id,
        action=AuditAction.secops_account_secured,
        resource=str(user.id),
        reason=actor.via,
        details=AuditDetails(related_ids=(alert_id,)) if alert_id else None,
    )
    return SecuredAccount(
        user.id, user.email, link_epoch, tokens_revoked, passkeys_removed or 0, actor, alert_id
    )


async def after_secure(redis: Any, secured: SecuredAccount) -> PlantedEnded:
    """Runs after the commit. The epoch comparison stays authoritative if the store is down."""
    await auth_links.invalidate_auth_links(
        redis, email=secured.email, credential_epoch=secured.link_epoch
    )
    ended = await end_planted(
        secured.user_id, actor=secured.actor, alert_id=secured.alert_id, now=datetime.now(UTC)
    )
    # Last: `end_planted` has waited for the locks of the account's families, so a change that was
    # under way has landed, and a later one is refused with the ended session.
    return replace(ended, emergency_changes=await _report_emergency_changes(secured.user_id))


async def _report_emergency_changes(user_id: UUID) -> tuple[EmergencyChange, ...] | None:
    """The emergency access other admins set up and this login changed, as far back as the
    activity log goes, with a notice to each family. Never raises, like `end_planted`."""
    try:
        async with db.SessionLocal() as session:
            touched: dict[UUID, tuple[UUID, datetime]] = {}
            changes: dict[UUID, EmergencyChange] = {}
            for row in await session.scalars(
                select(AuditLog)
                .where(
                    AuditLog.actor_id == str(user_id),
                    AuditLog.action.in_(
                        (AuditAction.break_glass_grant, AuditAction.break_glass_grant_revoke)
                    ),
                )
                .order_by(AuditLog.created_at)
            ):
                # A deletion has evidence only when someone else had set the access up.
                if not row.evidence_ids or row.family_id is None or row.resource is None:
                    continue
                at = as_utc(row.created_at)
                if row.action == AuditAction.break_glass_grant:
                    touched[UUID(row.evidence_ids[0])] = (row.family_id, at)
                else:
                    grant_id = UUID(row.resource)
                    changes[grant_id] = EmergencyChange(row.family_id, grant_id, "deleted", at)
            # A connection that has ended switched its access off for both families already.
            for grant in await session.scalars(
                select(BreakGlassGrant)
                .join(UnitConnection, UnitConnection.id == BreakGlassGrant.connection_id)
                .where(
                    BreakGlassGrant.id.in_(touched),
                    BreakGlassGrant.created_by_user_id.is_distinct_from(user_id),
                    UnitConnection.status == ConnectionStatus.accepted,
                )
            ):
                family_id, at = touched[grant.id]
                state: Literal["on", "off"] = "on" if grant.active else "off"
                changes[grant.id] = EmergencyChange(family_id, grant.id, state, at)
            if changes:
                await _notify_families(session, {change.family_id for change in changes.values()})
                await session.commit()
            return tuple(sorted(changes.values(), key=lambda c: c.changed_at, reverse=True))
    except Exception as exc:  # noqa: BLE001 - reported like a failed notice
        logger.warning("Secure account: listing emergency changes failed: %s", type(exc).__name__)
        return None


async def _notify_families(session: AsyncSession, families: set[UUID]) -> None:
    """One unread notice for the whole family. It says nothing of the secured account."""
    for family_id in families:
        told = await session.scalar(
            select(Notification.id)
            .where(
                Notification.family_id == family_id,
                Notification.kind == "emergency_changed",
                Notification.read_at.is_(None),
            )
            .limit(1)
        )
        member_id = await session.scalar(
            select(FamilyMember.id)
            .where(FamilyMember.family_id == family_id)
            .order_by(FamilyMember.is_self.desc(), FamilyMember.id)
            .limit(1)
        )
        if told is None and member_id is not None:
            session.add(
                Notification(
                    family_id=family_id,
                    member_id=member_id,
                    kind="emergency_changed",
                    due_on=datetime.now(UTC).date(),
                )
            )


async def end_planted(
    user_id: UUID,
    *,
    actor: Actor,
    alert_id: UUID | None,
    now: datetime,
    since: datetime | None = None,
) -> PlantedEnded:
    """Never raises: the secure has committed, and the operator still needs the notice outcome.

    It looks twice. A write that passed its session check before the secure committed holds the
    lock of a family the account is in until its row lands, and the first look waits for every
    one of those locks. So the second look sees all such rows, also those in a family the account
    is not in, such as an emergency link; a later write is refused with the ended session."""
    ended: Counter[str] = Counter()
    failed = False
    for look in range(2):
        try:
            async with db.SessionLocal() as session:
                changed_schedules: tuple[UUID, ...] = ()
                changed_grants: tuple[UUID, ...] = ()
                if since is not None:
                    changed_schedules, changed_grants = await _changed_since(
                        session, user_id, since
                    )
                kinds = _planted(user_id, now, since, changed_schedules)
                grants = list(
                    await session.scalars(
                        select(BreakGlassGrant.id).where(
                            BreakGlassGrant.created_by_user_id == user_id,
                            BreakGlassGrant.active.is_(True),
                            BreakGlassGrant.created_at >= since if since is not None else true(),
                        )
                    )
                )
                grants += [grant_id for grant_id in changed_grants if grant_id not in grants]
                asked = list(
                    await session.scalars(
                        select(BreakGlassRequest.grant_id).where(_asked(user_id, since))
                    )
                )
        except Exception as exc:  # noqa: BLE001 - reported like a failed notice
            logger.warning("Secure account: finding planted access failed: %s", type(exc).__name__)
            failed = True
            break
        # Grants and requests first, so no emergency link is released after the families' links
        # have ended.
        for grant_id in grants:
            try:
                async with db.SessionLocal() as session:
                    switched_off = await _end_grant(
                        session,
                        grant_id,
                        user_id,
                        actor,
                        alert_id,
                        edited=grant_id in changed_grants,
                    )
                    await session.commit()
            except Exception as exc:  # noqa: BLE001 - one grant's failure leaves the rest ended
                logger.warning(
                    "Secure account: ending emergency access failed: %s", type(exc).__name__
                )
                failed = True
                continue
            ended["emergency_grants"] += switched_off
        for grant_id in asked:
            try:
                ended["emergency_requests"] += await _cancel_request(
                    grant_id, user_id, actor, alert_id, since
                )
            except Exception as exc:  # noqa: BLE001 - one request's failure leaves the rest ended
                logger.warning(
                    "Secure account: cancelling an emergency request failed: %s",
                    type(exc).__name__,
                )
                failed = True
        try:
            async with db.SessionLocal() as session:
                member_of = select(Membership.family_id).where(Membership.user_id == user_id)
                families = await _families_with_live_rows(
                    session, kinds, *([member_of] if look == 0 else [])
                )
        except Exception as exc:  # noqa: BLE001 - reported like a failed notice
            logger.warning("Secure account: finding planted access failed: %s", type(exc).__name__)
            failed = True
            break
        for family_id in families:
            try:
                async with db.SessionLocal() as session:
                    await acquire_family_crypto_lock(session, family_id, blocking=True)
                    counts = await _end_in_family(session, kinds, family_id, actor, alert_id)
                    await session.commit()
            except Exception as exc:  # noqa: BLE001 - one family's failure leaves the others ended
                logger.warning(
                    "Secure account: ending planted access failed: %s", type(exc).__name__
                )
                failed = True
                continue
            ended.update(counts)
    return PlantedEnded(**ended, failed=failed, emergency_changes=())


def _asked(user_id: UUID, since: datetime | None) -> ColumnElement[bool]:
    """The emergency requests this login made that wait for a release. Another admin's poll could
    still release one."""
    return and_(
        BreakGlassRequest.requested_by_user_id == user_id,
        BreakGlassRequest.status == "pending",
        BreakGlassRequest.created_at >= since if since is not None else true(),
    )


async def _cancel_request(
    grant_id: UUID, user_id: UUID, actor: Actor, alert_id: UUID | None, since: datetime | None
) -> int:
    async with db.SessionLocal() as session:
        # Only this row, not the family freeze: that is refused while any connected family changes
        # its keys, and the request would outlive the secure. A release holds this row too.
        grant = await session.scalar(
            select(BreakGlassGrant).where(BreakGlassGrant.id == grant_id).with_for_update()
        )
        connection = await session.get(UnitConnection, grant.connection_id) if grant else None
        if grant is None or connection is None:
            return 0
        request_id = await session.scalar(
            update(BreakGlassRequest)
            .where(BreakGlassRequest.grant_id == grant_id, _asked(user_id, since))
            .values(status="cancelled")
            .returning(BreakGlassRequest.id)
            .execution_options(synchronize_session=False)
        )
        if request_id is None:
            return 0
        if is_sealed_grant(grant):
            # The recovery service never times these keys again after the veto below, so the grant
            # asks its creator's device for new ones.
            grant.epoch_released = True
        await session.execute(
            delete(Notification).where(
                Notification.kind == "break_glass", Notification.source_record_id == request_id
            )
        )
        await record_audit(
            session,
            actor_type=actor.actor_type,
            actor_id=actor.actor_id,
            # The rescue acts as the login itself, which belongs to the asking family.
            actor_family_id=connection.other_family(grant.family_id)
            if actor.actor_type == ActorType.user
            else None,
            action=AuditAction.break_glass_veto,
            family_id=grant.family_id,
            resource=str(request_id),
            details=AuditDetails(related_ids=(alert_id,)) if alert_id else None,
        )
        # Under the grant's lock: the service stops whatever timer the grant has, so a later call
        # could stop a newer request's.
        try:
            await get_recovery_hsm_client().veto_breakglass_hold(request_id=request_id)
        except Exception as exc:  # noqa: BLE001 - a timer alone releases nothing
            logger.warning(
                "Secure account: stopping a release timer failed: %s", type(exc).__name__
            )
        await session.commit()
    return 1


async def _families_with_live_rows(
    session: AsyncSession, kinds: tuple[_Planted, ...], *also: Any
) -> list[UUID]:
    found = await session.scalars(
        union(*also, *(select(kind.model.family_id).where(kind.live) for kind in kinds))
    )
    return sorted(set(found), key=str)


async def _end_in_family(
    session: AsyncSession,
    kinds: tuple[_Planted, ...],
    family_id: UUID,
    actor: Actor,
    alert_id: UUID | None,
) -> Counter[str]:
    counts: Counter[str] = Counter()
    details = AuditDetails(related_ids=(alert_id,)) if alert_id else None
    for kind in kinds:
        ids = list(
            await session.scalars(
                update(kind.model)
                .where(kind.model.family_id == family_id, kind.live)
                .values(**kind.ended)
                .returning(kind.model.id)
                .execution_options(synchronize_session=False)
            )
        )
        for row_id in ids:
            if kind.model is ReportSchedule:
                # Its unsent prepared run was sealed under the key that just went.
                from app.services.outward import retire_schedule_runs

                schedule = await session.get(ReportSchedule, row_id, populate_existing=True)
                if schedule is not None:
                    await retire_schedule_runs(session, schedule, reason="schedule paused")
            await record_audit(
                session,
                actor_type=actor.actor_type,
                actor_id=actor.actor_id,
                actor_family_id=await _asking_family(session, row_id, family_id, actor)
                if kind.model is ProfileShareLink and actor.actor_type == ActorType.user
                else None,
                action=kind.action,
                family_id=family_id,
                resource=str(row_id),
                details=details,
            )
        if ids:
            counts[kind.counted_as] += len(ids)
    return counts


async def _asking_family(
    session: AsyncSession, link_id: UUID, family_id: UUID, actor: Actor
) -> UUID | None:
    """The rescue acts as the login itself. For an emergency link it asked for or received, that
    login belongs to the connected family, and the owner family's log says so."""
    connection = await session.scalar(
        select(UnitConnection)
        .join(BreakGlassGrant, BreakGlassGrant.connection_id == UnitConnection.id)
        .join(BreakGlassRequest, BreakGlassRequest.grant_id == BreakGlassGrant.id)
        .join(ProfileShareLink, ProfileShareLink.id == BreakGlassRequest.released_link_id)
        .where(
            ProfileShareLink.id == link_id,
            ProfileShareLink.created_by_user_id.is_distinct_from(UUID(actor.actor_id)),
        )
    )
    return connection.other_family(family_id) if connection is not None else None


async def _end_grant(
    session: AsyncSession,
    grant_id: UUID,
    user_id: UUID,
    actor: Actor,
    alert_id: UUID | None,
    *,
    edited: bool = False,
) -> int:
    """The owner's own switch-off, in its lock order: the full family freeze, then the grant.
    ``edited``: this login changed the grant since the alert, so it ends whoever made it."""
    grant, _ = await lock_grant(session, grant_id)
    if grant is None or not grant.active or (grant.created_by_user_id != user_id and not edited):
        return 0
    grant.active = False
    # As the owner's own switch-off: every key goes, and every sealed copy with it.
    clear_emergency_keys(grant)
    await revoke_grant_links(session, grant.id)
    await retire_grant_blobs(session, grant, reason="emergency access ended by account secure")
    await retire_grant_requests(session, grant.id)
    await record_audit(
        session,
        actor_type=actor.actor_type,
        actor_id=actor.actor_id,
        action=AuditAction.break_glass_grant_revoke,
        family_id=grant.family_id,
        resource=str(grant.id),
        details=AuditDetails(related_ids=(alert_id,)) if alert_id else None,
    )
    return 1


async def revoke_token_locked(
    session: AsyncSession,
    token_id: UUID,
    *,
    actor: Actor,
    now: datetime,
    alert_id: UUID | None = None,
) -> PersonalAccessToken:
    """`alert_id` is evidence on the audit row. An expired token authenticates nothing, so revoking
    it would change nothing and the notice would tell its owner a false story."""
    row = await session.scalar(
        select(PersonalAccessToken)
        .where(PersonalAccessToken.id == token_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(HTTPStatus.NOT_FOUND, "token_not_found")
    if row.revoked_at is not None:
        raise HTTPException(HTTPStatus.CONFLICT, "token_already_revoked")
    if row.expires_at is not None and as_utc(row.expires_at) <= now:
        raise HTTPException(HTTPStatus.CONFLICT, "token_expired")
    await revoke_token(
        session,
        row,
        principal=_principal(actor),
        details=AuditDetails(related_ids=(alert_id,)) if alert_id else None,
    )
    row.revoked_at = now
    return row


async def send_notice(
    template: Literal["secured", "secured_partial", "token_revoked"],
    to: str,
    *,
    user_id: UUID,
    dedupe_id: str,
) -> NoticeOutcome:
    """Call after the commit: a notice can fail, and that never undoes the action. A stalled relay
    answers `pending` and the send carries on, so the operator's request is not held by it."""
    if not email_delivery_configured():
        return "not_configured"
    subject, text = _NOTICES[template]
    outcomes: list[str] = []

    async def deliver() -> None:
        intent = MailIntent(purpose="secops", to=to, dedupe_id=dedupe_id, user_id=user_id)
        outcomes.append(await send_email(intent, subject, text))

    task = spawn_email(deliver())
    await asyncio.wait({task}, timeout=EMAIL_WAIT_S)
    if not task.done():
        return "pending"
    outcome = outcomes[0] if outcomes else "failed"
    if outcome == "sent":
        return "sent"
    return "uncertain" if outcome == "uncertain" else "failed"
