"""Shared login access cut and completion after its family/person children finish."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import cast

from sqlalchemy import Table, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import MAX_AUDIT_EVIDENCE_IDS, AuditDetails, record_audit
from app.extensions import erasure_participants
from app.models.audit import ActorType, AuditAction
from app.models.erasure import ErasureRequest
from app.models.family import Family, Membership, Role
from app.models.user import User
from app.services.email import MailIntent, email_delivery_configured, send_email
from app.services.erasure import sweep
from app.services.erasure.cut import cut_login
from app.services.erasure.guard import pending_login_erasure
from app.services.erasure.outbox import NOTICE_TEMPLATES
from app.services.erasure.preparation import prepare_erasure
from app.services.family_erase import locked_login_memberships, sole_owner_family_ids
from app.services.inbound_mail.retention import lock_user_inbound_families
from app.services.secops.erasure import scrub_login

logger = logging.getLogger("dossiermd.erasure.login")


class LoginErasurePendingError(ValueError):
    """An ordinary login cut has already been accepted."""


async def erase_login(
    session: AsyncSession,
    user: User,
    *,
    via: str,
    actor_id: str,
    shared: dict[uuid.UUID, tuple[str, uuid.UUID | None]] | None = None,
    reason: str = "scope=login",
    prepare: Callable[[dict[uuid.UUID, list[Membership]]], Awaitable[str]] | None = None,
    eligible: Callable[[User], Awaitable[bool]] | None = None,
) -> tuple[ErasureRequest, int, int]:
    """Lock families first, authenticate self closure, then perform one login access cut."""
    async with prepare_erasure(session, user_id=user.id, closing_login=True):
        user_id = user.id
        await lock_user_inbound_families(session, user_id)
        # The frozen-set helper already holds this login's NO KEY UPDATE lock.
        locked_user = await session.get(User, user_id, populate_existing=True)
        if locked_user is None or (eligible is not None and not await eligible(locked_user)):
            raise LookupError("erasure target not found")
        user = locked_user
        # Replay has its own open-request rules and must keep a distinct reapply request.
        if via != "reapply" and await session.scalar(select(pending_login_erasure(user.id))):
            raise LoginErasurePendingError("erasure already requested")
        sole = set(await sole_owner_family_ids(session, user.id))
        by_family = await locked_login_memberships(session, user.id)
        if prepare is not None:
            await prepare(by_family)
        parent, families, persons = await cut_login(
            session, user, shared=shared or {}, sole_family_ids=sole, via=via, actor_id=actor_id
        )
        ownerless = list(
            await session.scalars(
                select(Family.id)
                .where(
                    Family.id.in_(set(by_family) - sole),
                    Family.erasure_requested_at.is_(None),
                    ~select(Membership.id)
                    .where(
                        Membership.family_id == Family.id,
                        Membership.role == Role.owner,
                        ~pending_login_erasure(Membership.user_id),
                    )
                    .exists(),
                )
                .order_by(Family.id)
            )
        )
        if ownerless:
            ids = [str(fid) for fid in ownerless]
            parent.options = {**parent.options, "ownerless_families": ids}
        # Split UUID evidence across bounded rows sharing the request UUID.
        per_row = MAX_AUDIT_EVIDENCE_IDS - 1
        for start in range(0, max(1, len(ownerless)), per_row):
            await record_audit(
                session,
                actor_type=ActorType.admin if via == "operator" else ActorType.user,
                actor_id=actor_id,
                action=(
                    AuditAction.account_close
                    if via == "self"
                    else AuditAction.admin_erasure
                    if via == "operator"
                    else AuditAction.erasure_accept
                ),
                resource=str(parent.id),
                details=AuditDetails(related_ids=tuple(ownerless[start : start + per_row])),
            )
        return parent, families, persons


async def execute_login(
    session: AsyncSession, req: ErasureRequest, *, checkpoint: sweep.Checkpoint | None = None
) -> bool:
    open_children = (
        await session.execute(
            select(func.count())
            .select_from(ErasureRequest)
            .where(ErasureRequest.parent_id == req.id, ErasureRequest.status != "completed")
        )
    ).scalar_one()
    if open_children:
        return False
    assert req.target_user_id is not None  # noqa: S101 — login request invariant
    from app.services.erasure.outbox import enqueue_side_effect

    counts = dict(req.counts or {})
    users = cast(Table, User.__table__)
    user = await session.get(User, req.target_user_id)
    if user is not None and checkpoint is not None:
        # The rows go with the login. Closing it must not silence a warning that still waits, such
        # as "your email was changed", so each gets its send now. ``checkpoint`` commits first:
        # no transaction may stay open during the send.
        from app.services.email_outbox import send_due_emails

        # Console mail would mix with the JSON that the erase command prints.
        if email_delivery_configured():
            await checkpoint(counts)
            await send_due_emails(user_id=user.id)
        # One table per transaction first, so a long sweep keeps its heartbeat. The pass below
        # repeats it all in the transaction that completes the request, for rows that arrived
        # meanwhile. The login's own row goes only there, because a retry reads it, and so do its
        # API tokens (they have children): an extension's ``on_login_scrub`` reads them.
        await _sweep_login_rows(session, user.id, user.email, counts)
        await checkpoint(counts)
        await sweep.delete_children(
            session,
            users,
            users.c.id == user.id,
            counts,
            request_id=req.id,
            checkpoint=checkpoint,
        )
    await enqueue_side_effect(session, req.id, "hsm_purge", {"user_id": str(req.target_user_id)})
    if user is None:
        await scrub_login(session, user_id=req.target_user_id, email=None)
        return True  # already deleted — idempotent
    await _sweep_login_rows(session, user.id, user.email, counts)
    # All users FKs CASCADE or SET NULL; the shared sweep deletes login-owned children,
    # recording the files of any that carry blobs (the login's retained Inbox mail).
    await sweep.delete_where(session, users, users.c.id == user.id, counts, request_id=req.id)
    req.counts = counts
    await session.flush()
    return True


async def _sweep_login_rows(
    session: AsyncSession, user_id: uuid.UUID, email: str, counts: dict[str, int]
) -> None:
    # Reads the login's tokens, so it runs before they are deleted.
    await scrub_login(session, user_id=user_id, email=email)
    # Login-owned rows of extensions that a SET NULL would otherwise keep.
    for participant in erasure_participants():
        if participant.on_login_sweep is not None:
            await participant.on_login_sweep(session, user_id, counts)


async def send_completion_notice(email: str, request_id: uuid.UUID) -> None:
    """Best effort, once after the login delete commits; the address stays in memory only."""
    if not email_delivery_configured():
        return
    subject, text = NOTICE_TEMPLATES["account_deleted"]
    try:
        await send_email(
            MailIntent("ordinary", email, str(request_id), None, None), subject=subject, text=text
        )
    except Exception:  # noqa: BLE001 — a notice failure never retries the committed delete
        logger.warning("account-deleted notice failed for request %s", request_id)
