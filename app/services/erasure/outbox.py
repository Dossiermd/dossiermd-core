"""Durable erasure side effects: blobs, extension effects, notices and the
ledger.

Written in the same transaction as the cut that makes them due; executed by the worker
with exponential backoff. Rows stop retrying after STUCK_AFTER_ATTEMPTS failures.
"""

from __future__ import annotations

import datetime
import logging
import uuid
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

import app.db as _db
from app.extensions import erasure_side_effect_handler
from app.models.erasure import SIDE_EFFECT_KINDS, ErasureRequest, ErasureSideEffect
from app.models.user import User
from app.services.blobstore import blob_store_for
from app.services.email import MailIntent, email_delivery_configured, send_email

logger = logging.getLogger("dossiermd.erasure.outbox")

STUCK_AFTER_ATTEMPTS = 12


class _NoticeDeferred(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("mail deferred")
        self.retry_after = max(1, retry_after)


class _NoticeUncertain(Exception):
    pass


# Non-PHI by construction: no family name, no person name, no reason text.
NOTICE_TEMPLATES: dict[str, tuple[str, str]] = {
    "family_erased": (
        "A family you belonged to on DossierMD was deleted",
        "A family you were a member of was deleted by its owner. We've set you up with a "
        "fresh, empty account of your own so you're never without one — sign in any time "
        "to continue. Then make a recovery phrase for it in Settings → Security: without one you "
        "could lose what you add if you forget your password.",
    ),
    "member_left": (
        "Someone left your family on DossierMD",
        "A member left your family on DossierMD. Their choice determines what stays.",
    ),
    "account_deleted": (
        "Your DossierMD account has been deleted",
        "Your account and the data you asked us to delete have been removed. Copies you "
        "downloaded, and emails already sent, aren't affected.",
    ),
}


def backoff(attempts: int) -> datetime.timedelta:
    return datetime.timedelta(minutes=min(60, 2 ** max(0, attempts - 1)))


def _error(exc: BaseException) -> str:
    # Exception text can carry a path, an address or an SMTP reply.
    return f"{type(exc).__name__}: side effect failed"[:200]


async def enqueue_side_effect(
    session: AsyncSession, request_id: uuid.UUID, kind: str, payload: dict[str, Any]
) -> ErasureSideEffect:
    if kind not in SIDE_EFFECT_KINDS and erasure_side_effect_handler(kind) is None:
        raise ValueError(f"unknown side effect {kind!r}")
    effect = ErasureSideEffect(
        request_id=request_id,
        kind=kind,
        payload=payload,
        next_attempt_at=datetime.datetime.now(datetime.UTC),
    )
    session.add(effect)
    await session.flush()
    return effect


async def _run_one(session: AsyncSession, effect: ErasureSideEffect) -> None:
    kind, payload = effect.kind, effect.payload or {}
    if kind == "blob_delete":
        await blob_store_for(str(payload["backend"])).delete(str(payload["ref"]))
    elif kind == "notice":
        if not email_delivery_configured():
            return
        user = await session.get(User, uuid.UUID(str(payload["user_id"])))
        if user is not None and user.email:
            subject, text = NOTICE_TEMPLATES[str(payload["template"])]
            outcome = await send_email(
                MailIntent("ordinary", user.email, str(effect.id), user.id, None),
                subject=subject,
                text=text,
            )
            if outcome == "uncertain":
                raise _NoticeUncertain()
            if outcome == "suppressed" or outcome.retry_after:
                raise _NoticeDeferred(outcome.retry_after)
            if outcome != "sent":
                raise RuntimeError("erasure notice unavailable")
    elif kind == "ledger_mirror":
        from app.services.erasure.ledger import ledger_entry, write_mirror

        req = await session.get(ErasureRequest, effect.request_id)
        if req is not None:
            # The index append commits with this effect's completion.
            await write_mirror(ledger_entry(req), session=session)
    elif kind == "hsm_purge":
        from app.services.recovery_hsm_client import get_recovery_hsm_client

        if "family_id" in payload:
            # Family erasure: that family's wrapped bundle leaves every recovery hold.
            await get_recovery_hsm_client().purge_family_holds(str(payload["family_id"]))
        elif "user_id" in payload:
            await get_recovery_hsm_client().purge_user_holds(str(payload["user_id"]))
        else:
            # A shape no writer produces: retrying can never succeed, so complete it.
            logger.warning("erasure side effect %s (hsm_purge) has an unknown payload", effect.id)
    else:
        # A kind an extension handles. With no handler loaded the effect fails and is
        # retried, then shows as stuck: an obligation is never dropped.
        handler = erasure_side_effect_handler(kind)
        if handler is None:
            # The alert: the extension that owns this kind is not loaded.
            logger.error("no handler is loaded for the erasure side effect kind %s", kind)
            raise RuntimeError(f"no handler is loaded for the side effect {kind!r}")
        await handler(payload)


def due_side_effects(now: datetime.datetime) -> ColumnElement[bool]:
    return and_(
        ErasureSideEffect.completed_at.is_(None),
        ErasureSideEffect.attempts < STUCK_AFTER_ATTEMPTS,
        ErasureSideEffect.next_attempt_at <= now,
    )


async def run_due_side_effects(*, now: datetime.datetime | None = None, limit: int = 100) -> int:
    """Run due, unfinished, not-stuck side effects once; return how many completed.

    Uses ``app.db.SessionLocal`` through the module because tests rebind it.
    """

    def clock() -> datetime.datetime:
        return now if now is not None else datetime.datetime.now(datetime.UTC)

    scan_at = clock()
    async with _db.SessionLocal() as session:
        ids = list(
            (
                await session.execute(
                    select(ErasureSideEffect.id)
                    .where(due_side_effects(scan_at))
                    .order_by(ErasureSideEffect.next_attempt_at)
                    .limit(limit)
                )
            ).scalars()
        )
    done = 0
    for effect_id in ids:
        async with _db.SessionLocal() as session:
            claim_at = clock()
            effect = (
                await session.execute(
                    select(ErasureSideEffect)
                    .where(
                        ErasureSideEffect.id == effect_id,
                        due_side_effects(claim_at),
                    )
                    .with_for_update(skip_locked=True)
                )
            ).scalar_one_or_none()
            if effect is None:
                continue
            try:
                await _run_one(session, effect)
            except _NoticeUncertain:
                effect.attempts = STUCK_AFTER_ATTEMPTS
                effect.last_error = "Email delivery unconfirmed"
            except _NoticeDeferred as exc:
                # Admission spent no transport attempt; a long daily wait must not
                # exhaust the failure ceiling before the allowance opens again.
                effect.last_error = _error(exc)
                effect.next_attempt_at = clock() + datetime.timedelta(seconds=exc.retry_after)
            except Exception as exc:  # noqa: BLE001 — recorded, retried
                effect.attempts += 1
                effect.last_error = _error(exc)
                effect.next_attempt_at = clock() + backoff(effect.attempts)
                logger.warning(
                    "erasure side effect %s (%s) failed, attempt %d",
                    effect.id,
                    effect.kind,
                    effect.attempts,
                )
            else:
                effect.completed_at = clock()
                effect.last_error = None
                done += 1
            await session.commit()
    return done
