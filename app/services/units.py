"""Family-unit lifecycle shared by registration and unit-creation endpoints.

Keeping this in one place enforces the invariant that *every* unit — personal or
multi-person — is created identically: a Family, an owner Membership, an optional
"self" person for the creator, and a provisioned encryption key with a one-time
recovery code. (Single user == family unit of one.)

:func:`claim_self_member` is the other end of that: pointing an existing login at a person
who is already in the unit (the "that imported person is me" step after seeding a unit from
an archive), retiring the empty placeholder the account was created with.
"""

from __future__ import annotations

import enum
import uuid
from collections.abc import Awaitable, Callable, Collection
from typing import cast
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import Table, delete, event, func, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.audit.log import AuditDetails, record_audit
from app.config import get_settings
from app.models.api_key import PersonalAccessToken
from app.models.audit import ActorType, AuditAction
from app.models.base import Base
from app.models.claim_grant import ClaimGrant
from app.models.family import Family, FamilyMember, Invitation, InvitationStatus, Membership, Role
from app.models.family_key import FamilyKey, FamilyMemberKey
from app.models.integration import ConnectorDeletion, Integration
from app.models.mcp_connector import McpGrant, McpToken
from app.models.member_link import LinkStatus, MemberLink
from app.models.policy import SharingPolicy
from app.models.relationship import MemberRelationship
from app.models.report import ReportSchedule
from app.models.user import User
from app.security import recovery
from app.security.boundary import (
    CUSTODY_TNO_V3,
    open_public_family_cipher,
    prepared_recovery_wrap,
    provision_family_key,
)
from app.security.locks import acquire_family_crypto_lock
from app.services import claim_grants
from app.services.email import MailIntent, email_delivery_configured, send_email, spawn_email
from app.services.erasure.guard import pending_login_erasure
from app.services.journal import claim_journal_for, release_unused_journal
from app.services.measurement import mark_rollups_current
from app.services.members import get_member

ACCESS_PAUSED_STATUS = "Paused: the person who set this up no longer has access."
ACCESS_RANK_DENIED = "Only an owner can change another owner's or admin's access."


def can_manage_membership(actor_role: Role | None, target_role: Role) -> bool:
    return actor_role == Role.owner or (
        actor_role == Role.admin and target_role not in (Role.owner, Role.admin)
    )


async def has_surviving_owner(
    session: AsyncSession, family_id: uuid.UUID, departing_user_id: uuid.UUID
) -> bool:
    return bool(
        await session.scalar(
            select(Membership.id)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.family_id == family_id,
                Membership.user_id != departing_user_id,
                Membership.role == Role.owner,
                User.is_active.is_(True),
                ~pending_login_erasure(User.id),
            )
            .limit(1)
            .with_for_update(of=User)
        )
    )


async def revoke_login_grants(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID, *, role: Role | None = None
) -> None:
    """Withdraw grants no longer supported by this login's confirmed role; no commit."""
    if role not in (Role.owner, Role.admin):
        await session.execute(
            update(ClaimGrant)
            .where(
                ClaimGrant.family_id == family_id,
                ClaimGrant.issuer_user_id == user_id,
                ClaimGrant.consumed_at.is_(None),
                ClaimGrant.revoked_at.is_(None),
            )
            .values(revoked_at=claim_grants._now())
        )
    if role is None or role == Role.viewer:
        await session.execute(
            update(ClaimGrant)
            .where(
                ClaimGrant.family_id == family_id,
                ClaimGrant.claimant_user_id == user_id,
                ClaimGrant.consumed_at.is_(None),
                ClaimGrant.revoked_at.is_(None),
            )
            .values(revoked_at=claim_grants._now())
        )
    if role != Role.owner:
        await clear_recovery_holder(session, family_id, user_id)
        invitations = update(Invitation).where(
            Invitation.family_id == family_id,
            Invitation.invited_by_user_id == user_id,
            Invitation.status == InvitationStatus.pending,
        )
        if role == Role.admin:
            invitations = invitations.where(Invitation.role == Role.owner)
        await session.execute(invitations.values(status=InvitationStatus.revoked))
    if role is None or role == Role.viewer:
        await session.execute(
            update(ReportSchedule)
            .where(
                ReportSchedule.family_id == family_id,
                ReportSchedule.created_by_user_id == user_id,
                ReportSchedule.active.is_(True),
            )
            .values(active=False, last_status=ACCESS_PAUSED_STATUS)
        )


async def clear_recovery_holder(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID, *, notify_holder: bool = False
) -> None:
    """Caller holds the family lock; clear recovery authority in the same transaction."""
    key = await session.scalar(
        select(FamilyKey)
        .where(FamilyKey.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if key is None or key.recovery_holder_user_id != user_id:
        return
    key.recovery_holder_user_id = None
    emails = (
        await session.execute(
            select(User.id, User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(
                Membership.family_id == family_id,
                Membership.role == Role.owner,
                User.id != user_id if not notify_holder else true(),
                User.is_active.is_(True),
                ~pending_login_erasure(User.id),
            )
        )
    ).all()
    transaction = (
        session.sync_session.get_nested_transaction() or session.sync_session.get_transaction()
    )
    assert transaction is not None  # noqa: S101 — the key/recipient reads started a transaction
    notices: dict[SessionTransaction, set[tuple[uuid.UUID, str]]] = session.info.setdefault(
        "recovery_holder_notices", {}
    )
    notices.setdefault(transaction, set()).update(emails)
    if not session.info.get("recovery_holder_notice_hooks"):
        session.info["recovery_holder_notice_hooks"] = True
        event.listen(session.sync_session, "after_commit", _send_recovery_holder_notices)
        event.listen(session.sync_session, "after_soft_rollback", _discard_recovery_holder_notices)
        event.listen(
            session.sync_session, "after_transaction_end", _discard_recovery_holder_notices
        )


def _send_recovery_holder_notices(session: Session) -> None:
    transaction = session.get_nested_transaction() or session.get_transaction()
    notices: dict[SessionTransaction, set[tuple[uuid.UUID, str]]] = session.info.get(
        "recovery_holder_notices", {}
    )
    emails = notices.pop(transaction, set()) if transaction is not None else set()
    if transaction is not None and transaction.nested:
        # after_commit marks a successful savepoint release; rollback never merges its mail.
        # Wait for the durable root commit, which also releases the family locks.
        assert transaction.parent is not None  # noqa: S101 — a savepoint has an outer transaction
        notices.setdefault(transaction.parent, set()).update(emails)
        return
    # Console mail would log addresses and corrupt the erasure CLI's JSON output.
    if not email_delivery_configured():
        return
    for affected_user_id, email in emails:
        spawn_email(
            send_email(
                MailIntent("security", email, str(uuid4()), affected_user_id, None),
                subject="Replace your DossierMD recovery phrase",
                text="Your family's recovery phrase should be replaced — Settings → Security.",
            ),
            label="recovery phrase replacement notice",
        )


def _discard_recovery_holder_notices(session: Session, transaction: SessionTransaction) -> None:
    notices: dict[SessionTransaction, set[tuple[uuid.UUID, str]]] = session.info.get(
        "recovery_holder_notices", {}
    )
    for pending in list(notices):
        ancestor: SessionTransaction | None = pending
        while ancestor is not None:
            if ancestor is transaction:
                notices.pop(pending)
                break
            ancestor = ancestor.parent
    if not notices:
        session.info.pop("recovery_holder_notices", None)


async def remove_connectors(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_ids: Collection[uuid.UUID] | None = None,
) -> None:
    """Delete live cloud connectors and their credentials; recorded readings stay.

    Called wherever a person (or the whole family) stops belonging here — move-out,
    leaving, removal, erasure — so the old family never keeps pulling their device data.
    Whoever keeps the person reconnects under their own key."""
    stmt = delete(Integration).where(Integration.family_id == family_id)
    if member_ids is not None:
        if not member_ids:
            return
        stmt = stmt.where(Integration.member_id.in_(member_ids))
    await session.execute(stmt)


async def _revoke_login_keys(
    session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID
) -> None:
    """A departing login keeps no way into this family's vault: its family-key wraps go (a
    re-invite must not hand them back, and a reset guard must not count it as a holder), and
    its API tokens and AI-assistant grants for this family end with their key wraps."""
    now = claim_grants._now()
    held = await session.scalars(
        delete(FamilyMemberKey)
        .where(FamilyMemberKey.family_id == family_id, FamilyMemberKey.user_id == user_id)
        .returning(FamilyMemberKey.id)
    )
    if held.all():
        # Their device may still hold the keys: offer the owners a change of keys.
        await session.execute(
            update(FamilyKey)
            .where(FamilyKey.family_id == family_id)
            .values(rotation_recommended_at=now)
        )
    await session.execute(
        update(PersonalAccessToken)
        .where(
            PersonalAccessToken.family_id == family_id,
            PersonalAccessToken.user_id == user_id,
            PersonalAccessToken.revoked_at.is_(None),
        )
        .values(revoked_at=now, wrapped_dk_standard=None)
        .execution_options(synchronize_session=False)
    )
    grants = select(McpGrant.id).where(McpGrant.family_id == family_id, McpGrant.user_id == user_id)
    await session.execute(
        update(McpToken)
        .where(McpToken.grant_id.in_(grants), McpToken.revoked_at.is_(None))
        .values(revoked_at=now, wrapped_dk_standard=None)
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        update(McpGrant)
        .where(
            McpGrant.family_id == family_id,
            McpGrant.user_id == user_id,
            McpGrant.revoked_at.is_(None),
        )
        .values(revoked_at=now)
        .execution_options(synchronize_session=False)
    )


def can_own_family(user: User) -> bool:
    """Whether this login's device could open a new family's keys. Under zero-standing-key
    custody one without a device key could not, and would own a family nobody can read."""
    return get_settings().tno_mode != "enforce" or bool(user.pub_user_kem)


async def detach_login(
    session: AsyncSession,
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    actor_id: str,
    reason: str,
    reprovision: bool = False,
) -> None:
    """Remove login access while keeping the person's history; caller owns guards/commit."""
    from contextlib import nullcontext

    from app.services.erasure import sweep
    from app.services.erasure.preparation import prepare_erasure

    scope = prepare_erasure(session, family_ids=[family_id]) if reprovision else nullcontext()
    async with scope as preparation:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        claimed = (
            await session.execute(
                select(FamilyMember)
                .where(FamilyMember.family_id == family_id, FamilyMember.user_id == user_id)
                .execution_options(populate_existing=True)
            )
        ).scalars()
        claimed_ids = []
        for member in claimed:
            claimed_ids.append(member.id)
            member.user_id = None
            # Empty journals are released; written journals stay sealed to their author.
            await release_unused_journal(session, member)
        # The person's history stays as a managed record; their live device feed does not.
        await remove_connectors(session, family_id, claimed_ids)
        await revoke_login_grants(session, family_id, user_id)
        await _revoke_login_keys(session, family_id, user_id)
        # Account closure reuses this path, so deletion uses the shared erasure core too.
        table = cast(Table, Membership.__table__)
        await sweep.delete_where(
            session, table, (table.c.family_id == family_id) & (table.c.user_id == user_id), {}
        )
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=actor_id,
            action=AuditAction.membership_revoke,
            family_id=family_id,
            resource=str(user_id),
            reason="moved out to own family" if reason == "moveout" else None,
        )
        user = await session.get(User, user_id)
        if (
            reprovision
            and user is not None
            and user.is_active
            and can_own_family(user)
            and not await session.scalar(
                select(Membership.id).where(Membership.user_id == user_id).limit(1)
            )
        ):
            assert preparation is not None  # noqa: S101 — reprovision entered its preparation scope
            await create_unit(
                session,
                owner=user,
                name=f"{user.display_name}'s unit",
                is_personal=True,
                self_member_name=user.display_name,
                recovery_phrase_shown=False,
                prepared=preparation.for_user(user.id),
                # Recovery of an existing login, never churn-limited.
                purpose=UnitCreationPurpose.survivor,
            )


class UnitCreationPurpose(enum.Enum):
    """Why a family is being created. Internal only: never a request field.

    ``initial`` (the default): an account's FIRST family — registration, or POST /units for
    a login with no membership. Any existing membership refuses with 409
    ``family_already_exists`` before key/KDF/person work; its self-person spends the daily
    new-person allowance. ``move_out``: the destination of an authorized self move-out,
    graduation or leave copy (the caller validated the departure); empty, the person
    arrives by relocation. ``survivor``: reprovisioning an active login a cut left with no
    family; never limited. ``demo_seed``: the operator-only demo seeder's demo logins.
    A purpose is not authority on its own: each is checked against current state here."""

    initial = "initial"
    move_out = "move_out"
    survivor = "survivor"
    demo_seed = "demo_seed"


async def _has_membership(session: AsyncSession, user_id: uuid.UUID) -> bool:
    return (
        await session.scalar(select(Membership.id).where(Membership.user_id == user_id).limit(1))
    ) is not None


async def create_unit(
    session: AsyncSession,
    *,
    owner: User,
    name: str,
    is_personal: bool,
    self_member_name: str | None,
    prepared_key: tuple[FamilyKey, str] | None = None,
    family_id: uuid.UUID | None = None,
    prepared: recovery.PreparedRecoveryWrap | None = None,
    recovery_phrase_shown: bool = True,
    purpose: UnitCreationPurpose = UnitCreationPurpose.initial,
) -> tuple[Family, str]:
    """Create a unit owned by ``owner``. Returns ``(family, recovery_code)``.

    The recovery code is shown to the user once and never stored reversibly.
    Pass ``self_member_name`` to also create the owner's own person record (their
    node in the health tree); pass ``None`` to create an empty unit.
    Set ``recovery_phrase_shown=False`` when reprovisioning discards the phrase.
    ``purpose`` (internal) is checked before anything is provisioned; see
    :class:`UnitCreationPurpose`.
    """
    from app.services.quota import admit_person_creation, quota_refusal

    if purpose is UnitCreationPurpose.move_out and self_member_name is not None:
        raise ValueError("a move-out destination is created empty")
    if purpose is UnitCreationPurpose.demo_seed and not owner.is_demo:
        raise ValueError("demo_seed creates families for demo logins only")
    # A cheap unlocked refusal BEFORE the recovery KDF: the locked recheck below decides.
    if purpose in (UnitCreationPurpose.initial, UnitCreationPurpose.survivor) and (
        await _has_membership(session, owner.id)
    ):
        raise quota_refusal("family_already_exists")
    family_id = family_id or (prepared.family_id if prepared else uuid.uuid4())
    from contextlib import nullcontext

    wrap_scope = (
        nullcontext(prepared)
        if prepared_key is not None
        else prepared_recovery_wrap(session, family_id, prepared)
    )
    async with wrap_scope as prepared:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        settings = get_settings()
        # Family creation can grow the login's lock set. Serialize its membership
        # insert with acceptance/closure's post-lock discovery before writing rows.
        locked_owner = await session.scalar(
            select(User)
            .where(User.id == owner.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        if locked_owner is None or not locked_owner.is_active:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "account is inactive")
        if purpose in (UnitCreationPurpose.initial, UnitCreationPurpose.survivor) and (
            await _has_membership(session, owner.id)
        ):
            # One account = one family: extra families come only from the authorized
            # internal flows (move-out destination, survivor reprovisioning, demo seed).
            raise quota_refusal("family_already_exists")
        if purpose is UnitCreationPurpose.initial and self_member_name is not None:
            # The first self-person is a new person like any other (churn bound).
            await admit_person_creation(session, actor_user_id=owner.id, incoming=1)
        family = Family(
            id=family_id,
            name=name,
            is_personal=is_personal,
            member_seats=settings.default_member_seats,
            user_seats=settings.default_user_seats,
            storage_quota_bytes=(
                settings.default_storage_mb * 1024 * 1024
                if settings.default_storage_mb is not None
                else None
            ),
        )
        session.add(family)
        await session.flush()  # assign family.id

        session.add(Membership(user_id=owner.id, family_id=family.id, role=Role.owner))
        # A conservative default auto-share policy (first-degree, hereditary only).
        # It governs reach only; nothing shares without an accepted connection AND a
        # confirmed biological link.
        session.add(SharingPolicy(family_id=family.id))

        # A brand-new unit holds no readings, so its (empty) rollup cache is complete by
        # construction and every in-band write keeps it that way. Recording that here is what
        # lets GET /measurements/daily answer `coverage.complete` truthfully without waiting
        # on the operator-gated nightly backfill.
        await mark_rollups_current(session, family.id)

        if prepared_key is None:
            if purpose is UnitCreationPurpose.demo_seed and settings.tno_mode == "enforce":
                from app.security.boundary import provision_demo_tno_family_key

                key, recovery_code = await provision_demo_tno_family_key(
                    session, family.id, owner_user_id=owner.id
                )
            elif settings.tno_mode == "enforce":
                from app.security.rotation import build_tno_family_key

                if not owner.pub_user_kem:
                    raise RuntimeError("a login without a device key cannot own a family")
                key, member_key, bundle, recovery_code = await build_tno_family_key(
                    family.id,
                    owner_user_id=owner.id,
                    owner_pub_kem=bytes(owner.pub_user_kem),
                    recovery_phrase=prepared.phrase if prepared is not None else None,
                )
                bundle.zeroize()
                key.recovery_holder_user_id = owner.id if recovery_phrase_shown else None
                session.add_all([key, member_key])
            else:
                key, recovery_code = await provision_family_key(
                    session,
                    family.id,
                    recovery_holder_user_id=owner.id if recovery_phrase_shown else None,
                    prepared=prepared,
                )
        else:
            key, recovery_code = prepared_key
            key.recovery_holder_user_id = owner.id if recovery_phrase_shown else None
            session.add(key)
        if self_member_name is not None:
            await _add_self_member(session, family.id, owner.id, self_member_name, key)
        await record_audit(
            session,
            actor_type=ActorType.user,
            actor_id=str(owner.id),
            action=AuditAction.unit_create,
            family_id=family.id,
            resource=str(family.id),
        )
        await session.flush()
        return family, recovery_code


async def _add_self_member(
    session: AsyncSession,
    family_id: uuid.UUID,
    user_id: uuid.UUID,
    name: str,
    key: FamilyKey,
) -> None:
    """The owner's own person. A device-held (tno_v3) family keeps the name only as
    ciphertext: the row is written with a blank name and the name is sealed to the family's
    public vault key, as at OPAQUE sign-up, so it never reaches SQL in clear."""
    sealed = key.custody_mode == CUSTODY_TNO_V3
    member = FamilyMember(
        family_id=family_id, user_id=user_id, is_self=True, display_name="" if sealed else name
    )
    session.add(member)
    await session.flush()
    if sealed:
        async with open_public_family_cipher(session, family_id, member_id=member.id) as pub_c:
            member.display_name_ciphertext = pub_c.encrypt_str(
                name, context=member.aad_context("display_name_ciphertext")
            )


async def _member_is_referenced(session: AsyncSession, member: FamilyMember) -> bool:
    """Does anything at all point at ``member``? Walks the model registry instead of naming
    tables, so a domain added later can't quietly make "empty" mean "empty except your new
    thing". Short-circuits on the first hit."""
    if member.has_photo:
        return True
    for mapper in Base.registry.mappers:
        if "member_id" not in {c.key for c in mapper.columns}:
            continue
        if mapper.class_ is ConnectorDeletion:
            continue  # a note that something was removed: nothing the person has or can delete
        found = (
            await session.execute(
                select(func.count())
                .select_from(mapper.class_)
                .where(mapper.class_.member_id == member.id)
            )
        ).scalar_one()
        if found:
            return True
    # Tables that reference people under other column names (the tree edges + identity links).
    for model, columns in (
        (MemberRelationship, (MemberRelationship.from_member_id, MemberRelationship.to_member_id)),
        (
            MemberLink,
            (MemberLink.a_member_id, MemberLink.b_member_id, MemberLink.suggested_b_member_id),
        ),
    ):
        found = (
            await session.execute(
                select(func.count())
                .select_from(model)
                .where(or_(*(col == member.id for col in columns)))
            )
        ).scalar_one()
        if found:
            return True
    return False


async def claim_self_member(
    session: AsyncSession,
    *,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    user: User,
    grant_token: str | None = None,
    revalidate: Callable[[], Awaitable[None]] | None = None,
) -> FamilyMember:
    """Point ``user``'s login at an existing person in ``family_id`` — "that imported person
    is me" — and retire the empty placeholder their account was created with.

    Deliberately narrow: it only ever claims an *unclaimed* person, and it only removes a
    placeholder that has no data of its own, so no history can be lost by claiming. A
    placeholder that has been used is a different (and much bigger) problem — merging two
    people — which this refuses rather than guesses at. Does NOT commit.

    The stored ``is_self`` column marks the family's *root* person (there must be at most
    one) — it only transfers to ``target`` when the retired placeholder was itself that root.
    A co-member's placeholder (e.g. one created via a plain invite accept, with no member_id)
    is never the root, so claiming through it leaves ``target.is_self`` False — same as the
    invitation-claim precedent (``invitations.apply_acceptance``), which never touches it.
    """
    # Preserve authentication-time identity before any populate_existing refresh.
    user_id, version = user.id, user.token_version
    with session.no_autoflush:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        # Resolve the path before token errors, without taking target locks out of order.
        addressed = await get_member(
            session, family_id, member_id, detail="person not found in this family"
        )
        if addressed.user_id is not None:
            raise HTTPException(409, claim_grants.PERSON_HAS_LOGIN)
        grant = await claim_grants.lock_claim_grant(
            session,
            family_id=family_id,
            member_id=member_id,
            claimant=user,
            token=grant_token,
        )
        # HTTP callers retain their authentication-time device context across lock waits.
        # Actor locks are held here, so a concurrent sign-out cannot pass this boundary.
        if revalidate is not None:
            await revalidate()
        fresh = await session.get(User, user_id, populate_existing=True)
        if fresh is None or fresh.token_version != version:
            raise HTTPException(401, "session expired, sign in again")
        user = fresh
        target = await claim_grants.lock_claim_target(session, family_id, member_id)
        claim_grants.require_claim_age(target, tz=user.timezone)
    # A person identity-linked to a connected unit isn't ours to claim — their record lives
    # there (they may have GRADUATED out of this family, leaving this placeholder bridged to
    # their own account). Mirrors the same refusal in ``delete_member`` and
    # ``invite_member_to_graduate``.
    linked = (
        await session.execute(
            select(MemberLink.id)
            .where(
                MemberLink.status == LinkStatus.confirmed,
                or_(MemberLink.a_member_id == member_id, MemberLink.b_member_id == member_id),
            )
            .limit(1)
        )
    ).first()
    if linked is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "person_linked: this person is linked to another account — their record lives "
            "in the connected unit, so they can't be claimed here.",
        )

    # The person this login currently *is* in this unit, if any. Several would mean the login
    # was pointed at more than one person; the unit's own root ("self") is the one to retire.
    mine = list(
        (
            await session.execute(
                select(FamilyMember)
                .where(FamilyMember.family_id == family_id, FamilyMember.user_id == user.id)
                .order_by(FamilyMember.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    placeholder = next((m for m in mine if m.is_self), mine[0] if mine else None)
    if placeholder is not None and await _member_is_referenced(session, placeholder):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "self_not_empty: your current profile already has data — claiming is only for "
            "a fresh account",
        )

    from app.services.connector_activity import remember_deleted

    # The journal half of the claim: refuses (409) a person whose journal a DIFFERENT login
    # wrote, and starts the journal private — as the invitation claim does.
    await claim_journal_for(session, target, user.id)
    grant.consumed_at = claim_grants._now()
    target.user_id = user.id
    if placeholder is not None and placeholder.is_self:
        target.is_self = True
    if placeholder is not None:
        # What the login deleted from a connected account stays deleted for the claimed person.
        for deleted in await session.scalars(
            select(ConnectorDeletion).where(
                ConnectorDeletion.family_id == family_id,
                ConnectorDeletion.member_id == placeholder.id,
            )
        ):
            await remember_deleted(
                session,
                {
                    "family_id": family_id,
                    "member_id": target.id,
                    "provider": deleted.provider,
                    "item_key": deleted.item_key,
                },
            )
        # Membership rows key on (user_id, family_id) — same unit, so nothing to relink.
        await session.delete(placeholder)
    await session.flush()
    await claim_grants.revoke_person_claim_grants(session, family_id=family_id, member_id=member_id)
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=str(user.id),
        action=AuditAction.member_claim_self,
        family_id=family_id,
        resource=str(target.id),
        details=AuditDetails(
            related_ids=(grant.id, placeholder.id) if placeholder is not None else (grant.id,)
        ),
    )
    return target
