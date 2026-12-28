"""Self-service family departure and requester/subject erasure progress."""

from __future__ import annotations

import uuid
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import prepare_reauth, reauth_passkey, recheck_owner_session, recheck_reauth
from app.api.erasure_errors import shared_choice_http_error
from app.audit.log import record_audit
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_current_user,
    get_dispatcher,
    get_redis,
    get_redis_degraded,
    refresh_current_user,
    require_family_access,
    require_locked_login_family_access,
)
from app.models.audit import ActorType, AuditAction
from app.models.document import Document
from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.record import MedicalRecord
from app.models.schedule import Notification
from app.models.user import User
from app.realtime import publish_change
from app.schemas import (
    ClosePreviewFamily,
    ClosePreviewOut,
    ClosePreviewShared,
    ErasureRequestOut,
    LeaveFamilyOut,
    LeaveFamilyRequest,
    OwnerCandidate,
)
from app.services import auth_links
from app.services.erasure.cut import (
    MembershipChangedError,
    SharedChoiceError,
    auto_promote_owner,
    cut_person,
    has_active_successor,
    leaves_without_owner,
    successor_is_selectable,
    validate_shared_choice,
    validate_successor,
)
from app.services.erasure.guard import pending_login_erasure
from app.services.erasure.preparation import prepare_erasure
from app.services.family_erase import locked_login_memberships
from app.services.family_live import GOING, publish_each, share_recipients, tree_families
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.moveout import (
    MoveOutError,
    PreparedMoveOut,
    dispatch_move_out_scans,
    move_out_member,
    prepare_move_out,
    validate_move_out_source,
)
from app.services.retry_errors import AUTH_RESPONSES
from app.services.units import detach_login, has_surviving_owner
from app.tasks import TaskDispatcher, wake_erasure_safely

router = APIRouter(tags=["erasure"], responses=AUTH_RESPONSES)


@router.get("/auth/close-account/preview", response_model=ClosePreviewOut)
async def close_account_preview(
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ClosePreviewOut:
    try:
        await lock_user_inbound_families(session, current.user_id)
    except LookupError:
        raise HTTPException(404, "account no longer exists") from None
    await refresh_current_user(session, current)
    families = (
        await session.execute(
            select(Family, Membership.role)
            .join(Membership, Membership.family_id == Family.id)
            .where(Membership.user_id == current.user.id)
            .order_by(Family.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    erase: list[ClosePreviewFamily] = []
    shared: list[ClosePreviewShared] = []
    for family, role in families:
        logins = (
            await session.execute(
                select(Membership, User)
                .join(User, User.id == Membership.user_id)
                .where(Membership.family_id == family.id, ~pending_login_erasure(User.id))
                .order_by(Membership.created_at, Membership.id)
                .execution_options(populate_existing=True)
            )
        ).all()
        # Family.name and User.display_name are Tier-0, as in /me and /units.
        if len(logins) == 1:
            counts = {}
            for key, model in (
                ("members", FamilyMember),
                ("records", MedicalRecord),
                ("documents", Document),
            ):
                counts[key] = (
                    await session.execute(
                        select(func.count()).select_from(model).where(model.family_id == family.id)
                    )
                ).scalar_one()
            erase.append(ClosePreviewFamily(family_id=family.id, name=family.name, **counts))
        else:
            candidates = [
                OwnerCandidate(
                    user_id=u.id, display_name=u.display_name, pending_role=m.pending_role
                )
                for m, u in logins
                if u.id != current.user.id and successor_is_selectable(m, u)
            ]
            only_owner = role == Role.owner and not any(
                m.role == Role.owner and u.id != current.user.id and u.is_active for m, u in logins
            )
            shared.append(
                ClosePreviewShared(
                    family_id=family.id,
                    name=family.name,
                    is_last_owner=only_owner and bool(candidates),
                    left_without_owner=only_owner and not candidates,
                    candidates=candidates,
                )
            )
    return ClosePreviewOut(erase=erase, shared=shared)


@router.get("/erasure-requests/{id}", response_model=ErasureRequestOut)
async def request_status(
    id: uuid.UUID,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ErasureRequestOut:
    req = await session.get(ErasureRequest, id)
    if req is None or (
        req.requested_by != current.user.id and req.target_user_id != current.user.id
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "erasure request not found")
    return ErasureRequestOut.model_validate(req, from_attributes=True)


@router.post(
    "/families/{family_id}/leave",
    response_model=LeaveFamilyOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def leave_family(
    request: Request,
    family_id: uuid.UUID,
    req: LeaveFamilyRequest,
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
    dispatcher: TaskDispatcher = Depends(get_dispatcher),
    redis: Any = Depends(get_redis),
    redis_degraded: bool = Depends(get_redis_degraded),
) -> LeaveFamilyOut:
    """Cut the caller's access, optionally copying before queuing the chosen purge."""
    proof = await prepare_reauth(
        redis,
        current,
        request,
        session,
        "family_leave",
        req.totp_code,
        degraded=redis_degraded,
        owner_proof=req,
        passkey=reauth_passkey(req),
        passkey_factor=True,
    )

    async def lock_families(new_family_id: uuid.UUID | None = None) -> None:
        if new_family_id is not None:
            from app.services.inbound_mail.retention import lock_user_inbound_families

            await lock_user_inbound_families(
                session, current.user_id, additional_family_ids=(family_id, new_family_id)
            )
        await require_locked_login_family_access(family_id, current, session)

    try:
        async with AsyncExitStack() as stack:
            prepared = None
            if req.take_copy:
                subject = await session.scalar(
                    select(FamilyMember).where(
                        FamilyMember.family_id == family_id,
                        FamilyMember.user_id == current.user.id,
                    )
                )
                if subject is None:
                    raise HTTPException(422, {"code": "nothing_to_copy"})
                prepared = await stack.enter_async_context(
                    prepare_move_out(
                        session,
                        family_id=family_id,
                        member_id=subject.id,
                        principal=current.principal,
                        lock_families=lock_families,
                        # A prior person cut must not trap the login in the family.
                        allow_pending_person=True,
                    )
                )
            else:
                await stack.enter_async_context(
                    prepare_erasure(session, family_ids=[family_id], user_id=current.user_id)
                )
                await lock_families()
            await recheck_owner_session(session, current, proof)
            link_epoch = auth_links.auth_credential_epoch(current.user)
            await recheck_reauth(session, current.user, proof)
            # Keep classification and access cut in one locked transaction.
            memberships = (await locked_login_memberships(session, current.user.id)).get(
                family_id, []
            )
            caller = next((m for m in memberships if m.user_id == current.user.id), None)
            if caller is None:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "not a member of this family")
            active_successor = await has_active_successor(session, memberships, current.user.id)
            try:
                validate_shared_choice(
                    memberships,
                    current.user.id,
                    (req.stays, req.new_owner_user_id),
                    surviving_owner=await has_surviving_owner(session, family_id, current.user.id),
                    require_successor=active_successor,
                )
                await validate_successor(session, req.new_owner_user_id, family_id=family_id)
                if not req.accept_no_owner and await leaves_without_owner(
                    session, memberships, current.user.id
                ):
                    raise SharedChoiceError("no_owner_left")
            except SharedChoiceError as exc:
                raise shared_choice_http_error(exc) from None
            successor = next((m for m in memberships if m.user_id == req.new_owner_user_id), None)

            # Lock the subject even for copy/everything paths; pending people read as gone.
            self_member = (
                await session.execute(
                    select(FamilyMember)
                    .where(
                        FamilyMember.family_id == family_id, FamilyMember.user_id == current.user.id
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if self_member is None and req.take_copy:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY, {"code": "nothing_to_copy"}
                )
            if prepared is not None:
                await validate_move_out_source(session, family_id, prepared)

            actor_id = str(current.user.id)
            needs_personal_unit = not await session.scalar(
                select(Membership.id)
                .where(Membership.user_id == current.user.id, Membership.family_id != family_id)
                .limit(1)
            )
            copy_family_id = None
            recovery_code = None
            target_user_id = self_member.user_id if self_member is not None else None
            if not active_successor and req.new_owner_user_id is None:
                await auto_promote_owner(
                    session,
                    memberships,
                    current.user.id,
                    actor_id=actor_id,
                    reason="auto-promoted on owner leave",
                )
            # cut_person promotes for a purge without a copy. Other paths must do it here,
            # before move_out_member's last-owner guard or a plain login detach.
            if successor is not None and (
                req.take_copy or req.stays == "everything" or self_member is None
            ):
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
            if req.take_copy and self_member is not None:
                try:
                    outcome = await move_out_member(
                        session,
                        family_id=family_id,
                        member_id=self_member.id,
                        principal=current.principal,
                        actor_id=actor_id,
                        dispatcher=dispatcher,
                        create_connection=False,
                        retention="full_copy",
                        prepared=cast(PreparedMoveOut, prepared),
                        # A prior person cut must not trap the login in the family.
                        allow_pending_person=True,
                        allow_ownerless=not active_successor and req.new_owner_user_id is None,
                    )
                except MoveOutError as exc:
                    raise HTTPException(exc.status_code, exc.detail) from exc
                copy_family_id = outcome.new_family_id
                recovery_code = outcome.recovery_phrase

            request_id = None
            # Everything keeps only the in-app notice; cut_person queues email
            # when data is removed.
            if self_member is None or (
                req.stays == "everything" and self_member.erasure_requested_at is None
            ):
                if not req.take_copy:
                    await detach_login(
                        session,
                        family_id,
                        current.user.id,
                        actor_id=actor_id,
                        reason="orphan",
                        reprovision=True,
                    )
            else:
                try:
                    erasure = await cut_person(
                        session,
                        family_id,
                        user_id=current.user.id,
                        member_id=self_member.id,
                        target_user_id=target_user_id,
                        stays=req.stays,
                        new_owner_user_id=None
                        if req.take_copy or req.stays == "everything"
                        else req.new_owner_user_id,
                        via="self",
                        actor_id=actor_id,
                        detach=not req.take_copy,
                    )
                except SharedChoiceError as exc:
                    raise shared_choice_http_error(exc) from None
                except LookupError as exc:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "person not found") from exc
                request_id = erasure.id if erasure is not None else None

            reason = f"stays={req.stays} copy={req.take_copy}"
            if not await session.scalar(
                select(Membership.id)
                .where(
                    Membership.family_id == family_id,
                    Membership.role == Role.owner,
                    ~pending_login_erasure(Membership.user_id),
                )
                .limit(1)
            ):
                reason += f";ownerless_families={family_id}"
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=actor_id,
                action=AuditAction.family_leave,
                family_id=family_id,
                resource=str(self_member.id) if self_member is not None else None,
                reason=reason,
            )
            if self_member is not None and req.stays != "nothing":
                session.add(
                    Notification(
                        family_id=family_id,
                        kind="moved_out",
                        member_id=self_member.id,
                        due_on=datetime.now(UTC).date(),
                    )
                )
            new_family_id = None
            if needs_personal_unit and copy_family_id is None:
                new_family_id = await session.scalar(
                    select(Membership.family_id).where(Membership.user_id == current.user.id)
                )
            trees = await tree_families(session, family_id)
            recipients = await share_recipients(session, family_id)
            await session.commit()
            await auth_links.invalidate_changed_auth_links(redis, current.user, link_epoch)
            if prepared is not None:
                await dispatch_move_out_scans(session, prepared, dispatcher)
            await wake_erasure_safely(dispatcher)
            await publish_change(redis, family_id, "notifications")
            await publish_each(redis, trees, *GOING)
            await publish_each(redis, recipients, "shares")
            return LeaveFamilyOut(
                request_id=request_id,
                copy_family_id=copy_family_id,
                recovery_code=recovery_code,
                new_family_id=new_family_id,
            )

    except MembershipChangedError:
        raise HTTPException(409, "Your family access changed. Please try again.") from None
    except MoveOutError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
