"""The off-database erasure ledger: one JSON object per accepted request,
written outside Postgres so a database restored from an older backup can be told what it
must re-erase. Holds only opaque ids, a timestamp and the recorded person retention
choice; never names, emails or health content.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import logging
import uuid
from typing import Any

from sqlalchemy import func, inspect, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

import app.db as _db
from app.config import get_settings
from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.user import User
from app.services.blobstore import BlobStore, FsBlobStore, get_blob_store

LEDGER_PREFIX = "erasure-ledger/"
# Each person choice keeps a subset of what the previous one keeps.
_STAYS_STRENGTH = {"everything": 0, "placeholder_hereditary": 1, "placeholder": 2, "nothing": 3}
logger = logging.getLogger("dossiermd.erasure.ledger")


def _s(value: Any) -> str | None:
    return None if value is None else str(value)


def ledger_entry(req: ErasureRequest) -> dict[str, Any]:
    entry = {
        "request_id": str(req.id),
        "scope": req.scope,
        "target_family_id": _s(req.target_family_id),
        "target_member_id": _s(req.target_member_id),
        "target_user_id": _s(req.target_user_id),
        "accepted_at": req.accepted_at.isoformat(),
    }
    if req.scope == "person" and "stays" in req.options:
        entry["stays"] = req.options["stays"]
    return entry


def ledger_store() -> BlobStore:
    if get_settings().blob_backend in ("fs", "s3"):
        return get_blob_store()
    return FsBlobStore(get_settings().erasure_ledger_dir)


async def write_mirror(entry: dict[str, Any], *, session: AsyncSession | None = None) -> None:
    """The legacy one-object mirror (unchanged) plus the append-only index.

    The outbox passes its session, so the index cache and checkpoint commit with the
    effect's completion; offline callers get one short session of their own.
    """
    from app.services.erasure.ledger_index import append_index_entry

    data = json.dumps(entry, sort_keys=True).encode()
    await ledger_store().put(f"{LEDGER_PREFIX}{entry['request_id']}.json", data)
    if session is not None:
        await append_index_entry(session, entry)
        return
    async with _db.SessionLocal() as own:
        await append_index_entry(own, entry)
        await own.commit()


async def read_mirror() -> list[dict[str, Any]]:
    """Offline/legacy maintenance only: lists and reads every legacy object serially.
    No production startup, worker, restore or replay path calls this."""
    store = ledger_store()
    out: list[dict[str, Any]] = []
    refs = await store.list_refs(LEDGER_PREFIX)
    for ref in refs:
        # Filesystem atomic writes may leave unfinished .json.tmp files.
        if ref.endswith(".json"):
            out.append(json.loads(await store.get(ref)))
    return out


async def missing_from_db(session: AsyncSession) -> list[dict[str, Any]]:
    """Offline/legacy maintenance only (materialises the whole legacy mirror); production
    paths use ``ledger_index.iter_missing_history``."""
    entries = await read_mirror()
    if not entries:
        return []
    known = {str(i) for i in (await session.execute(select(ErasureRequest.id))).scalars()}
    return [e for e in entries if e["request_id"] not in known]


@dataclasses.dataclass
class ReapplySummary:
    inserted: int
    families: int
    persons: int
    logins: int
    # Retained for CLI summary compatibility; all three scopes are handled.
    unhandled: int = 0
    ownerless_families: list[uuid.UUID] = dataclasses.field(default_factory=list)


RESTORE_INCOMPLETE_STARTUP = "restore replay is incomplete; run reapply-erasures before serving"
LEDGER_INCOMPLETE_STARTUP = (
    "erasure history is not verified complete; serving stays closed until the worker or "
    "`python -m app.cli reapply-erasures` finishes recovery"
)


async def startup_guard(*, production: bool) -> None:
    """API startup: one bounded verification pass of the indexed ledger.

    Missing history (the walk stopped at ``missing``) or history that is incomplete or
    inconsistent (:class:`LedgerHistoryIncomplete`) commits the ledger verification fence
    (a pending sentinel generation) and refuses startup in EVERY environment. A store that
    is unavailable or fails the conditional-write self-test, or a pass that merely ran out
    of budget, refuses startup WITHOUT a fence: a transient outage leaves nothing durable
    behind, and the worker keeps verifying. Unfinished reapply requests (history present,
    the engine still working) refuse in production and warn elsewhere, as before. An
    unfinished restore generation refuses before any ledger read.
    """
    from app.services.erasure.restore import RestoreGateBusyError, RestoreReplayPendingError

    try:
        await _startup_ledger_guard(production=production)
    except (RestoreReplayPendingError, RestoreGateBusyError):
        raise RuntimeError(RESTORE_INCOMPLETE_STARTUP) from None


async def startup_ledger_verdict(session_factory: Any = None, *, settle: bool = False) -> str:
    """``complete`` | ``fence`` (history missing/incomplete: fence and replay) |
    ``refuse`` (unavailable store, failed conditional-write probe or budget exhaustion:
    refuse without a durable fence). ``settle`` drives fresh-budget passes (the worker)."""
    from app.services.erasure.ledger_index import (
        LedgerHistoryIncomplete,
        LedgerIndexUnavailable,
        run_ledger_verification_pass,
        verify_until_settled,
    )
    from app.services.erasure.ledger_index_store import ledger_index_store

    factory = session_factory if session_factory is not None else _db.SessionLocal
    try:
        await ledger_index_store().probe_conditional_writes()
        if settle:
            progress = await verify_until_settled(session_factory=factory)
        else:
            progress = await run_ledger_verification_pass(factory)
    except LedgerHistoryIncomplete:
        logger.warning("erasure ledger verification refused (LedgerHistoryIncomplete)")
        return "fence"
    except LedgerIndexUnavailable:
        logger.warning("erasure ledger verification refused (LedgerIndexUnavailable)")
        return "refuse"
    if progress.complete:
        return "complete"
    if progress.phase == "missing":
        return "fence"
    logger.warning("erasure ledger verification incomplete (budget)")
    return "refuse"


async def _startup_ledger_guard(*, production: bool) -> None:
    from app.services.erasure.restore import mark_ledger_verification_pending

    async with _db.SessionLocal() as session:
        unfinished = (
            await session.execute(
                select(func.count())
                .select_from(ErasureRequest)
                .where(
                    ErasureRequest.requested_via == "reapply",
                    ErasureRequest.status != "completed",
                )
            )
        ).scalar_one()
    verdict = await startup_ledger_verdict(_db.SessionLocal)
    if verdict == "fence":
        await mark_ledger_verification_pending()
    if verdict != "complete":
        raise RuntimeError(LEDGER_INCOMPLETE_STARTUP)
    if unfinished:
        message = (
            f"{unfinished} unfinished reapply requests. Run `python -m app.cli "
            "reapply-erasures` before serving."
        )
        if production:
            raise RuntimeError(message)
        logger.warning(message)


# Fresh-budget verification rounds one reapply call may drive (each pass is bounded).
REAPPLY_ROUNDS = 256


async def reapply_erasures(*, restored_family_id: uuid.UUID | None = None) -> ReapplySummary:
    """Restore missing erasure history, then re-cut restored targets through the shared core."""
    from app.services.erasure.engine import _due, _open_non_reapply, run_due_erasures
    from app.services.erasure.guard import pending_login_erasure

    summary = ReapplySummary(0, 0, 0, 0)
    async with _db.SessionLocal() as session:
        requests: list[ErasureRequest] = []
        if restored_family_id is not None:
            requests = list(
                await session.scalars(
                    select(ErasureRequest).where(
                        ErasureRequest.scope == "person",
                        ErasureRequest.target_family_id == restored_family_id,
                    )
                )
            )
        now = datetime.datetime.now(datetime.UTC)
        stuck = await session.scalars(
            select(ErasureRequest).where(
                ErasureRequest.requested_via == "reapply", ErasureRequest.status == "stuck"
            )
        )
        for req in stuck:
            req.status, req.attempts, req.next_attempt_at = "retrying", 0, now
            if req.scope == "family":
                summary.families += 1
            elif req.scope == "person":
                summary.persons += 1
            elif req.scope == "login":
                summary.logins += 1
        await session.commit()
        # Replay targets are snapshots; a lock-set retry rolls back and expires
        # attached rows, while these ids/options must survive the restart.
        for req in requests:
            if inspect(req).persistent:
                session.expunge(req)
        await _replay_targets(session, requests, {}, summary)
    # Missing history comes from the verified index in bounded batches: each
    # round is one fresh-budget pass; a pass that stops at absent history hands that
    # window's missing entries to the shared replay below, then the walk continues.
    from app.services.erasure.ledger_index import (
        VerificationBudget,
        iter_missing_history,
        run_ledger_verification_pass,
    )

    for _ in range(REAPPLY_ROUNDS):
        progress = await run_ledger_verification_pass(_db.SessionLocal)
        if progress.complete:
            break
        if progress.phase != "missing":
            continue
        entries: list[dict[str, Any]] = []
        async with _db.SessionLocal() as session:
            async for batch in iter_missing_history(session, budget=VerificationBudget()):
                entries.extend(batch)
        async with _db.SessionLocal() as session:
            histories: dict[
                tuple[str, uuid.UUID | None, uuid.UUID | None, uuid.UUID | None, str | None],
                list[ErasureRequest],
            ] = {}
            missing_requests: list[ErasureRequest] = []
            for entry in entries:
                history = _history_request(entry)
                histories.setdefault(_target_key(history), []).append(history)
                missing_requests.append(history)
            await _replay_targets(session, missing_requests, histories, summary)
    while True:
        await run_due_erasures()
        async with _db.SessionLocal() as session:
            # FIFO makes a login wait while its children run. Finish ready reapply
            # parents immediately, preserving the retry clock for failed requests.
            pending_child = aliased(ErasureRequest)
            await session.execute(
                update(ErasureRequest)
                .where(
                    ErasureRequest.scope == "login",
                    ErasureRequest.requested_via == "reapply",
                    ErasureRequest.status == "accepted",
                    ~_open_non_reapply(ErasureRequest),
                    ~select(pending_child.id)
                    .where(
                        pending_child.parent_id == ErasureRequest.id,
                        pending_child.status != "completed",
                    )
                    .exists(),
                )
                .values(next_attempt_at=datetime.datetime.now(datetime.UTC))
            )
            await session.commit()
            due = (
                await session.execute(
                    select(ErasureRequest.id)
                    .where(_due(datetime.datetime.now(datetime.UTC)))
                    .limit(1)
                )
            ).scalar_one_or_none()
        if due is None:
            break
    async with _db.SessionLocal() as session:
        login_ownerless = [
            uuid.UUID(fid)
            for options in await session.scalars(
                select(ErasureRequest.options).where(
                    ErasureRequest.scope == "login", ErasureRequest.requested_via == "reapply"
                )
            )
            for fid in options.get("ownerless_families", [])
        ]
        summary.ownerless_families = list(
            await session.scalars(
                select(Family.id)
                .where(
                    Family.erasure_requested_at.is_(None),
                    or_(
                        Family.id.in_(login_ownerless),
                        Family.id.in_(
                            select(ErasureRequest.target_family_id).where(
                                ErasureRequest.scope == "person",
                                ErasureRequest.requested_via == "reapply",
                            )
                        ),
                    ),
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
    for family_id in summary.ownerless_families:
        logger.warning("Erasure replay left family %s without an owner", family_id)
    return summary


def _target_key(
    req: ErasureRequest,
) -> tuple[str, uuid.UUID | None, uuid.UUID | None, uuid.UUID | None, str | None]:
    return (
        req.scope,
        req.target_family_id,
        req.target_member_id,
        req.target_user_id,
        req.options.get("stays", "nothing") if req.scope == "person" else None,
    )


def _history_request(entry: dict[str, Any]) -> ErasureRequest:
    accepted_at = datetime.datetime.fromisoformat(entry["accepted_at"])
    return ErasureRequest(
        id=uuid.UUID(entry["request_id"]),
        scope=entry["scope"],
        target_family_id=uuid.UUID(entry["target_family_id"])
        if entry["target_family_id"]
        else None,
        target_member_id=uuid.UUID(entry["target_member_id"])
        if entry["target_member_id"]
        else None,
        target_user_id=uuid.UUID(entry["target_user_id"]) if entry["target_user_id"] else None,
        requested_by=None,
        requested_via="reapply",
        status="completed",
        accepted_at=accepted_at,
        completed_at=accepted_at,
        next_attempt_at=accepted_at,
        options={"stays": entry["stays"]} if "stays" in entry else {},
    )


async def _replay_targets(
    session: AsyncSession,
    requests: list[ErasureRequest],
    histories: dict[
        tuple[str, uuid.UUID | None, uuid.UUID | None, uuid.UUID | None, str | None],
        list[ErasureRequest],
    ],
    summary: ReapplySummary,
) -> None:
    """Record missing history with its access cut and re-cut restored targets (shared)."""
    from contextlib import AsyncExitStack

    from app.services.erasure.cut import cut_family, cut_person
    from app.services.erasure.login import erase_login
    from app.services.erasure.preparation import prepare_erasure

    seen = set()
    for req in requests:
        key = _target_key(req)
        if key in seen:
            continue
        seen.add(key)
        history_rows = histories.get(key, [])
        async with AsyncExitStack() as preparation_stack:
            try:
                await preparation_stack.enter_async_context(
                    prepare_erasure(
                        session,
                        family_ids=[req.target_family_id] if req.target_family_id else (),
                        user_id=req.target_user_id if req.scope == "login" else None,
                        closing_login=req.scope == "login",
                    )
                )
            except LookupError:
                # A deleted login still needs its mirrored erasure history.
                pass
            # History is durable only together with its access cut.
            for history in history_rows:
                session.add(history)
            if history_rows:
                await session.flush()
            # Matching recorded reapply work covers history: a login replay may have
            # queued a family child, but different choices/origins do not.
            target_column, target_id = {
                "family": (ErasureRequest.target_family_id, req.target_family_id),
                "person": (ErasureRequest.target_member_id, req.target_member_id),
                "login": (ErasureRequest.target_user_id, req.target_user_id),
            }[req.scope]
            ordinary_open = (
                await session.execute(
                    select(ErasureRequest.options)
                    .where(
                        ErasureRequest.scope == req.scope,
                        ErasureRequest.status != "completed",
                        ErasureRequest.requested_via != "reapply",
                        target_column == target_id,
                    )
                    .limit(1)
                )
            ).first()
            stays = req.options.get("stays", "nothing")
            # A weaker open person request does not cover a stronger recorded erasure:
            # replay it, and the engine runs it after the open request finishes.
            if ordinary_open is not None and (
                req.scope != "person"
                or _STAYS_STRENGTH[(ordinary_open.options or {}).get("stays", "nothing")]
                >= _STAYS_STRENGTH[stays]
            ):
                await session.commit()
                summary.inserted += len(history_rows)
                continue
            open_request = (
                (
                    await session.execute(
                        select(ErasureRequest.id)
                        .where(
                            ErasureRequest.scope == req.scope,
                            ErasureRequest.status != "completed",
                            ErasureRequest.requested_via == "reapply",
                            target_column == target_id,
                            or_(
                                ErasureRequest.scope != "person",
                                ErasureRequest.options["stays"].as_string() == stays,
                            ),
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if target_id is not None
                else None
            )
            if open_request is not None:
                await session.commit()
                summary.inserted += len(history_rows)
                continue
            member, user = None, None
            if req.scope == "person" and req.target_member_id is not None:
                member = await session.get(FamilyMember, req.target_member_id)
            elif req.scope == "login" and req.target_user_id is not None:
                user = await session.get(User, req.target_user_id)
            if req.scope == "family" and req.target_family_id is not None:
                if await session.get(Family, req.target_family_id) is not None:
                    await cut_family(
                        session,
                        req.target_family_id,
                        requested_by=None,
                        via="reapply",
                        actor_id="reapply",
                    )
                    summary.families += 1
            elif req.scope == "person" and member is not None:
                await cut_person(
                    session,
                    member.family_id,
                    member_id=member.id,
                    stays=stays,
                    new_owner_user_id=None,
                    via="reapply",
                    actor_id="reapply",
                    detach=member.user_id == req.target_user_id,
                )
                summary.persons += 1
            elif req.scope == "login" and user is not None:
                parent, _, _ = await erase_login(
                    session,
                    user,
                    via="reapply",
                    actor_id="reapply",
                )
                parent.requested_by = None
                children = (
                    await session.execute(
                        select(ErasureRequest).where(ErasureRequest.parent_id == parent.id)
                    )
                ).scalars()
                for child in children:
                    child.requested_by = None
                summary.logins += 1
            await session.commit()
            summary.inserted += len(history_rows)
