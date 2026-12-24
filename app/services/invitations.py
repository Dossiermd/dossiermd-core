"""Shared invitation-acceptance logic.

Two endpoints accept an invite: an *existing* logged-in user
(``POST /invitations/accept``) and a *brand-new* user creating their account from
an emailed link (``POST /auth/opaque/invitations/finish``). Both run the same join:
add the membership, claim the managed person record (if the invite named one), and
mark the invitation accepted. Kept here so the two paths can never diverge.
"""

from __future__ import annotations

import datetime
import logging
import uuid

from fastapi import HTTPException, status
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import db as appdb
from app.models.family import (
    Family,
    FamilyMember,
    Invitation,
    InvitationStatus,
    Membership,
    Role,
)
from app.models.user import User
from app.security.principal import Principal
from app.services.account_acceptance import UNDERAGE_CLAIM_MESSAGE, require_adult_account
from app.services.erasure.guard import pending_login_erasure
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.journal import claim_journal_for
from app.services.profile_sync import backfill_user_measurements
from app.services.quota import ensure_user_seat, quota_refusal

logger = logging.getLogger("dossiermd.invitations")


def can_manage_invitation(actor_role: Role | None, invitation_role: Role) -> bool:
    """Owner offers require ownership; every other offer requires owner/admin."""
    return actor_role == Role.owner or (actor_role == Role.admin and invitation_role != Role.owner)


async def require_inviter_access(
    session: AsyncSession, invitation: Invitation, *, lock: bool = True
) -> None:
    query = (
        select(Membership.role)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.family_id == invitation.family_id,
            Membership.user_id == invitation.invited_by_user_id,
            User.is_active.is_(True),
            ~pending_login_erasure(User.id),
        )
    )
    if lock:
        query = query.with_for_update(of=User)
    role = await session.scalar(query) if invitation.invited_by_user_id is not None else None
    if not can_manage_invitation(role, invitation.role):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "invitation not found or already used")


def live_previous_token(invitation: Invitation) -> str | None:
    """The hash of the link a resend replaced, while that link still stands."""
    expires_at = invitation.previous_expires_at
    if expires_at is None:
        return None
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=datetime.UTC)
    return invitation.previous_token if expires_at > datetime.datetime.now(datetime.UTC) else None


async def retire_previous_link(invitation_id: uuid.UUID, token_hash: str) -> None:
    """The relay accepted the mail carrying ``token_hash``, so the link it replaced stops
    working. A no-op when a later resend has already moved on. Its own short transaction: the
    send outlives the request that started it."""
    async with appdb.SessionLocal() as session:
        await session.execute(
            update(Invitation)
            .where(Invitation.id == invitation_id, Invitation.token == token_hash)
            .values(previous_token=None, previous_expires_at=None)
        )
        await session.commit()


async def _validate_invitation(
    session: AsyncSession, inv: Invitation | None, *, lock: bool = True
) -> Invitation:
    if inv is None or inv.status != InvitationStatus.pending:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "invitation not found or already used")
    expires_at = inv.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=datetime.UTC)
    if expires_at < datetime.datetime.now(tz=datetime.UTC):
        raise HTTPException(status.HTTP_410_GONE, "invitation expired")
    await require_inviter_access(session, inv, lock=lock)
    return inv


async def get_valid_invitation_by_hash(
    session: AsyncSession,
    digest: str,
    *,
    user_id: uuid.UUID | None = None,
    lock: bool = True,
    invitation_id: uuid.UUID | None = None,
) -> Invitation:
    """The token resolver's twin for a capability handle, which holds only the stored
    offer hash (and the row id it opened). Identical live-policy checks on every use."""
    pinned = (Invitation.id == invitation_id,) if invitation_id is not None else ()
    # The current link, or the one a resend replaced until the new mail is accepted.
    offered = or_(
        Invitation.token == digest,
        and_(
            Invitation.previous_token == digest,
            Invitation.previous_expires_at > datetime.datetime.now(datetime.UTC),
        ),
    )
    with session.no_autoflush:
        family_id = await session.scalar(select(Invitation.family_id).where(offered, *pinned))
    if family_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "invitation not found or already used")
    if not lock:
        # Departure staging is read-only; acceptance validates again after staging.
        pass
    elif user_id is None:
        await lock_user_inbound_families(session, None, additional_family_ids=(family_id,))
    else:
        # Closure includes retained inbound families; use exactly the same sorted lock set.
        try:
            await lock_user_inbound_families(session, user_id, additional_family_ids=(family_id,))
        except LookupError:
            raise HTTPException(404, "invitation not found or already used") from None
    inv = await session.scalar(
        select(Invitation)
        .where(offered, Invitation.family_id == family_id, *pinned)
        .execution_options(populate_existing=True)
    )
    return await _validate_invitation(session, inv, lock=lock)


async def apply_acceptance(
    session: AsyncSession,
    invitation: Invitation,
    user: User,
    *,
    tz: str | None,
    underage_message: str = UNDERAGE_CLAIM_MESSAGE,
) -> Family:
    """Join `user` to the invited family + claim the named person; idempotent on
    the membership. The caller must have verified the invite is valid and that it
    is for this user. ``tz`` is the accepting person's IANA zone, for the age rule;
    ``underage_message`` says what was refused (an existing login vs a new account)."""
    user_id, invitation_id, family_id = user.id, invitation.id, invitation.family_id
    try:
        await lock_user_inbound_families(session, user_id, additional_family_ids=(family_id,))
    except LookupError:
        raise HTTPException(404, "invitation not found or already used") from None
    invitation = await _validate_invitation(
        session, await session.get(Invitation, invitation_id, populate_existing=True)
    )
    # A graduation invite is the OPPOSITE offer — set up your own account and leave with
    # your record — so it must never be redeemed as a join. Guarded here rather than in the
    # two endpoints because this is the one choke point both join-accept paths
    # (``/invitations/accept`` and ``/auth/opaque/invitations/finish``) funnel through. Without it
    # the person would be joined to the inviting family as a co-member: the invite's
    # ``moveout_retention``/``moveout_connect`` silently dropped, no move-out run, and that
    # family handed an unintended login. Mirrors ``/auth/opaque/invitations/finish``'s refusal of
    # a join token. (The invitation preview, ``/capabilities/invite/preview``, deliberately
    # stays readable for BOTH kinds — the accept page branches on it to offer the right flow.)
    if invitation.kind == "graduation":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "this invitation sets up their own account — use the graduation link flow",
        )
    # The accepting login was serialized when its complete family lock set was
    # established, before the inviter row. Refresh again for direct service callers.
    user = await session.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        user is None
        or not user.is_active
        or await session.scalar(select(pending_login_erasure(user.id)))
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "invitation not found or already used")
    # One account = one family (a hard product rule). A brand-new account joining via
    # a new login has no family yet (allowed); a re-accept into the same family
    # is idempotent (allowed). An *existing* account that already belongs to a different
    # family cannot join a second — to co-manage a separate household, use a separate
    # login.
    other_family = (
        await session.execute(
            select(Membership.family_id)
            .where(
                Membership.user_id == user.id,
                Membership.family_id != invitation.family_id,
            )
            .limit(1)
        )
    ).first()
    if other_family is not None:
        raise quota_refusal("family_already_exists")
    existing = (
        await session.execute(
            select(Membership).where(
                Membership.user_id == user.id,
                Membership.family_id == invitation.family_id,
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        family = await session.get(Family, invitation.family_id)
        if family is not None:
            await ensure_user_seat(session, family)  # 409 user_limit_reached when full
        privileged = invitation.role in (Role.owner, Role.admin)
        session.add(
            Membership(
                user_id=user.id,
                family_id=invitation.family_id,
                role=Role.viewer if privileged else invitation.role,
                pending_role=invitation.role if privileged else None,
            )
        )

    # Claim the managed person record, if this invite was for one. Their existing
    # history stays put — it's attached to the person, not to whoever added it.
    # LOCKED: the claim is a read-then-write on user_id, and the graduation accept path
    # (``/auth/opaque/invitations/finish``) takes the same lock before ITS "still managed"
    # check. Unlocked, the two racing would leave the person claimed here AND graduated
    # into a new family.
    if invitation.member_id is not None:
        member = (
            await session.execute(
                select(FamilyMember)
                .where(FamilyMember.id == invitation.member_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if (
            member is None
            or member.family_id != invitation.family_id
            or member.erasure_requested_at is not None
        ):
            raise HTTPException(
                400,
                {
                    "code": "invitation_unavailable",
                    "message": (
                        "This invitation is no longer available. "
                        "Ask the person who invited you for a new link."
                    ),
                },
            )
        if member is not None:
            if member.user_id is None:
                # A login becomes this person here, so the account age rule applies to
                # them — whatever the invitee attested at signup, or an existing account.
                require_adult_account(member, tz=tz, message=underage_message)
                # Claiming moves journal access from "the caregiver keeping this record"
                # to "this person": the helper forces it back to
                # private so the new author starts closed even if the caregiver had opened
                # it to the family — sharing your own diary must be YOUR decision, not
                # inherited. It also refuses (409) a person whose journal a DIFFERENT
                # login wrote, so a stale invite can't deliver a departed author's diary.
                await claim_journal_for(session, member, user.id)
                member.user_id = user.id
                from app.services.claim_grants import revoke_person_claim_grants

                await revoke_person_claim_grants(
                    session, family_id=invitation.family_id, member_id=member.id
                )
            elif member.user_id != user.id:
                raise HTTPException(
                    status.HTTP_409_CONFLICT, "this person was already claimed by someone else"
                )

    invitation.status = InvitationStatus.accepted
    family = await session.get(Family, invitation.family_id)
    if family is None:  # FK guarantees this; keep the type-checker happy
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unit no longer exists")

    # Unify this user's history across the units they now co-own — automatically, so
    # readings recorded before the link appear everywhere with no manual "sync" step.
    # Idempotent + best-effort: a hiccup here must never block joining the family.
    await session.flush()
    try:
        await backfill_user_measurements(session, user.id, Principal.user(str(user.id)))
    except Exception:  # noqa: BLE001 — backfill is best-effort
        logger.warning("profile backfill after join failed for user %s", user.id, exc_info=True)

    return family
