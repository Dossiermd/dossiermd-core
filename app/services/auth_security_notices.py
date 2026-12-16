"""Durable account security-notice intent and its family-bell projection.

Two phases, never one transaction:

1. ``enqueue_security_notice`` runs inside the authority transaction (reuse revocation,
   factor replacement). It inserts one account row keyed by a fixed event key and only
   flushes, so the notice commits or rolls back with the change it reports. The row has
   no family foreign key, so this never waits on family erasure while the account,
   device and session locks are held.
2. ``project_security_notice`` runs later in its own transaction, holding no account,
   device or session lock. It resolves the target family person, locks that target
   first, then the account (KEY SHARE), then takes the notice row with SKIP LOCKED (never
   holding a notice lock while waiting for a family or a login deletion), inserts the
   user-scoped bell row once and marks the notice delivered in the same transaction. A
   missing target leaves the notice pending for the next run, and the cron's batch
   skips it; a crash before commit leaves it retryable.

``deliver_security_notices`` is the minute cron (app/worker/main.py). Mail and realtime
hints follow delivery best-effort and can never undo a notice or the access cut.
"""

from __future__ import annotations

import contextlib
import datetime
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth_security_notice import SECURITY_NOTICE_KINDS, AuthSecurityNotice
from app.models.family import Family, FamilyMember, Membership
from app.models.schedule import Notification
from app.models.user import User

logger = logging.getLogger("dossiermd.security_notices")

# Notification.kind is String(20); the bell kinds stay short and fixed.
BELL_KINDS: dict[str, str] = {
    "session_reuse": "session_reuse",
    "twofa_enable": "twofa_enable",
    "twofa_disable": "twofa_disable",
    "twofa_recovery_reissue": "twofa_reissue",
}

# Fixed copy. Clients render their own twins (authMessages); mail uses these.
NOTICE_COPY: dict[str, tuple[str, str]] = {
    "session_reuse": (
        "A DossierMD session was signed out",
        "We signed out this session because its sign-in credential was used again. "
        "Sign in again and review Settings → Security if this wasn't you.",
    ),
    "twofa_enable": (
        "Two-factor authentication turned on",
        "Two-factor authentication was turned on for your DossierMD account. If this "
        "wasn't you, change your password and review your signed-in devices.",
    ),
    "twofa_disable": (
        "Two-factor authentication turned off",
        "Two-factor authentication was turned off for your DossierMD account. If this "
        "wasn't you, change your password and review your signed-in devices.",
    ),
    "twofa_recovery_reissue": (
        "New recovery codes created",
        "New recovery codes were created for your DossierMD account. All earlier recovery "
        "codes were replaced. If this wasn't you, change your password and review your "
        "signed-in devices.",
    ),
}


def reuse_event_key(session_id: uuid.UUID) -> str:
    """One reuse notice per session chain, for opaque and legacy reuse alike."""
    return f"refresh_reuse:{session_id}"


def factor_event_key(kind: str, user_id: uuid.UUID, token_version: int) -> str:
    if kind not in ("twofa_enable", "twofa_disable", "twofa_recovery_reissue"):
        raise ValueError("not a factor notice kind")
    if type(token_version) is not int or token_version < 0:
        raise ValueError("factor notice needs the new account version")
    return f"{kind}:{user_id}:{token_version}"


async def enqueue_security_notice(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID | None,
    kind: str,
    event_key: str,
    now: datetime.datetime,
) -> uuid.UUID:
    """Flush-only and idempotent by event key; the caller commits with its mutation."""
    if kind not in SECURITY_NOTICE_KINDS:
        raise ValueError("unknown security notice kind")
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    with session.no_autoflush:
        notice_id = (
            await session.execute(
                insert(AuthSecurityNotice)
                .values(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    session_id=session_id,
                    event_key=event_key,
                    kind=kind,
                    created_at=now,
                )
                .on_conflict_do_nothing(index_elements=["event_key"])
                .returning(AuthSecurityNotice.id)
            )
        ).scalar_one_or_none()
        if notice_id is None:
            notice_id = (
                await session.execute(
                    select(AuthSecurityNotice.id).where(AuthSecurityNotice.event_key == event_key)
                )
            ).scalar_one()
    return notice_id


@dataclass(frozen=True)
class DeliveredNotice:
    notice_id: uuid.UUID
    user_id: uuid.UUID
    family_id: uuid.UUID
    kind: str


class NoticeTargetUnavailable(Exception):
    """No live self person to hang the bell row on; the notice stays pending."""


def _self_people(user_id: Any) -> Any:
    """The account's live self people inside a family it belongs to: the bell targets."""
    return (
        select(FamilyMember.family_id, FamilyMember.id)
        .join(Membership, Membership.family_id == FamilyMember.family_id)
        .where(
            Membership.user_id == user_id,
            FamilyMember.user_id == user_id,
            FamilyMember.is_self.is_(True),
        )
    )


async def _target(session: AsyncSession, user_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID] | None:
    row = (
        await session.execute(_self_people(user_id).order_by(FamilyMember.id).limit(1))
    ).one_or_none()
    return (row[0], row[1]) if row is not None else None


async def project_security_notice(
    session: AsyncSession, notice_id: uuid.UUID, *, now: datetime.datetime
) -> DeliveredNotice | None:
    """Project one pending notice; flush only, caller commits.

    Returns None when the notice is already delivered or another projector holds it.
    Raises NoticeTargetUnavailable when no target exists, leaving it pending.
    """
    with session.no_autoflush:
        hint = (
            await session.execute(
                select(AuthSecurityNotice.user_id, AuthSecurityNotice.delivered_at).where(
                    AuthSecurityNotice.id == notice_id
                )
            )
        ).one_or_none()
        if hint is None or hint.delivered_at is not None:
            return None
        target = await _target(session, hint.user_id)
        if target is None:
            raise NoticeTargetUnavailable
        family_id, member_id = target
        # Target first: a family erasure holding the family row makes this wait here,
        # while this transaction holds nothing else.
        family = (
            await session.execute(
                select(Family.id).where(Family.id == family_id).with_for_update(key_share=True)
            )
        ).scalar_one_or_none()
        member = (
            await session.execute(
                select(FamilyMember)
                .where(FamilyMember.id == member_id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if (
            family is None
            or member is None
            or member.family_id != family_id
            or member.user_id != hint.user_id
            or not member.is_self
        ):
            raise NoticeTargetUnavailable
        # The account too, BEFORE the notice: a login deletion takes the users row and its
        # cascade then needs this notice. Taking the bell insert's FK KEY SHARE on users
        # only after the notice lock would deadlock against it; this order serializes.
        owner = (
            await session.execute(
                select(User.id).where(User.id == hint.user_id).with_for_update(key_share=True)
            )
        ).scalar_one_or_none()
        if owner is None:
            raise NoticeTargetUnavailable
        notice = (
            await session.execute(
                select(AuthSecurityNotice)
                .where(AuthSecurityNotice.id == notice_id)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if notice is None or notice.delivered_at is not None:
            return None
        membership = (
            await session.execute(
                select(Membership.id).where(
                    Membership.user_id == notice.user_id, Membership.family_id == family_id
                )
            )
        ).scalar_one_or_none()
        if membership is None or notice.user_id != hint.user_id:
            raise NoticeTargetUnavailable
        kind = BELL_KINDS[notice.kind]
        existing = (
            await session.execute(
                select(Notification.id).where(
                    Notification.user_id == notice.user_id,
                    Notification.kind == kind,
                    Notification.source_record_id == notice.id,
                )
            )
        ).first()
        if existing is None:
            session.add(
                Notification(
                    family_id=family_id,
                    member_id=member_id,
                    user_id=notice.user_id,
                    kind=kind,
                    source_record_id=notice.id,
                    due_on=now.date(),
                )
            )
        notice.delivered_at = now
        await session.flush()
        return DeliveredNotice(notice.id, notice.user_id, family_id, notice.kind)


async def pending_notice_id(session: AsyncSession, event_key: str) -> uuid.UUID | None:
    return (
        await session.execute(
            select(AuthSecurityNotice.id).where(
                AuthSecurityNotice.event_key == event_key,
                AuthSecurityNotice.delivered_at.is_(None),
            )
        )
    ).scalar_one_or_none()


async def notice_delivered_mail(session: AsyncSession, notice_id: uuid.UUID) -> None:
    """Post-commit, best-effort: one budgeted mail per delivered notice, deduplicated by id.

    Never awaited on a request path: the send is spawned, and its failure leaves the
    delivered notice and the committed access cut untouched.
    """
    from app.services.email import MailIntent, send_email, spawn_email

    row = (
        await session.execute(
            select(AuthSecurityNotice.kind, AuthSecurityNotice.delivered_at, User.id, User.email)
            .join(User, User.id == AuthSecurityNotice.user_id)
            .where(AuthSecurityNotice.id == notice_id)
        )
    ).one_or_none()
    await session.rollback()
    if row is None or row.delivered_at is None:
        return
    subject, text = NOTICE_COPY[row.kind]
    spawn_email(
        send_email(
            MailIntent("security", row.email, f"security-notice:{notice_id}", row.id, None),
            subject=subject,
            text=text,
        ),
        label=f"security notice {row.kind}",
    )


async def after_notice_delivered(
    session: AsyncSession, delivered: DeliveredNotice, *, redis: Any = None
) -> None:
    """Post-commit, best-effort: a realtime hint and the notice's mail."""
    from app.realtime import publish_change

    if redis is not None:
        with contextlib.suppress(Exception):  # realtime is advisory
            await publish_change(redis, delivered.family_id, "notifications")
    await notice_delivered_mail(session, delivered.notice_id)


async def deliver_security_notices(
    session_factory: Callable[[], Any], *, limit: int = 100, redis: Any = None
) -> int:
    """Project up to ``limit`` pending notices, one transaction each; return deliveries."""
    if limit <= 0:
        raise ValueError("delivery limit must be positive")
    async with session_factory() as session:
        # Only notices that have a live target: an undeliverable one (no self person yet)
        # stays pending without occupying the batch, so it never starves newer notices.
        candidates = list(
            (
                await session.execute(
                    select(AuthSecurityNotice.id)
                    .where(
                        AuthSecurityNotice.delivered_at.is_(None),
                        _self_people(AuthSecurityNotice.user_id).exists(),
                    )
                    .order_by(AuthSecurityNotice.created_at, AuthSecurityNotice.id)
                    .limit(limit)
                )
            ).scalars()
        )
        await session.rollback()
    delivered_count = 0
    for notice_id in candidates:
        async with session_factory() as session:
            try:
                delivered = await project_security_notice(
                    session, notice_id, now=datetime.datetime.now(tz=datetime.UTC)
                )
                if delivered is None:
                    await session.rollback()
                    continue
                await session.commit()
            except NoticeTargetUnavailable:
                await session.rollback()
                continue
            except (DBAPIError, PoolTimeoutError, OSError, TimeoutError) as exc:
                # The notice stays pending; the next minute's run retries it.
                logger.warning("security notice delivery deferred error=%s", type(exc).__name__)
                with contextlib.suppress(Exception):
                    await session.rollback()
                continue
            delivered_count += 1
            with contextlib.suppress(Exception):  # advisory; never undoes delivery
                await after_notice_delivered(session, delivered, redis=redis)
    return delivered_count
