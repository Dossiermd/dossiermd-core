"""An operator makes an existing member the owner of a family that has no owner.

Erasing an owner's account, or replaying erasures after a restore, can leave a family whose
remaining logins can't manage it. This is the ONLY operator path to family ownership, and it
is deliberately narrow: it never creates a membership, never reads or writes a record or a
key, and refuses while the family has any owner, a deactivated one included (reactivate that
login instead, so that deactivating an owner is never a way to replace them).

In a zero-standing-key family the member must already hold a working copy of the family's keys:
ownership alone must never become a way to open records the member could not open before.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Collection, Coroutine
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.audit.log import record_audit
from app.models.audit import ActorType, AuditAction
from app.models.family import Family, Membership, Role
from app.models.family_key import FamilyKey, FamilyMemberKey
from app.models.user import User
from app.security.boundary import CUSTODY_TNO_V3
from app.security.locks import acquire_family_crypto_lock
from app.services.email import MailIntent, MailResult, email_delivery_configured, send_email
from app.services.email_verification import trusted_email
from app.services.erasure.guard import pending_login_erasure
from app.services.password_reset_hold import wrap_is_usable

MemberBlocker = Literal[
    "member_inactive",
    "member_erasure_pending",
    "member_demo",
    "member_email_unverified",
    "member_has_no_key",
]

REFUSALS = {
    "membership_not_found": "That login is not a member of this family.",
    "family_not_found": "There is no family with that id.",
    "family_being_erased": "This family is being erased.",
    "family_has_owner": "This family already has an owner. If their login is deactivated, "
    "reactivate it instead.",
    "member_inactive": "This login is deactivated.",
    "member_erasure_pending": "This login is being erased.",
    "member_demo": "A demo login can't own a family.",
    "member_email_unverified": "This member has to verify their email address first.",
    "member_has_no_key": "This member can't open the family's records yet, so they can't be "
    "its owner. An owner or admin of the family can share its keys with them. If there is none, "
    "the archive command with the family's recovery phrase saves the records.",
}


class OwnerRefused(Exception):
    """Nothing changed. ``code`` is a key of :data:`REFUSALS`; the message is fixed text."""

    def __init__(self, code: str) -> None:
        super().__init__(REFUSALS[code])
        self.code = code


@dataclass(frozen=True)
class RosterEntry:
    membership: Membership
    user: User
    erasure_pending: bool
    blocker: MemberBlocker | None

    @property
    def owns(self) -> bool:
        return self.membership.role == Role.owner and not self.erasure_pending


@dataclass(frozen=True)
class Assignment:
    family_id: uuid.UUID
    user_id: uuid.UUID
    # Every login of the family to tell, captured before the commit expires the rows.
    recipients: tuple[tuple[uuid.UUID, str], ...]


def _blocker(
    user: User, pending: bool, custody_mode: str | None, wrap: FamilyMemberKey | None
) -> MemberBlocker | None:
    if pending:
        return "member_erasure_pending"
    if not user.is_active:
        return "member_inactive"
    if user.is_demo:
        return "member_demo"
    if trusted_email(user) is None:
        return "member_email_unverified"
    if custody_mode == CUSTODY_TNO_V3 and (wrap is None or not wrap_is_usable(user, wrap)):
        return "member_has_no_key"
    return None


async def rosters(
    session: AsyncSession, family_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, list[RosterEntry]]:
    """Each family's logins, with what stops each one from becoming its owner."""
    rows = await session.execute(
        select(
            Membership,
            User,
            pending_login_erasure(User.id),
            FamilyKey.custody_mode,
            FamilyMemberKey,
        )
        .join(User, User.id == Membership.user_id)
        .outerjoin(FamilyKey, FamilyKey.family_id == Membership.family_id)
        .outerjoin(
            FamilyMemberKey,
            and_(
                FamilyMemberKey.family_id == Membership.family_id,
                FamilyMemberKey.user_id == Membership.user_id,
                FamilyMemberKey.key_epoch == FamilyKey.key_epoch,
            ),
        )
        .where(Membership.family_id.in_(family_ids))
        .order_by(Membership.family_id, Membership.created_at, Membership.id)
        .execution_options(populate_existing=True)
    )
    out: dict[uuid.UUID, list[RosterEntry]] = {}
    for membership, user, pending, custody_mode, wrap in rows:
        out.setdefault(membership.family_id, []).append(
            RosterEntry(membership, user, pending, _blocker(user, pending, custody_mode, wrap))
        )
    return out


async def ownerless_family_ids(
    session: AsyncSession, *, limit: int, offset: int
) -> list[uuid.UUID]:
    """Families that have logins but no owner, oldest first. One with no login at all is a
    restored family: ``claim-link`` is its way back in."""
    owner = aliased(Membership)
    return list(
        await session.scalars(
            select(Family.id)
            .where(
                Family.erasure_requested_at.is_(None),
                select(Membership.id).where(Membership.family_id == Family.id).exists(),
                ~select(owner.id)
                .where(
                    owner.family_id == Family.id,
                    owner.role == Role.owner,
                    ~pending_login_erasure(owner.user_id),
                )
                .exists(),
            )
            .order_by(Family.created_at, Family.id)
            .limit(limit)
            .offset(offset)
        )
    )


async def assign_owner(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    membership_id: uuid.UUID,
    actor_id: str,
    authorize: Callable[[], Awaitable[None]] | None = None,
) -> Assignment:
    """Make this member the owner, or raise :class:`OwnerRefused` with nothing written.

    ``authorize`` runs last, under every lock and after every refusal, so a refused request
    never spends the operator's confirmation. The caller commits, then sends the notices.
    """
    # The same order as every other ownership change: family crypto lock, roster, login.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    memberships = list(
        await session.scalars(
            select(Membership)
            .where(Membership.family_id == family_id)
            .order_by(Membership.family_id, Membership.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    target = next((m for m in memberships if m.id == membership_id), None)
    if target is not None:
        await session.execute(select(User.id).where(User.id == target.user_id).with_for_update())
    family = await session.scalar(
        select(Family).where(Family.id == family_id).execution_options(populate_existing=True)
    )
    if family is None:
        raise OwnerRefused("family_not_found")
    if family.erasure_requested_at is not None:
        raise OwnerRefused("family_being_erased")
    roster = (await rosters(session, [family_id])).get(family_id, [])
    if any(e.owns for e in roster):
        raise OwnerRefused("family_has_owner")
    chosen = next((e for e in roster if e.membership.id == membership_id), None)
    if chosen is None:
        raise OwnerRefused("membership_not_found")
    if chosen.blocker is not None:
        raise OwnerRefused(chosen.blocker)
    if authorize is not None:
        await authorize()

    chosen.membership.role = Role.owner
    # Their sessions were issued to someone who was not an owner: sign in again. A phone treats
    # this like any revocation and drops entries it has not sent, so both surfaces warn first.
    chosen.user.token_version += 1
    await record_audit(
        session,
        actor_type=ActorType.admin,
        actor_id=actor_id,
        action=AuditAction.membership_role_change,
        family_id=family_id,
        resource=str(chosen.user.id),
        reason="owner assigned by operator",
    )
    return Assignment(
        family_id=family_id,
        user_id=chosen.user.id,
        recipients=tuple(
            (e.user.id, e.user.email)
            for e in roster
            if e.user.is_active and not e.user.is_demo and not e.erasure_pending
        ),
    )


def owner_notices(assignment: Assignment) -> list[Coroutine[Any, Any, MailResult]]:
    """One fixed-text security mail per login of the family; none without configured mail.
    Call only after the commit."""
    if not email_delivery_configured():
        return []
    return [
        send_email(
            MailIntent("security", email, str(uuid.uuid4()), user_id, None),
            subject="Your DossierMD family has a new owner",
            text=(
                "A family you belong to on DossierMD had no owner, so nobody could manage it. "
                "The operator of the server has made one of its members the owner. The operator "
                "did not get access to your family's records.\n\n"
                "Sign in to DossierMD to see who the owner is now. If you did not expect this, "
                "contact the person who runs the server."
            ),
        )
        for user_id, email in assignment.recipients
    ]
