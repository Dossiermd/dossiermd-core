"""Synchronous access cuts, committed before the worker's slow row sweep."""

from __future__ import annotations

import dataclasses
import datetime
import uuid
from collections.abc import Sequence
from typing import Any, Literal, cast

from sqlalchemy import Table, inspect, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.extensions import erasure_participants
from app.models.audit import ActorType, AuditAction
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.connection import UnitConnection
from app.models.device import UserDevice
from app.models.document import Document, DocumentCollection, DocumentShareLink
from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.family_key import FamilyKey, FamilyMemberKey
from app.models.schedule import Notification
from app.models.user import User
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services.api_key import revoke_all_for_user
from app.services.breakglass import sever_emergency_access
from app.services.email_verification import trusted_email
from app.services.erasure import sweep
from app.services.erasure.guard import cancel_subject_report_egress, pending_login_erasure
from app.services.erasure.ledger import _STAYS_STRENGTH
from app.services.erasure.outbox import enqueue_side_effect
from app.services.erasure.preparation import prepare_erasure
from app.services.family_erase import ReprovisionedUser, locked_login_memberships
from app.services.inbound_mail.retention import lock_user_inbound_families, purge_user_inbound
from app.services.units import (
    UnitCreationPurpose,
    can_own_family,
    create_unit,
    detach_login,
    has_surviving_owner,
    remove_connectors,
    revoke_login_grants,
)


class MembershipChangedError(Exception):
    """The family erasure scope changed after the caller authenticated."""


class NewOwnerRequiredError(ValueError):
    """An explicit shared-family departure must preserve an owner."""


class SharedChoiceError(ValueError):
    def __init__(
        self,
        code: Literal[
            "sole_login",
            "new_owner_required",
            "invalid_successor",
            "successor_unverified",
            "owner_only",
            "no_owner_left",
            "erasure_pending",
        ],
    ) -> None:
        super().__init__(code)
        self.code = code


def validate_shared_choice(
    memberships: Sequence[Membership],
    caller_id: uuid.UUID,
    choice: tuple[str, uuid.UUID | None],
    *,
    surviving_owner: bool,
    require_successor: bool = True,
) -> None:
    """Validate ownership in the supplied membership view without I/O or mutations."""
    if len(memberships) == 1:
        raise SharedChoiceError("sole_login")
    caller = next(m for m in memberships if m.user_id == caller_id)
    new_owner_user_id = choice[1]
    if (
        caller.role == Role.owner
        and not surviving_owner
        and new_owner_user_id is None
        and require_successor
    ):
        raise SharedChoiceError("new_owner_required")
    if new_owner_user_id is not None:
        if not any(m.user_id == new_owner_user_id and m is not caller for m in memberships):
            raise SharedChoiceError("invalid_successor")
        if caller.role != Role.owner:
            raise SharedChoiceError("owner_only")


async def has_active_successor(
    session: AsyncSession, memberships: Sequence[Membership], user_id: uuid.UUID
) -> bool:
    pending_by_user = {m.user_id: m for m in memberships}
    users = await session.scalars(
        select(User).where(
            User.id.in_([m.user_id for m in memberships if m.user_id != user_id]),
            User.is_active.is_(True),
            ~pending_login_erasure(User.id),
        )
    )
    return any(successor_is_selectable(pending_by_user[u.id], u) for u in users)


async def leaves_without_owner(
    session: AsyncSession, memberships: Sequence[Membership], user_id: uuid.UUID
) -> bool:
    """Whether this owner's departure leaves no active owner and nobody able to become one."""
    caller = next((m for m in memberships if m.user_id == user_id), None)
    return (
        caller is not None
        and caller.role == Role.owner
        and len(memberships) > 1
        and not await has_surviving_owner(session, caller.family_id, user_id)
        and not await has_active_successor(session, memberships, user_id)
    )


def successor_is_selectable(membership: Membership, user: User) -> bool:
    """Pending invitations need a trusted address before an explicit owner handoff."""
    return user.is_active and (membership.pending_role is None or trusted_email(user) is not None)


async def validate_successor(
    session: AsyncSession, user_id: uuid.UUID | None, *, family_id: uuid.UUID
) -> None:
    """A chosen successor must be selectable and not awaiting login erasure."""
    if user_id is None:
        return
    row = (
        await session.execute(
            select(Membership, User)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.family_id == family_id,
                User.id == user_id,
                ~pending_login_erasure(User.id),
            )
            .with_for_update(of=User)
            .execution_options(populate_existing=True)
        )
    ).first()
    if row is None or not row[1].is_active:
        raise SharedChoiceError("invalid_successor")
    if not successor_is_selectable(*row):
        raise SharedChoiceError("successor_unverified")


async def auto_promote_owner(
    session: AsyncSession,
    memberships: Sequence[Membership],
    user_id: uuid.UUID,
    *,
    actor_id: str,
    reason: str,
) -> bool:
    """Preserve the last departing owner's family, preferring active successors."""
    caller = next((m for m in memberships if m.user_id == user_id), None)
    if (
        caller is None
        or caller.role != Role.owner
        or await has_surviving_owner(session, caller.family_id, user_id)
    ):
        return False
    candidates = [m for m in memberships if m.user_id != user_id and m.pending_role is None]
    if not candidates:
        return False
    eligible = dict(
        (
            await session.execute(
                select(User.id, User.is_active)
                .where(
                    User.id.in_([m.user_id for m in candidates]),
                    ~pending_login_erasure(User.id),
                )
                .order_by(User.id)
                .with_for_update()
            )
        ).all()
    )
    candidates = [m for m in candidates if m.user_id in eligible]
    if not candidates:
        return False
    priority = {Role.owner: -1, Role.admin: 0, Role.member: 1, Role.viewer: 2}
    successor = min(
        candidates, key=lambda m: (not eligible[m.user_id], priority[m.role], m.created_at, m.id)
    )
    if successor.role == Role.owner:
        return False
    successor.role = Role.owner
    await record_audit(
        session,
        actor_type=ActorType.user,
        actor_id=actor_id,
        action=AuditAction.membership_role_change,
        family_id=successor.family_id,
        resource=str(successor.user_id),
        reason=reason,
    )
    return True


@dataclasses.dataclass
class FamilyCut:
    request: ErasureRequest
    reprovisioned: list[ReprovisionedUser]


async def new_request(
    session: AsyncSession,
    *,
    scope: str,
    via: str,
    requested_by: uuid.UUID | None,
    target_family_id: uuid.UUID | None = None,
    target_member_id: uuid.UUID | None = None,
    target_user_id: uuid.UUID | None = None,
    parent_id: uuid.UUID | None = None,
    options: dict[str, Any] | None = None,
    reject_duplicate: bool = False,
) -> ErasureRequest:
    now = datetime.datetime.now(datetime.UTC)
    values = dict(
        scope=scope,
        requested_via=via,
        requested_by=None if via == "operator" else requested_by,
        target_family_id=target_family_id,
        target_member_id=target_member_id,
        target_user_id=target_user_id,
        parent_id=parent_id,
        options=options or {},
        status="accepted",
        next_attempt_at=now,
        accepted_at=now,
    )
    if reject_duplicate and via != "reapply":
        insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
        target = "target_family_id" if scope == "family" else "target_member_id"
        stmt = (
            insert(ErasureRequest)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=["scope", target],
                # Semgrep: scope is the literal family or person from this module's callers.
                # nosemgrep: avoid-sqlalchemy-text
                index_where=text(
                    f"completed_at IS NULL AND scope = '{scope}' AND requested_via <> 'reapply'"
                ),
            )
            .returning(ErasureRequest)
        )
        req = (await session.execute(stmt)).scalar_one_or_none()
        if req is None:
            raise LookupError("family not found" if scope == "family" else "person not found")
    else:
        req = ErasureRequest(**values)
        session.add(req)
        await session.flush()
    await enqueue_side_effect(session, req.id, "ledger_mirror", {})
    return req


async def _refuse_open_cut(session: AsyncSession, scope: str, target_id: uuid.UUID) -> None:
    """A known duplicate needs no preparation and must preserve its caller's writes."""
    target = (
        ErasureRequest.target_family_id if scope == "family" else ErasureRequest.target_member_id
    )
    with session.no_autoflush:
        if await session.scalar(
            select(ErasureRequest.id)
            .where(
                ErasureRequest.scope == scope,
                target == target_id,
                ErasureRequest.completed_at.is_(None),
                ErasureRequest.requested_via != "reapply",
            )
            .limit(1)
        ):
            raise LookupError("family not found" if scope == "family" else "person not found")


async def cut_family(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    requested_by: uuid.UUID | None,
    via: str,
    actor_id: str,
    parent_id: uuid.UUID | None = None,
) -> FamilyCut:
    if via != "reapply":
        await _refuse_open_cut(session, "family", family_id)
    async with prepare_erasure(session, family_ids=[family_id]) as preparation:
        now = datetime.datetime.now(datetime.UTC)
        # Serialise inbound-mail receipt/finalisation and DEK rotation with the key destruction
        # below; held until the caller commits (email in).
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        async with session.begin_nested():
            req = await new_request(
                session,
                scope="family",
                via=via,
                requested_by=requested_by,
                target_family_id=family_id,
                parent_id=parent_id,
                reject_duplicate=True,
            )
        affected = list(
            (
                await session.execute(
                    select(User)
                    .join(Membership, Membership.user_id == User.id)
                    .where(Membership.family_id == family_id)
                )
            ).scalars()
        )
        bg_pending_ids = list(
            await session.scalars(
                select(BreakGlassRequest.id).where(
                    BreakGlassRequest.family_id == family_id,
                    BreakGlassRequest.status == "pending",
                )
            )
        )
        # Retire unreleased report intents before the capability deletion below.
        await cancel_subject_report_egress(session, family_id=family_id)
        for participant in erasure_participants():
            if participant.on_family_cut is not None:
                await participant.on_family_cut(session, req, family_id)
        # The family's escrow-wrapped bundle leaves every 72-hour recovery hold (retried from
        # this outbox; a hold that covered only this family is deleted). Queued whenever the
        # recovery service is configured, whatever the wrap column says now: a hold can
        # still carry this family's bundle after its escrow was switched off.
        from app.services.recovery_hsm_client import get_recovery_hsm_client

        if get_recovery_hsm_client().active():
            await enqueue_side_effect(session, req.id, "hsm_purge", {"family_id": str(family_id)})
        # The key is gone, but stop the device feed now rather than at the sweep.
        await remove_connectors(session, family_id)
        counts: dict[str, int] = {}
        for table in sweep.capability_tables():
            if table.name == "inbound_addresses":
                # Deleting an address would cascade mail before the sweep records its blobs.
                await session.execute(
                    update(table)
                    .where(table.c.family_id == family_id, table.c.enabled.is_(True))
                    .values(enabled=False)
                )
                continue
            await sweep.delete_where(session, table, table.c.family_id == family_id, counts)
        if bg_pending_ids:
            from app.services.recovery_hsm_client import get_recovery_hsm_client

            hsm = get_recovery_hsm_client()
            for rid in bg_pending_ids:
                await hsm.veto_breakglass_hold(request_id=rid)
        await session.execute(
            update(BreakGlassGrant)
            .where(BreakGlassGrant.family_id == family_id)
            .values(
                active=False,
                wrapped_share_a=None,
                wrapped_share_b=None,
                wrapped_emergency_key=None,
                sealed_approval=None,
            )
        )
        # The other direction, as a disconnect does: the sweep takes the requests of what other
        # families granted this one, and a released report link would open again without them.
        for sides in (
            await session.execute(
                select(
                    UnitConnection.requester_family_id, UnitConnection.addressee_family_id
                ).where(
                    or_(
                        UnitConnection.requester_family_id == family_id,
                        UnitConnection.addressee_family_id == family_id,
                    )
                )
            )
        ).all():
            await sever_emergency_access(
                session,
                family_a=sides[0],
                family_b=sides[1],
                principal=Principal.worker("erasure"),
            )
        for table in (
            cast(Table, FamilyMemberKey.__table__),
            cast(Table, Membership.__table__),
            cast(Table, FamilyKey.__table__),
        ):
            await sweep.delete_where(session, table, table.c.family_id == family_id, counts)
        family = await session.get(Family, family_id)
        if family is not None:
            family.erasure_requested_at = now
        await record_audit(
            session,
            actor_type=ActorType.admin if via == "operator" else ActorType.user,
            actor_id=actor_id,
            action=AuditAction.erasure_accept,
            family_id=family_id,
            resource=f"erasure:{req.id}",
            reason="scope=family",
        )
        reprovisioned: list[ReprovisionedUser] = []
        for user in affected:
            if not user.is_active or not can_own_family(user):
                continue
            still = (
                await session.execute(
                    select(Membership.id).where(Membership.user_id == user.id).limit(1)
                )
            ).scalar_one_or_none()
            if still is not None:
                continue
            new_family, _phrase = await create_unit(
                session,
                owner=user,
                name=f"{user.display_name}'s unit",
                is_personal=True,
                self_member_name=user.display_name,
                recovery_phrase_shown=False,
                prepared=preparation.for_user(user.id),
                # A cut's survivor: recovery of an existing login, never churn-limited.
                purpose=UnitCreationPurpose.survivor,
            )
            reprovisioned.append(
                ReprovisionedUser(user_id=user.id, email=user.email, new_family_id=new_family.id)
            )
            if requested_by is None or user.id != requested_by:
                await enqueue_side_effect(
                    session,
                    req.id,
                    "notice",
                    {"user_id": str(user.id), "template": "family_erased"},
                )
        return FamilyCut(request=req, reprovisioned=reprovisioned)


async def cut_login(
    session: AsyncSession,
    user: User,
    *,
    shared: dict[uuid.UUID, tuple[str, uuid.UUID | None]],
    sole_family_ids: set[uuid.UUID],
    via: str,
    actor_id: str,
) -> tuple[ErasureRequest, int, int]:
    """Cut login access and queue its solely occupied families before hard deletion."""
    async with prepare_erasure(session, user_id=user.id, closing_login=True):
        # Family locks come before any user-row lock or write (email in).
        user_id = user.id
        await lock_user_inbound_families(session, user_id)
        locked_user = await session.get(User, user_id, populate_existing=True)
        if locked_user is None:
            raise LookupError("erasure target not found")
        user = locked_user
        # Verify the locked classification before any mutation; only the authenticated
        # scope passed by the caller may be erased.
        by_family = await locked_login_memberships(session, user.id)
        if {
            fid for fid, memberships in by_family.items() if len(memberships) == 1
        } != sole_family_ids:
            raise MembershipChangedError
        for family_id, choice in shared.items():
            memberships = by_family.get(family_id)
            if memberships is None or family_id in sole_family_ids:
                raise MembershipChangedError
            try:
                validate_shared_choice(
                    memberships,
                    user.id,
                    choice,
                    surviving_owner=await has_surviving_owner(session, family_id, user.id),
                    require_successor=await has_active_successor(session, memberships, user.id),
                )
                await validate_successor(session, choice[1], family_id=family_id)
            except SharedChoiceError as exc:
                if exc.code == "new_owner_required":
                    raise NewOwnerRequiredError("new_owner_required") from None
                raise MembershipChangedError from None
        parent = await new_request(
            session, scope="login", via=via, requested_by=user.id, target_user_id=user.id
        )
        user.is_active = False
        user.token_version += 1
        await revoke_all_for_user(
            session, user.id, principal=Principal.user(str(user.id)), reason="account close"
        )
        await session.execute(
            update(UserDevice)
            .where(UserDevice.user_id == user.id, UserDevice.revoked_at.is_(None))
            .values(revoked_at=datetime.datetime.now(datetime.UTC))
        )

        async def blob_receipt(backend: str, ref: str) -> None:
            await enqueue_side_effect(
                session, parent.id, "blob_delete", {"backend": backend, "ref": ref}
            )

        # Discard open mail at the access cut; deletion receipts commit with the tombstones.
        await purge_user_inbound(session, user.id, blob_receipt=blob_receipt)
        for family_id in sorted(sole_family_ids):
            await revoke_login_grants(session, family_id, user.id)
            await cut_family(
                session,
                family_id,
                requested_by=user.id,
                via=via,
                actor_id=actor_id,
                parent_id=parent.id,
            )
        persons_queued = 0
        for family_id, memberships in by_family.items():
            if family_id in sole_family_ids:
                continue
            # Omitted choices and choices without a selectable successor use the R2 fallback.
            if family_id not in shared or shared[family_id][1] is None:
                await auto_promote_owner(
                    session,
                    memberships,
                    user.id,
                    actor_id=actor_id,
                    reason="auto-promoted on owner closure",
                )
            stays, new_owner_user_id = shared.get(family_id, ("everything", None))
            if new_owner_user_id is not None:
                successor = next(m for m in memberships if m.user_id == new_owner_user_id)
                successor.role = Role.owner
                await record_audit(
                    session,
                    actor_type=ActorType.user,
                    actor_id=actor_id,
                    action=AuditAction.membership_role_change,
                    family_id=family_id,
                    resource=str(successor.user_id),
                    reason="owner",
                )
            member_id = await session.scalar(
                select(FamilyMember.id).where(
                    FamilyMember.family_id == family_id,
                    FamilyMember.user_id == user.id,
                    FamilyMember.erasure_requested_at.is_(None),
                )
            )
            if stays != "everything":
                req = await cut_person(
                    session,
                    family_id,
                    user_id=user.id,
                    stays=stays,
                    new_owner_user_id=None,
                    via=via,
                    actor_id=actor_id,
                    parent_id=parent.id,
                )
                persons_queued += int(req is not None)
            else:
                await detach_login(session, family_id, user.id, actor_id=actor_id, reason="orphan")
            # Same notice as explicit leave; everything retains in-app notice only.
            if member_id is not None and stays != "nothing":
                session.add(
                    Notification(
                        family_id=family_id,
                        kind="moved_out",
                        member_id=member_id,
                        due_on=datetime.datetime.now(datetime.UTC).date(),
                    )
                )
        return parent, len(sole_family_ids), persons_queued


async def cut_person(
    session: AsyncSession,
    family_id: uuid.UUID,
    *,
    member_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    target_user_id: uuid.UUID | None = None,
    stays: str,
    new_owner_user_id: uuid.UUID | None,
    via: str,
    actor_id: str,
    parent_id: uuid.UUID | None = None,
    detach: bool = True,
) -> ErasureRequest | None:
    if detach and via != "reapply" and member_id is not None and user_id is None:
        await _refuse_open_cut(session, "person", member_id)
    from contextlib import nullcontext

    closing_login = False
    if user_id is not None and parent_id is not None:
        with session.no_autoflush:
            candidate = await session.get(User, user_id)
            if (
                candidate is not None
                and not candidate.is_active
                and inspect(candidate).attrs.is_active.history.has_changes()
            ):
                closing_login = bool(
                    await session.scalar(
                        select(ErasureRequest.id).where(
                            ErasureRequest.id == parent_id,
                            ErasureRequest.scope == "login",
                            ErasureRequest.target_user_id == user_id,
                            ErasureRequest.completed_at.is_(None),
                        )
                    )
                )
    scope = (
        prepare_erasure(session, family_ids=[family_id], closing_login=closing_login)
        if detach
        else nullcontext()
    )
    async with scope:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        if member_id is None and user_id is None:
            raise LookupError("person not found")
        member = (
            await session.execute(
                select(FamilyMember)
                .where(
                    FamilyMember.family_id == family_id,
                    FamilyMember.id == member_id
                    if member_id is not None
                    else FamilyMember.user_id == user_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if member is None:
            if user_id is not None:
                await detach_login(
                    session,
                    family_id,
                    user_id,
                    actor_id=actor_id,
                    reason="orphan",
                    reprovision=True,
                )
                return None
            raise LookupError("person not found")
        existing_request = None
        if member.erasure_requested_at is not None and via != "reapply":
            if user_id is None:
                raise LookupError("person not found")
            existing_request = await session.scalar(
                select(ErasureRequest)
                .where(
                    ErasureRequest.scope == "person",
                    ErasureRequest.target_member_id == member.id,
                )
                # Include a child that completed while we waited for its lock.
                .order_by(
                    ErasureRequest.status == "completed",
                    ErasureRequest.completed_at.desc(),
                    ErasureRequest.accepted_at,
                    ErasureRequest.id,
                )
                .limit(1)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
            if existing_request is None:
                raise LookupError("person not found")
            if (
                _STAYS_STRENGTH[existing_request.options.get("stays", "nothing")]
                < _STAYS_STRENGTH[stays]
            ):
                raise SharedChoiceError("erasure_pending")
        if via == "reapply" and detach and member.user_id is not None:
            memberships = list(
                await session.scalars(
                    select(Membership)
                    .where(
                        Membership.family_id == family_id,
                        or_(
                            Membership.user_id == member.user_id,
                            ~pending_login_erasure(Membership.user_id),
                        ),
                    )
                    .order_by(Membership.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            await auto_promote_owner(
                session,
                memberships,
                member.user_id,
                actor_id=actor_id,
                reason="auto-promoted on owner erasure replay",
            )
        if new_owner_user_id is not None:
            await validate_successor(session, new_owner_user_id, family_id=family_id)
            owner = (
                await session.execute(
                    select(Membership).where(
                        Membership.family_id == family_id,
                        Membership.user_id == new_owner_user_id,
                    )
                )
            ).scalar_one_or_none()
            if owner is None:
                raise LookupError("new owner not found")
            owner.role = Role.owner
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=actor_id,
                action=AuditAction.membership_role_change,
                family_id=family_id,
                resource=str(new_owner_user_id),
                reason="owner",
            )
        if existing_request is not None:
            if detach and member.user_id is not None:
                await detach_login(
                    session,
                    family_id,
                    member.user_id,
                    actor_id=actor_id,
                    reason="orphan",
                    reprovision=True,
                )
            # The login parent must wait for this already accepted person sweep too.
            if (
                parent_id is not None
                and existing_request.parent_id is None
                and existing_request.status != "completed"
            ):
                existing_request.parent_id = parent_id
            return existing_request
        now = datetime.datetime.now(datetime.UTC)
        try:
            requested_by = uuid.UUID(actor_id) if via in {"self", "owner"} else None
        except ValueError:
            requested_by = None
        subject_id = member.id
        async with session.begin_nested():
            req = await new_request(
                session,
                scope="person",
                via=via,
                requested_by=requested_by,
                target_family_id=family_id,
                target_member_id=subject_id,
                target_user_id=target_user_id if target_user_id is not None else member.user_id,
                options={"stays": stays},
                parent_id=parent_id,
                reject_duplicate=True,
            )
        # Retire unreleased report intents before grants/capabilities go.
        await cancel_subject_report_egress(session, family_id=family_id, member_id=member.id)
        # Whatever stays, the person's live device feed stops at the cut, not at the sweep.
        await remove_connectors(session, family_id, [member.id])
        counts: dict[str, int] = {}
        share_links = cast(Table, DocumentShareLink.__table__)
        await sweep.delete_where(
            session,
            share_links,
            (share_links.c.family_id == family_id)
            & or_(
                share_links.c.document_id.in_(
                    select(Document.id).where(
                        Document.family_id == family_id, Document.member_id == member.id
                    )
                ),
                share_links.c.collection_id.in_(
                    select(DocumentCollection.id).where(
                        DocumentCollection.family_id == family_id,
                        DocumentCollection.member_id == member.id,
                    )
                ),
            ),
            counts,
        )
        for table in sweep.capability_tables():
            if "member_id" not in table.c:
                continue
            predicate = (table.c.family_id == family_id) & (table.c.member_id == member.id)
            if table.name == "invitations":
                # Keep terminal claim/graduation bookkeeping, but retire every live token
                # so an old invitation cannot reclaim the retained placeholder.
                await session.execute(
                    update(table)
                    .where(predicate, table.c.status == "pending")
                    .values(status="revoked", wrapped_graduation_bundle=None)
                )
            else:
                await sweep.delete_where(session, table, predicate, counts)
        subject_user_id = member.user_id
        if detach and subject_user_id is not None:
            await detach_login(
                session,
                family_id,
                subject_user_id,
                actor_id=actor_id,
                reason="orphan",
                reprovision=True,
            )
        if stays != "everything":
            member.erasure_requested_at = now
            from app.services.export_jobs import retire_family_archives

            async def archive_receipt(backend: str, ref: str) -> None:
                await enqueue_side_effect(
                    session, req.id, "blob_delete", {"backend": backend, "ref": ref}
                )

            # A family archive made before the cut holds this person's data.
            await retire_family_archives(session, family_id, blob_delete=archive_receipt)
        if via == "self":
            owners = (
                await session.execute(
                    select(Membership.user_id).where(
                        Membership.family_id == family_id,
                        Membership.role == Role.owner,
                    )
                )
            ).scalars()
            for owner_id in owners:
                if owner_id != subject_user_id:
                    await enqueue_side_effect(
                        session,
                        req.id,
                        "notice",
                        {"user_id": str(owner_id), "template": "member_left"},
                    )
        await record_audit(
            session,
            actor_type=ActorType.admin if via == "operator" else ActorType.user,
            actor_id=actor_id,
            action=AuditAction.erasure_accept,
            family_id=family_id,
            resource=f"erasure:{req.id}",
            reason="scope=person",
        )
        return req
