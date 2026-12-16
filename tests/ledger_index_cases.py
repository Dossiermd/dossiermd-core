"""Shared fixtures for the indexed erasure ledger.

Histories are built with fixed ids/acceptance through the real writers (the one-shot
conversion and ``append_index_entry``); fault injection edits real store objects, cache rows
and checkpoint rows. Nothing here replaces a sync/guard/replay result.
"""

from __future__ import annotations

import dataclasses
import datetime
import hashlib
import io
import json
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text

import app.db as _db

BASE = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
STAYS = ("everything", "placeholder_hereditary", "placeholder", "nothing")


def fixed_id(kind: str, ordinal: int) -> uuid.UUID:
    return uuid.UUID(hashlib.sha256(f"{kind}:{ordinal}".encode()).hexdigest()[:32])


def history_request(ordinal: int, *, scope: str | None = None) -> Any:
    """A completed ErasureRequest with fixed ids, cycling scopes and person choices."""
    from app.models.erasure import ErasureRequest

    scope = scope or ("family", "person", "login")[ordinal % 3]
    accepted = BASE + datetime.timedelta(minutes=ordinal)
    options = {"stays": STAYS[ordinal % 4]} if scope == "person" else {}
    return ErasureRequest(
        id=fixed_id("request", ordinal),
        scope=scope,
        target_family_id=fixed_id("family", ordinal) if scope != "login" else None,
        target_member_id=fixed_id("member", ordinal) if scope == "person" else None,
        target_user_id=fixed_id("user", ordinal) if scope != "family" else None,
        requested_via="self",
        status="completed",
        options=options,
        accepted_at=accepted,
        completed_at=accepted,
        next_attempt_at=accepted,
    )


def entry_of(req: Any) -> dict[str, Any]:
    from app.services.erasure.ledger import ledger_entry

    return ledger_entry(req)


@dataclasses.dataclass
class LedgerIndexCase:
    ledger_dir: Path
    requests: list[Any]

    @property
    def store(self) -> Any:
        from app.services.erasure.ledger_index_store import ledger_index_store

        return ledger_index_store()

    def page_path(self, sequence: int) -> Path:
        return self.ledger_dir / "erasure-ledger-index" / "pages" / f"{sequence:020d}.json"

    @property
    def head_path(self) -> Path:
        return self.ledger_dir / "erasure-ledger-index" / "head.json"

    @property
    def identity_path(self) -> Path:
        return self.ledger_dir / "erasure-ledger-index" / "identity.json"

    def legacy_count(self) -> int:
        return len(list((self.ledger_dir / "erasure-ledger").glob("*.json")))

    async def settle(self, **budget: Any) -> Any:
        from app.services.erasure.ledger_index import (
            VerificationBudget,
            run_ledger_verification_pass,
        )

        progress = None
        for _ in range(64):
            progress = await run_ledger_verification_pass(
                _db.SessionLocal, budget=VerificationBudget(**budget)
            )
            if progress.complete or progress.phase == "missing":
                return progress
        return progress

    async def one_pass(self, **budget: Any) -> Any:
        from app.services.erasure.ledger_index import (
            VerificationBudget,
            run_ledger_verification_pass,
        )

        return await run_ledger_verification_pass(
            _db.SessionLocal, budget=VerificationBudget(**budget)
        )

    async def checkpoint(self) -> Any:
        from app.models.erasure import ErasureLedgerCheckpoint

        async with _db.SessionLocal() as session:
            return await session.get(ErasureLedgerCheckpoint, 1)

    async def execute(self, sql: str, **params: Any) -> None:
        async with _db.SessionLocal() as session:
            await session.execute(text(sql), params)
            await session.commit()

    async def delete_request(self, ordinal: int) -> uuid.UUID:
        """A core DELETE outside the ORM, as a careless restore or manual edit would; only
        the database trigger can notice it."""
        from sqlalchemy import delete

        from app.models.erasure import ErasureRequest

        rid = self.requests[ordinal].id
        async with _db.SessionLocal() as session:
            await session.execute(
                delete(ErasureRequest.__table__).where(ErasureRequest.__table__.c.id == rid)
            )
            await session.commit()
        return rid

    async def missing_ids(self) -> set[uuid.UUID]:
        from app.services.erasure.ledger_index import VerificationBudget, iter_missing_history

        out: set[uuid.UUID] = set()
        async with _db.SessionLocal() as session:
            async for batch in iter_missing_history(
                session, budget=VerificationBudget(rows=10**9, clock=lambda: 0.0)
            ):
                out |= {uuid.UUID(e["request_id"]) for e in batch}
        return out


async def make_ledger_index_case(*, ledger_dir: Path, entries: int) -> LedgerIndexCase:
    """``entries`` ErasureRequest rows (+ their legacy mirror objects), converted into the
    index by the real one-shot conversion and verified complete."""
    from app.services.erasure.ledger import LEDGER_PREFIX, ledger_store

    requests = [history_request(i) for i in range(entries)]
    async with _db.SessionLocal() as session:
        for offset in range(0, entries, 500):
            session.add_all(requests[offset : offset + 500])
            await session.flush()
        await session.commit()
    store = ledger_store()
    for req in requests[: min(entries, 25)]:  # some history also lives in legacy objects
        await store.put(f"{LEDGER_PREFIX}{req.id}.json", json.dumps(entry_of(req)).encode())
    case = LedgerIndexCase(ledger_dir=ledger_dir, requests=requests)
    progress = await case.settle(rows=10**9, pages=10**6, canonical_bytes=10**12, clock=lambda: 0.0)
    assert progress is not None and progress.complete
    return case


class ConditionalS3Client:
    """In-memory S3 with conditional PutObject (IfNoneMatch='*' / IfMatch=<etag>) and
    StartAfter/MaxKeys listing; ``calls`` counts operations."""

    def __init__(
        self,
        *,
        conditional: bool = True,
        ignore_conditions: bool = False,
        ignore_if_match: bool = False,
    ) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.conditional = conditional
        # A provider that honours If-None-Match but silently ignores If-Match.
        self.ignore_if_match = ignore_if_match
        # A provider that accepts If-None-Match/If-Match but silently overwrites anyway.
        self.ignore_conditions = ignore_conditions
        self.calls: dict[str, int] = {}

    def _count(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    def put_object(self, Bucket: str, Key: str, Body: bytes, **condition: str) -> dict:  # noqa: N803
        from tests.test_scaling_blobstore import _FakeS3ClientError

        self._count("put")
        if condition and not self.conditional:
            raise _FakeS3ClientError("NotImplemented")
        current = None if self.ignore_conditions else self.objects.get(Key)
        if condition.get("IfNoneMatch") == "*" and current is not None:
            raise _FakeS3ClientError("PreconditionFailed")
        if (
            "IfMatch" in condition
            and not self.ignore_conditions
            and not self.ignore_if_match
            and (current is None or current[1] != condition["IfMatch"])
        ):
            raise _FakeS3ClientError("PreconditionFailed")
        etag = '"' + hashlib.md5(Body + uuid.uuid4().bytes).hexdigest() + '"'  # noqa: S324
        self.objects[Key] = (Body, etag)
        return {"ETag": etag}

    def get_object(self, Bucket: str, Key: str) -> dict:  # noqa: N803
        from tests.test_scaling_blobstore import _FakeS3ClientError

        self._count("get")
        if Key not in self.objects:
            raise _FakeS3ClientError("NoSuchKey")
        body, etag = self.objects[Key]
        return {"Body": io.BytesIO(body), "ETag": etag}

    def delete_object(self, Bucket: str, Key: str) -> None:  # noqa: N803
        self.objects.pop(Key, None)

    def list_objects_v2(self, **kwargs: Any) -> dict:
        self._count("list")
        keys = sorted(k for k in self.objects if k.startswith(kwargs.get("Prefix", "")))
        after = kwargs.get("StartAfter")
        if after is not None:
            keys = [k for k in keys if k > after]
        limit = kwargs.get("MaxKeys", 1000)
        return {
            "Contents": [{"Key": k} for k in keys[:limit]],
            "IsTruncated": len(keys) > limit,
        }


async def reindex_shared_history(session_factory: Any) -> None:
    """Pair a shared test database with the ledger store configured RIGHT NOW: drop the
    database-local index state and rebuild it with the real one-shot conversion.
    For PG-lane tests that switch the ledger's storage (e.g. ``blob_backend``) mid-test."""
    import asyncio
    import shutil
    import threading

    from sqlalchemy import delete

    from app.models.erasure import ErasureLedgerCheckpoint, ErasureLedgerEntry
    from app.services.erasure.ledger_index import run_ledger_verification_pass
    from app.services.erasure.ledger_index_store import (
        INDEX_PREFIX,
        FsLedgerIndexStore,
        LedgerIndexUnavailable,
        ledger_index_store,
    )

    store = ledger_index_store()
    assert isinstance(store, FsLedgerIndexStore), "test pairing expects a filesystem ledger"
    # A store call that outlives its deadline keeps running in its worker thread (asyncio
    # cannot cancel a thread). Track every call so a retry starts only after they all land.
    in_flight: list[threading.Event] = []
    run = store._run

    async def tracked_run(kind: str, fn: Any, timeout: float) -> Any:
        done = threading.Event()
        in_flight.append(done)

        def call() -> Any:
            try:
                return fn()
            finally:
                done.set()

        return await run(kind, call, timeout)

    store._run = tracked_run  # type: ignore[method-assign]

    # Only an index this helper creates is ours to clear; an existing one is adopted.
    index_dir = store._root / INDEX_PREFIX
    owned = not index_dir.exists()

    async def reset() -> None:
        await asyncio.to_thread(lambda: [done.wait() for done in in_flight])
        if owned:
            shutil.rmtree(index_dir, ignore_errors=True)
        async with session_factory() as session:
            await session.execute(delete(ErasureLedgerCheckpoint))
            await session.execute(delete(ErasureLedgerEntry))
            await session.commit()

    await reset()
    # The real pass caps each statement at 250 ms and each store call at 1 s and fails
    # closed (correct in production). A loaded CI runner can exceed them while re-pairing
    # between tests, so this test-only helper retries the whole conversion a bounded number
    # of times. Each retry first waits for the abandoned attempt's store writes to land,
    # then clears the index it created from BOTH the database and the store, so it starts
    # genuinely fresh: an orphaned identity write can no longer "win" against it (a false
    # "concurrent initializer won") and no half-converted chain is adopted. The product
    # path is untouched: every attempt runs the real fail-closed passes, looped exactly as
    # ``verify_until_settled`` does but with this tracked store.
    for attempt in range(3):
        try:
            for _ in range(50):
                progress = await run_ledger_verification_pass(
                    session_factory, store=store, initialize=True
                )
                if progress.complete or progress.phase == "missing":
                    break
            break
        except LedgerIndexUnavailable:
            if attempt == 2:
                raise
            await reset()
    assert progress.complete, "shared erasure history did not verify"
