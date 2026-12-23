"""Self-host Email in: verified IMAPS, PEEK reads and cleanup after committed receipt.

UIDPLUS is required for deletion; MOVE is required for moving a handled UID. Never
fall back to mailbox-wide EXPUNGE, which would remove somebody else's deleted mail.
Keep the selected connection throughout a poll so UIDs cannot change namespace.
The Redis lease is renewed through network/receipt work; losing it stops cleanup.
Logs contain exception class names only, never server responses or mail content.
"""

from __future__ import annotations

import asyncio
import email.parser
import email.policy
import imaplib
import logging
import re
import secrets
import socket
import ssl
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

from app.config import Settings, get_settings
from app.models.inbound_mail import InboundVia
from app.services.inbound_mail.addresses import recipient_addresses
from app.services.inbound_mail.gate import imap_configured
from app.services.inbound_mail.health import note_drops
from app.services.inbound_mail.receive import receive_message

logger = logging.getLogger("mm.inbound_mail.imap")

IMAP_BATCH = 50
IMAP_TIMEOUT_SECONDS = 30
LOCK_KEY = "inbound:imap:lock"
LOCK_SECONDS = 300
BACKOFF_KEY = "inbound:imap:backoff"
FAILURES_KEY = "inbound:imap:failures"
BACKOFF_MAX_SECONDS = 900
_REDIS_TIMEOUT_S = 1
_LOCK_RENEW_SECONDS = LOCK_SECONDS / 3
_RECIPIENT_HEADERS = ("Delivered-To", "X-Original-To", "To", "Cc")
_HEADER_MAX_BYTES = 64 * 1024
_RECIPIENT_MAX = 100
_RENEW_LOCK = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('expire', KEYS[1], ARGV[2])
end
return 0
"""
_RELEASE_LOCK = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


@dataclass(frozen=True)
class FetchedMessage:
    uid: bytes
    raw: bytes


class ImapConfigurationError(Exception):
    """The configured cleanup mode lacks a safe server capability."""


def recipients_from_headers(raw: bytes) -> list[str]:
    """Delivery headers first; at most 64 KiB of headers and 100 unique recipients."""
    bounded = raw[:_HEADER_MAX_BYTES]
    ends = [i for sep in (b"\r\n\r\n", b"\n\n") if (i := bounded.find(sep)) >= 0]
    if ends:
        bounded = bounded[: min(ends)]
    elif len(raw) > _HEADER_MAX_BYTES:
        # Do not parse a cut-off address as if it were a complete header value.
        end = bounded.rfind(b"\n")
        bounded = bounded[: end + 1] if end >= 0 else b""
    headers = email.parser.BytesHeaderParser(policy=email.policy.compat32).parsebytes(bounded)
    out: list[str] = []
    seen: set[str] = set()
    for name in _RECIPIENT_HEADERS:
        for value in headers.get_all(name, []):
            for address in recipient_addresses(str(value)):
                if address not in seen:
                    seen.add(address)
                    out.append(address)
                    if len(out) == _RECIPIENT_MAX:
                        return out
    return out


def _mailbox(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


async def _redis_call(operation: Awaitable[Any]) -> Any:
    async with asyncio.timeout(_REDIS_TIMEOUT_S):
        return await operation


class _Lease:
    """Own the Redis lease and interrupt IMAP I/O on cancellation or lost ownership."""

    def __init__(self, redis: Any, token: str) -> None:
        self.redis = redis
        self.token = token
        self.conn: imaplib.IMAP4_SSL | None = None
        self.stopped = threading.Event()

    def stop(self) -> None:
        self.stopped.set()
        # asyncio.to_thread cancellation alone leaves its thread running. Wake a
        # blocked socket read before draining that thread and releasing the lease.
        sock = getattr(self.conn, "sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError as exc:
                logger.debug("imap socket stop failed: %s", type(exc).__name__)

    def check(self) -> None:
        if self.stopped.is_set():
            raise imaplib.IMAP4.abort("poll stopped")

    async def renew(self) -> bool:
        if self.stopped.is_set():
            return False
        if self.redis is None:
            return True
        try:
            owned = await _redis_call(
                self.redis.eval(_RENEW_LOCK, 1, LOCK_KEY, self.token, LOCK_SECONDS)
            )
            if owned:
                return True
        except Exception as exc:  # noqa: BLE001 - no response text or traceback
            logger.warning("imap lock renewal failed: %s", type(exc).__name__)
        self.stop()
        return False

    async def watch(self) -> None:
        while True:
            await asyncio.sleep(_LOCK_RENEW_SECONDS)
            if not await self.renew():
                return


async def _thread(lease: _Lease, function: Callable[..., Any], *args: Any) -> Any:
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        lease.stop()
        try:
            await asyncio.shield(task)
        except Exception as exc:  # noqa: BLE001 - drain stopped I/O before release
            logger.debug("imap stopped operation: %s", type(exc).__name__)
        raise


def _ok(result: tuple[str, Any]) -> Any:
    status, data = result
    if status != "OK":
        raise imaplib.IMAP4.error("command failed")
    return data


def _uid(lease: _Lease, command: str, *args: Any) -> Any:
    lease.check()
    conn = cast(imaplib.IMAP4_SSL, lease.conn)  # established before any UID command
    return _ok(conn.uid(command, *args))


def _fetch_unseen(s: Settings, lease: _Lease) -> list[tuple[bytes, int]]:
    lease.check()
    conn = imaplib.IMAP4_SSL(
        s.inbound_imap_host,
        s.inbound_imap_port,
        ssl_context=ssl.create_default_context(),
        timeout=IMAP_TIMEOUT_SECONDS,
    )
    lease.conn = conn
    lease.check()
    _ok(conn.login(s.inbound_imap_user, s.inbound_imap_password.get_secret_value()))
    lease.check()
    # imaplib stores capabilities as strings; extensions can appear only after
    # authentication, so refresh rather than trusting the connection greeting.
    data = _ok(conn.capability())
    conn.capabilities = tuple(data[-1].decode("ascii").upper().split())
    lease.check()
    _ok(conn.select(_mailbox(s.inbound_imap_folder)))
    caps = set(conn.capabilities)
    required = "MOVE" if s.inbound_imap_after.strip().startswith("move:") else "UIDPLUS"
    if required not in caps:
        raise ImapConfigurationError()
    data = _uid(lease, "SEARCH", None, "UNSEEN")
    uids = (data[0] or b"").split()[:IMAP_BATCH]
    if not uids:
        return []
    parts = _uid(lease, "FETCH", b",".join(uids), "(UID RFC822.SIZE)")
    sizes: dict[bytes, int] = {}
    for part in parts:
        if not isinstance(part, bytes):
            continue
        uid_match = re.search(rb"\bUID ([0-9]+)\b", part)
        size_match = re.search(rb"\bRFC822\.SIZE ([0-9]+)\b", part)
        if uid_match and size_match:
            sizes[uid_match[1]] = int(size_match[1])
    if any(uid not in sizes for uid in uids):
        raise imaplib.IMAP4.error("missing message size")
    return [(uid, sizes[uid]) for uid in uids]


def _fetch_one(lease: _Lease, uid: bytes) -> FetchedMessage:
    parts = _uid(lease, "FETCH", uid, "(BODY.PEEK[])")
    raw = next((p[1] for p in parts if isinstance(p, tuple) and len(p) >= 2), None)
    if not isinstance(raw, bytes):
        raise imaplib.IMAP4.error("missing message bytes")
    return FetchedMessage(uid, raw)


def _finish_one(s: Settings, lease: _Lease, uid: bytes) -> int:
    # A tagged OK alone can be a no-op if another client already removed the UID.
    def exists() -> bool:
        data = _uid(lease, "SEARCH", None, "UID", uid)
        return uid in (data[0] or b"").split()

    if not exists():
        return 0
    after = s.inbound_imap_after.strip()
    if after.startswith("move:"):
        _uid(lease, "MOVE", uid, _mailbox(after[5:].strip()))
    else:
        _uid(lease, "STORE", uid, "+FLAGS", "(\\Deleted)")
        _uid(lease, "EXPUNGE", uid)
    if exists():
        raise imaplib.IMAP4.error("cleanup not confirmed")
    return 1


def _close(conn: imaplib.IMAP4_SSL | None) -> bool:
    if conn is None:
        return True
    try:
        status, _ = conn.logout()
        if status not in ("BYE", "OK"):
            raise imaplib.IMAP4.error("logout failed")
        return True
    except Exception as exc:  # noqa: BLE001 - cleanup never logs server responses
        logger.debug("imap logout failed: %s", type(exc).__name__)
        # imaplib.logout only calls shutdown after a successful protocol round trip.
        try:
            conn.shutdown()
        except Exception as shutdown_exc:  # noqa: BLE001 - best-effort transport cleanup
            logger.debug("imap shutdown failed: %s", type(shutdown_exc).__name__)
        return False


async def _record_failure(redis: Any) -> None:
    if redis is None:
        return
    try:
        failures = int(await _redis_call(redis.incr(FAILURES_KEY)))
        await _redis_call(redis.expire(FAILURES_KEY, 3600))
        seconds = min(60 * 2 ** min(max(failures - 1, 0), 4), BACKOFF_MAX_SECONDS)
        await _redis_call(redis.set(BACKOFF_KEY, "1", ex=seconds))
    except Exception as exc:  # noqa: BLE001 - best-effort bounded bookkeeping
        logger.debug("imap backoff bookkeeping failed: %s", type(exc).__name__)


async def _record_success(redis: Any) -> None:
    if redis is not None:
        try:
            await _redis_call(redis.delete(FAILURES_KEY))
        except Exception as exc:  # noqa: BLE001
            logger.debug("imap backoff reset failed: %s", type(exc).__name__)


async def _poll(session_factory: Callable[[], Any], s: Settings, lease: _Lease) -> int:
    removed = 0
    skipped = 0
    failed = 0
    try:
        fetched = await _thread(lease, _fetch_unseen, s, lease)
        for uid, size in fetched:
            if not await lease.renew():
                raise imaplib.IMAP4.abort("poll stopped")
            if size > s.inbound_max_mb * 1024 * 1024:
                await _thread(lease, _uid, lease, "STORE", uid, "+FLAGS", "(\\Seen)")
                skipped += 1
                await note_drops(lease.redis, ["too_large"])
                continue
            message = await _thread(lease, _fetch_one, lease, uid)
            try:
                try:
                    recipients = await _thread(lease, recipients_from_headers, message.raw)
                except Exception as exc:  # noqa: BLE001 - permanent failure for this UID alone
                    logger.warning("imap message parse failed: %s", type(exc).__name__)
                    if not await lease.renew():
                        raise imaplib.IMAP4.abort("poll stopped") from None
                    removed += await _thread(lease, _finish_one, s, lease, uid)
                    continue
                try:
                    async with session_factory() as session:
                        await receive_message(
                            session, lease.redis, message.raw, recipients, InboundVia.imap
                        )
                except Exception as exc:  # noqa: BLE001 - leave unseen; core dedup makes retries safe
                    failed += 1
                    logger.warning("imap message ingest failed: %s", type(exc).__name__)
                    continue
                if not await lease.renew():
                    raise imaplib.IMAP4.abort("poll stopped")
                removed += await _thread(lease, _finish_one, s, lease, uid)
            finally:
                del message  # release this body before requesting the next one
    except ImapConfigurationError as exc:
        failed += 1
        logger.warning("imap configuration failed: %s", type(exc).__name__)
    except Exception as exc:  # noqa: BLE001 - back off on protocol/connection/lease errors
        failed += 1
        logger.warning("imap poll failed: %s", type(exc).__name__)
    finally:
        if not await _thread(lease, _close, lease.conn):
            failed += 1
    if skipped:
        logger.info("imap skipped oversized: %d", skipped)
    if failed:
        await _record_failure(lease.redis)
    else:
        await _record_success(lease.redis)
    return removed


async def poll_imap_once(
    session_factory: Callable[[], Any], redis: Any = None, settings: Settings | None = None
) -> int:
    """Count confirmed removals after receipt; no-op if unconfigured, locked or backing off.

    With Redis configured but unavailable, skip polling safely. Without Redis,
    retain the self-host contract's unlocked/no-backoff operation.
    """
    s = settings or get_settings()
    if not imap_configured(s):
        return 0
    token = secrets.token_hex(16)
    if redis is not None:
        try:
            if await _redis_call(redis.exists(BACKOFF_KEY)):
                return 0
            if not await _redis_call(redis.set(LOCK_KEY, token, nx=True, ex=LOCK_SECONDS)):
                return 0
        except Exception as exc:  # noqa: BLE001 - never poll without owning a configured lock
            logger.warning("imap poll gate failed: %s", type(exc).__name__)
            return 0
    lease = _Lease(redis, token)
    watcher = asyncio.create_task(lease.watch()) if redis is not None else None
    try:
        return await _poll(session_factory, s, lease)
    finally:
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        if redis is not None:
            try:
                await _redis_call(redis.eval(_RELEASE_LOCK, 1, LOCK_KEY, token))
            except Exception as exc:  # noqa: BLE001 - token check prevents deleting a successor
                logger.debug("imap lock release failed: %s", type(exc).__name__)
