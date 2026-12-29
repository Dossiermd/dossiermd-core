"""The off-database audit copy.

Each minute the oldest pending rows become one NDJSON object under S3 Object Lock, so someone
holding the database cannot rewrite what already left it. The first line is
``{"seq":n,"prev":"<sha256 of previous object>","count":k}``; ``prev`` is empty on the first
object. The ``audit_sink_chain`` instance setting holds the last ``seq`` and hash.

Delivery is at-least-once. No SQL transaction is open during the PUT: the batch is read and
released, the object written, then one short transaction clears the flags and advances the
chain. A crash between the PUT and that commit sends the same rows again next minute under a
new object with the same ``seq``; only one of the two is named by the next object's ``prev``.
A consumer dedupes on row ``id``. Only rows written after the sink is enabled are pending;
nothing is backfilled.

Rows carry only the safe fields in ``_FIELDS``: never ``subject_key`` or evidence ids.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import functools
import hashlib
import json
import logging
import secrets
import time
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.config import Settings, get_settings
from app.models.audit import AuditLog
from app.models.instance_setting import InstanceSetting
from app.observability.metrics import METRICS

logger = logging.getLogger("dossiermd.audit_sink")

BATCH_SIZE = 500
MAX_BATCHES_PER_RUN = 10
CHAIN_KEY = "audit_sink_chain"
LOCK_KEY = "audit_sink:lock"
LOCK_SECONDS = 120
# The longest one batch may take: two PUT attempts at the client's 5 s connect and 30 s read
# timeouts, plus the batch read and the commit. A run starts a batch only while this much of its
# lock is left, so the lock cannot expire under it.
BATCH_SECONDS = 80
_clock = time.monotonic
# Release only the lock this run took: after an overrun another run may hold the key.
_RELEASE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
redis.call('DEL', KEYS[1])
return 1
"""
_FIELDS = (
    "id",
    "created_at",
    "actor_type",
    "actor_id",
    "action",
    "family_id",
    "actor_family_id",
    "resource",
    "reason",
    "ip",
    "client",
    "retention_class",
)


@asynccontextmanager
async def single_flight(redis: Any, key: str, seconds: int) -> AsyncIterator[bool]:
    """Yields False when another run holds ``key``. Without a working Redis the run goes ahead:
    a self-hosted worker has none to share, and these minute jobs must not stop in an outage.

    The key holds a random token and is released only while it still holds that token: a run
    that outlived ``seconds`` must not delete the lock a later run has taken since."""
    token = None
    if redis is not None:
        candidate = secrets.token_hex(16)
        try:
            if not await redis.set(key, candidate, nx=True, ex=seconds):
                yield False
                return
            token = candidate
        except Exception as exc:  # noqa: BLE001 - see the docstring
            logger.warning("single flight unavailable: %s", type(exc).__name__)
    try:
        yield True
    finally:
        if token is not None:
            with suppress(Exception):
                await redis.eval(_RELEASE, 1, key, token)


@dataclass(frozen=True)
class _Object:
    key: str
    body: bytes
    sha256: str
    seq: int
    ids: tuple[uuid.UUID, ...]


def pending_rows_statement() -> Select[Any]:
    # A bare column predicate, which the partial index's WHERE sink_pending proves; ordering on
    # created_at alone keeps the scan stoppable however long the backlog is.
    return (
        select(*(getattr(AuditLog, name) for name in _FIELDS))
        .where(AuditLog.sink_pending)
        .order_by(AuditLog.created_at)
        .limit(BATCH_SIZE)
    )


def _value(value: object) -> object:
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return getattr(value, "value", value)


def _build_object(rows: Sequence[Any], *, seq: int, prev: str, now: datetime.datetime) -> _Object:
    lines = [json.dumps({"seq": seq, "prev": prev, "count": len(rows)}, separators=(",", ":"))]
    lines.extend(
        json.dumps(
            {name: _value(getattr(row, name)) for name in _FIELDS},
            separators=(",", ":"),
            sort_keys=True,
        )
        for row in rows
    )
    body = ("\n".join(lines) + "\n").encode("utf-8")
    digest = hashlib.sha256(body).hexdigest()
    return _Object(
        key=f"audit/{now:%Y/%m/%d}/{seq}-{digest}.ndjson",
        body=body,
        sha256=digest,
        seq=seq,
        ids=tuple(row.id for row in rows),
    )


@functools.cache
def _s3_client() -> Any:
    """The blob store's client style, with short timeouts for a one-minute job. Built once per
    process, and off the event loop: loading boto3 and its service model blocks. A failed PUT
    drops it: a client built before its credentials were available never looks for them again."""
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise RuntimeError(
            'DM_AUDIT_SINK_S3_BUCKET requires boto3 — install with pip install "dossiermd[s3]"'
        ) from exc
    settings = get_settings()
    secret = settings.audit_sink_s3_secret_key
    # Its own session: the default one, which the blob store uses, is not safe across threads.
    return boto3.session.Session().client(
        "s3",
        endpoint_url=settings.audit_sink_s3_endpoint_url or None,
        region_name=settings.audit_sink_s3_region or None,
        aws_access_key_id=settings.audit_sink_s3_access_key or None,
        aws_secret_access_key=secret.get_secret_value() if secret else None,
        config=Config(connect_timeout=5, read_timeout=30, retries={"max_attempts": 2}),
    )


async def _put(client: Any, stored: _Object, settings: Settings, now: datetime.datetime) -> None:
    # Object Lock PUTs need an integrity header; every S3 implementation takes MD5.
    md5 = hashlib.md5(stored.body, usedforsecurity=False).digest()
    await asyncio.to_thread(
        client.put_object,
        Bucket=settings.audit_sink_s3_bucket,
        Key=stored.key,
        Body=stored.body,
        ContentType="application/x-ndjson",
        ContentMD5=base64.b64encode(md5).decode("ascii"),
        ObjectLockMode="COMPLIANCE",
        ObjectLockRetainUntilDate=now
        + datetime.timedelta(days=settings.audit_sink_object_lock_days),
    )


async def _advance(session: AsyncSession, stored: _Object) -> bool:
    """One short transaction: chain row, then audit rows in id order, as the prune locks them.
    False when another run moved the chain first; its object stands and these rows stay pending."""
    insert: Any = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    await session.execute(
        insert(InstanceSetting)
        .values(key=CHAIN_KEY, value={"seq": 0, "sha256": ""}, updated_by="audit-sink")
        .on_conflict_do_nothing(index_elements=[InstanceSetting.key])
    )
    chain = (
        await session.execute(
            select(InstanceSetting)
            .where(InstanceSetting.key == CHAIN_KEY)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    if chain.value.get("seq") != stored.seq - 1:
        await session.rollback()
        return False
    rows = (
        await session.execute(
            select(AuditLog)
            .where(AuditLog.id.in_(stored.ids))
            .order_by(AuditLog.id)
            .with_for_update()
        )
    ).scalars()
    for row in rows:
        row.sink_pending = False
        flag_modified(row, "updated_at")  # suppress Timestamps.onupdate: history stays as written
    chain.value = {"seq": stored.seq, "sha256": stored.sha256}
    await session.commit()
    return True


async def flush_audit_sink(
    session_factory: Callable[[], Any],
    redis: Any = None,
    *,
    client: Any = None,
    now: datetime.datetime | None = None,
) -> int:
    """Copy full batches until the queue runs short, up to ``MAX_BATCHES_PER_RUN`` and only while
    ``BATCH_SECONDS`` of the lock is left; returns the rows confirmed. A failed PUT leaves
    everything as it was and ends the run."""
    settings = get_settings()
    if not settings.audit_sink_enabled:
        return 0
    now = now if now is not None else datetime.datetime.now(datetime.UTC)
    copied = 0
    async with single_flight(redis, LOCK_KEY, LOCK_SECONDS) as acquired:
        if not acquired:
            return 0
        started = _clock()
        for _ in range(MAX_BATCHES_PER_RUN):
            if _clock() - started + BATCH_SECONDS > LOCK_SECONDS:
                break
            confirmed = await _copy_batch(session_factory, client, settings, now)
            copied += confirmed
            if confirmed < BATCH_SIZE:
                break
    return copied


async def _copy_batch(
    session_factory: Callable[[], Any],
    client: Any,
    settings: Settings,
    now: datetime.datetime,
) -> int:
    async with session_factory() as session:
        chain = await session.get(InstanceSetting, CHAIN_KEY)
        state = chain.value if chain is not None else {}
        rows = (await session.execute(pending_rows_statement())).all()
    if not rows:
        return 0
    stored = _build_object(
        rows, seq=int(state.get("seq", 0)) + 1, prev=str(state.get("sha256", "")), now=now
    )
    try:
        target = client if client is not None else await asyncio.to_thread(_s3_client)
        await _put(target, stored, settings, now)
    except Exception as exc:  # noqa: BLE001 - the rows stay pending for the next minute
        _s3_client.cache_clear()
        METRICS.incr("audit_sink_failed")
        logger.warning("audit sink put failed: %s", type(exc).__name__)
        return 0
    async with session_factory() as session:
        advanced = await _advance(session, stored)
    return len(stored.ids) if advanced else 0
