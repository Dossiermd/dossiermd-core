"""Best-effort feature telemetry: closed dimensions, root-commit outcomes, no PHI.

Nested feature observations are intentionally omitted. The observer neither creates nor
commits a transaction; events die with their actual root transaction, including close().
"""

from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.models.record_explanation import RecordExplanationSource
from app.observability.metrics import METRICS
from app.schemas.record_explanations import ExplanationReason, SourceKind


class Outcome(StrEnum):
    requested = "requested"
    cache_hit = "cache_hit"
    ready = "ready"
    basic = "basic"
    failed = "failed"
    stale = "stale"


class Timing(StrEnum):
    queue_ms = "queue_ms"
    inference_ms = "inference_ms"


_PENDING = "record_explanations.metrics.pending"
_LISTENING = "record_explanations.metrics.listening"


@dataclass
class Pending:
    transaction: SessionTransaction
    counters: Counter[str] = field(default_factory=Counter)
    timings: list[tuple[str, float]] = field(default_factory=list)
    committing: bool = False


def key(name: Outcome | Timing, kind: SourceKind, reason: ExplanationReason | None = None) -> str:
    return (
        f"record_explanations.{name.value}|source_kind={kind.value}"
        + (f"|reason={reason.value}" if reason else "")
        + "|version=v1"
    )


def _before_commit(session: Session) -> None:
    pending = session.info.get(_PENDING)
    if pending and not session.in_nested_transaction():
        pending.committing = pending.transaction is session.get_transaction()


def _after_commit(session: Session) -> None:
    pending = session.info.get(_PENDING)
    if not pending or not pending.committing or session.in_nested_transaction():
        return
    session.info.pop(_PENDING, None)
    try:
        for name, count in pending.counters.items():
            METRICS.incr(name, count)
        for name, value in pending.timings:
            METRICS.observe(name, value)
    except Exception:  # noqa: S110 — best-effort telemetry must not log exception content.
        pass  # Telemetry must never change a committed application outcome.


def _ended(session: Session, transaction: SessionTransaction) -> None:
    pending = session.info.get(_PENDING)
    if pending and pending.transaction is transaction:
        session.info.pop(_PENDING, None)


def _pending(session: AsyncSession) -> Pending | None:
    sync = session.sync_session
    transaction = sync.get_transaction()
    if transaction is None or sync.in_nested_transaction():
        return None
    if not sync.info.get(_LISTENING):
        event.listen(sync, "before_commit", _before_commit)
        event.listen(sync, "after_commit", _after_commit)
        event.listen(sync, "after_transaction_end", _ended)
        sync.info[_LISTENING] = True
    pending = sync.info.get(_PENDING)
    if pending is None or pending.transaction is not transaction:
        pending = Pending(transaction)
        sync.info[_PENDING] = pending
    return pending


def stage(
    session: AsyncSession,
    outcome: Outcome,
    kind: SourceKind,
    reason: ExplanationReason | None = None,
) -> None:
    pending = _pending(session)
    if pending is not None:
        pending.counters[key(outcome, kind, reason)] += 1


def queue_delay(session: AsyncSession, kind: SourceKind, milliseconds: float) -> None:
    pending = _pending(session)
    if pending is not None:
        pending.timings.append((key(Timing.queue_ms, kind), max(0, milliseconds)))


def inference(kind: SourceKind, milliseconds: float) -> None:
    try:
        METRICS.observe(key(Timing.inference_ms, kind), max(0, milliseconds))
    except Exception:  # noqa: S110 — best-effort telemetry must not log exception content.
        pass


async def primary_kind(session: AsyncSession, explanation_id: UUID) -> SourceKind | None:
    value = await session.scalar(
        select(RecordExplanationSource.kind).where(
            RecordExplanationSource.explanation_id == explanation_id,
            RecordExplanationSource.ordinal == 0,
        )
    )
    return SourceKind(value) if value in SourceKind else None


async def transition(
    session: AsyncSession, explanation_id: UUID, outcome: Outcome, reason: str | None = None
) -> None:
    kind = await primary_kind(session, explanation_id)
    if kind is not None:
        stage(
            session,
            outcome,
            kind,
            ExplanationReason(reason) if reason in ExplanationReason else None,
        )
