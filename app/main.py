"""FastAPI application entrypoint."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import unicodedata
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.util.exc import CommandError
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from starlette._utils import get_route_path
from starlette.datastructures import MutableHeaders, State
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import realtime
from app.api import api_router
from app.api.v1 import api_v1
from app.api.voice import _AUDIO_MAX_BYTES as _VOICE_MAX_BYTES
from app.audit.context import AuditContextMiddleware
from app.config import Settings, get_settings
from app.db import SessionLocal, engine
from app.export.portable import ARCHIVE_TOTAL_CAP_MULTIPLIER
from app.extensions import log_loaded_extensions, run_queue_ready
from app.observability.build import log_build
from app.observability.middleware import AccessLogMiddleware, MetricsMiddleware
from app.observability.recent_errors import describe
from app.route_freeze import build_routes, freeze_routes
from app.schemas.sessions import register_session_schemas
from app.security import exec_guard
from app.security.envelope import LockedPrivateEpochError, PrivateSlotUnavailableError
from app.security.grant_context import (
    request_grant_family_id,
    vault_private_key_required_exception,
)
from app.security.password_policy import common_password_hashes
from app.services.email import drain_spawned_emails
from app.services.meal_photo import MAX_MEAL_PHOTO_BYTES
from app.services.observability import capture_snapshot
from app.services.photo import MAX_PHOTO_BYTES
from app.services.proxy_peers import ProxyPeerSet
from app.services.redis_pool import open_redis
from app.services.retry_errors import RateLimitResponses, rate_limit_response
from app.services.secops import blocks, deadman, feeds, flusher
from app.tasks import ArqDispatcher, InlineDispatcher
from parser_runner.contract import ParserCode, ParserFailure

logger = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parent.parent


def _alembic_config() -> Config:
    cfg = Config(str(_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_ROOT / "migrations"))
    return cfg


def _run_alembic(adopt_existing: bool) -> None:
    """Bring the schema to head. Runs in a worker thread (own event loop), so the
    async migration env can use ``asyncio.run`` without clashing with the app's
    loop. ``adopt_existing`` stamps a pre-Alembic (create_all) database instead of
    re-running the baseline over tables that already exist."""
    cfg = _alembic_config()
    if adopt_existing:
        command.stamp(cfg, "head")
        return
    try:
        command.upgrade(cfg, "head")
    except CommandError as exc:
        # The DB is at a revision this image doesn't ship — e.g. a rebuild whose
        # `COPY migrations` layer lagged behind a migration already applied to the
        # DB. The schema is already at/ahead of what this code needs, so keep
        # serving (don't brick login); surface it loudly to reconcile later.
        if "locate revision" in str(exc).lower():
            logger.error(
                "Alembic: database is ahead of this image's migrations (%s). Serving "
                "anyway — rebuild with the latest migration files to reconcile.",
                exc,
            )
            return
        raise


# Arbitrary constant identifying "dossiermd startup migration" for pg_advisory_lock.
_MIGRATION_LOCK_KEY = 0x646D5F6D69677261  # "dm_migra"


async def _apply_migrations() -> None:
    async with engine.connect() as conn:
        # Serialize concurrent startups (multiple uvicorn workers / replicas all run
        # this): hold a session-level Postgres advisory lock for the duration of the
        # upgrade so only one process migrates; the rest find the schema at head
        # (upgrade-to-head is then a no-op). SQLite (tests) has no advisory locks —
        # and no worker concurrency — so it just proceeds.
        is_pg = conn.dialect.name == "postgresql"
        if is_pg:
            await conn.execute(
                sa.text("SELECT pg_advisory_lock(:key)"), {"key": _MIGRATION_LOCK_KEY}
            )
        try:
            # Inspect AFTER taking the lock — another worker may have just migrated/stamped.
            has_version = await conn.run_sync(lambda c: sa.inspect(c).has_table("alembic_version"))
            has_core = await conn.run_sync(lambda c: sa.inspect(c).has_table("users"))
            # A legacy create_all DB (tables but no version table) is adopted by stamping.
            await asyncio.to_thread(_run_alembic, has_core and not has_version)
            # Then each loaded extension's own chain, for its own tables.
            from app.extension_migrations import upgrade_extensions

            await asyncio.to_thread(upgrade_extensions)
        finally:
            if is_pg:
                await conn.execute(
                    sa.text("SELECT pg_advisory_unlock(:key)"), {"key": _MIGRATION_LOCK_KEY}
                )


def _verify_master_key_loadable(settings: Settings) -> None:
    """Fail fast (before the first request needs it) if the LOCAL backend's master key
    is missing or malformed, or a DM_KHS_SEED that is set is malformed. Only `local` holds
    the keys in THIS process — with `service` they live outside by design
    (validate_for_production even refuses DM_MASTER_KEY here), so an unconditional check
    crashes every correctly-configured service-backend deploy at startup."""
    if settings.kms_backend.strip().lower() == "local":
        settings.master_key_bytes()
        settings.khs_seed_bytes()


# Redis re-arm after a boot-time outage: the first retry comes after this long, and the gap
# doubles up to the cap.
_REDIS_REARM_FIRST_DELAY_S = 5.0
_REDIS_REARM_MAX_DELAY_S = 60.0


def _redis_label(url: str) -> str:
    """``host:port/db`` for logs. A production DSN carries the password in its userinfo,
    and secrets never reach the log (security invariant 7)."""
    try:
        parts = urlsplit(url)
        return f"{parts.hostname}:{parts.port or 6379}{parts.path or '/0'}"
    except ValueError:
        return "redis"


def _arm_redis(app: FastAPI, pool: Any) -> None:
    app.state.dispatcher = ArqDispatcher(pool)
    app.state.redis = pool  # also used for real-time pub/sub (SSE)
    realtime.get_subscriber(pool).start()  # hears other processes' changes, for the search index
    app.state.redis_degraded = False


async def _rearm_redis(app: FastAPI, settings: Settings) -> None:
    """Keep dialling Redis after a boot-time outage, and swap it in once it answers.

    Without this, Redis being down for the ~5 s of connection retries at boot (Redis
    starting after the API, a compose restart) pinned the process to the inline dispatcher
    with ``redis = None`` until the next deploy: no rate limits, no SSE, every document
    parsed inline inside its upload request. Every reader (``deps.get_redis`` /
    ``get_dispatcher``, the /api/v1 state helpers, the SSE endpoint, the snapshot loop)
    looks ``app.state`` up per use, so swapping the two attributes re-arms all of them."""
    delay = _REDIS_REARM_FIRST_DELAY_S
    while True:
        await asyncio.sleep(delay)
        try:
            # One quick dial per round: the backoff here replaces the client's own retries.
            pool = await open_redis(settings, conn_retries=0)
        except Exception as exc:  # noqa: BLE001 - keep retrying until shutdown
            delay = min(delay * 2, _REDIS_REARM_MAX_DELAY_S)
            logger.debug("Redis still unavailable (%s); retrying in %.0fs", exc, delay)
            continue
        _arm_redis(app, pool)
        logger.info(
            "Redis reachable again (redis=%s); background tasks: ARQ",
            _redis_label(settings.redis_url),
        )
        await run_queue_ready(pool)
        return


# Bounds how long a dead SMTP relay can hold a deploy's shutdown.
_SHUTDOWN_EMAIL_DRAIN_S = 5.0


async def _load_secops_state() -> None:
    # Each retries from the flusher loop, so neither is worth a refused or stalled boot.
    for load in (blocks.refresh_active, feeds.reload_ranges):
        try:
            await flusher.within_deadline(load(), flusher.CHORE_DEADLINE_S)
        except Exception as exc:  # noqa: BLE001 - class name only: driver text carries parameters
            logger.warning("secops start-up load failed: %s", type(exc).__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from app.process_guard import assert_parent_protected

    assert_parent_protected()
    settings = get_settings()
    settings.validate_for_production()
    log_loaded_extensions()
    log_build("api")
    # The readiness probe's credential is API-only, so only the API checks it.
    settings.validate_kms_probe_settings()
    common_password_hashes()
    _verify_master_key_loadable(settings)
    # Log any process launch the api never makes by design.
    exec_guard.install("api")
    if settings.egress_allowlist_mode != "off":
        from app.security import egress_guard

        egress_guard.install(settings.egress_allowlist_mode)
    try:
        from app.security.worker_ticket import WORKER_EPOCH_STORE

        await WORKER_EPOCH_STORE.sync_from_khs_for_api()
    except Exception:  # noqa: BLE001
        logger.debug("api worker public epoch sync skipped", exc_info=True)

    background_tasks: list[asyncio.Task[None]] = []
    app.state.redis = None
    try:
        if settings.auto_create_schema:
            # Dev convenience: apply migrations on startup (handles new tables,
            # columns, and enum values — unlike the old create_all). In production
            # DM_AUTO_CREATE_SCHEMA is false and operators run `python -m app.cli migrate`.
            await _apply_migrations()

        from app.services.erasure.ledger import startup_guard

        await startup_guard(production=settings.is_production)
        from app.services.extension_guard import startup_guard as extension_startup_guard

        await extension_startup_guard(production=settings.is_production)

        # No startup path ever creates an operator. The first operator is the
        # deliberate `python -m app.cli create-admin` (one-shot bootstrap marker).

        # Background-task dispatcher: ARQ when Redis is reachable, else run inline so
        # the app still works for local dev / tests without a worker — while a background
        # task keeps dialling Redis and switches to ARQ once it answers (_rearm_redis).
        try:
            _arm_redis(app, await open_redis(settings))
            logger.info("Background tasks: ARQ (redis=%s)", _redis_label(settings.redis_url))
        except Exception as exc:  # noqa: BLE001 - degrade gracefully
            if settings.environment.lower() in ("staging", "production"):
                raise RuntimeError("Security admission requires reachable DM_REDIS_URL") from None
            app.state.dispatcher = InlineDispatcher()
            app.state.redis = None
            app.state.redis_degraded = True
            logger.warning(
                "ARQ unavailable (%s); running background tasks inline and retrying Redis", exc
            )
            background_tasks.append(asyncio.create_task(_rearm_redis(app, settings)))

        if app.state.redis is not None:
            await run_queue_ready(app.state.redis)

        if settings.secops_enabled:
            await _load_secops_state()
        secops_loop = flusher.start_loop("api", lambda: app.state.redis)
        if secops_loop is not None:
            background_tasks.append(secops_loop)

        # Periodically persist this (API) process's metrics + pool usage for the console's
        # history charts. Best-effort; never blocks startup/shutdown.
        background_tasks.append(asyncio.create_task(_snapshot_loop(settings.db_role, app.state)))

        app.state.client_proxy_peers = ProxyPeerSet(settings.trusted_proxy_peers)
        await app.state.client_proxy_peers.refresh()
        background_tasks.append(asyncio.create_task(app.state.client_proxy_peers.run()))

        freeze_routes(app)
        build_routes(app)
        yield
    finally:
        for task in background_tasks:
            task.cancel()
        # Let the cancel land before the pool is closed below, so a re-arm can't swap a
        # fresh pool in after shutdown has passed that point.
        await asyncio.gather(*background_tasks, return_exceptions=True)

        # Let mail spawned by the last requests (invitations, share links) reach the relay
        # before the loop goes away; bounded, so a dead relay cannot hold the deploy.
        await drain_spawned_emails(timeout=_SHUTDOWN_EMAIL_DRAIN_S)
        await flusher.final_flush()
        await realtime.close_subscriber()  # stop the shared pub/sub pump
        if app.state.redis is not None:
            await app.state.redis.aclose()
        await engine.dispose()


# Neither step may stall the other: an outage that slows the snapshot can be the same one that
# stops the tick the dead-man is there to report.
_SNAPSHOT_DEADLINE_S = 30.0
_DEADMAN_DEADLINE_S = 60.0


async def _take_snapshot(role: str, state: State) -> None:
    async with SessionLocal() as session:
        await capture_snapshot(session, engine, role, redis=getattr(state, "redis", None))
        await session.commit()


async def _check_deadman(state: State) -> None:
    async with SessionLocal() as session:
        await deadman.check_tick_age(session, redis=getattr(state, "redis", None))


async def _snapshot_loop(role: str, state: State, interval_s: int = 60) -> None:
    """Write an observability snapshot every `interval_s` until cancelled. Passes the ARQ pool so
    the snapshot carries the Redis/queue gauges (API + worker share one Redis, so either can read
    the backlog). The pool is read from ``state`` on every tick, not captured at boot, so a
    Redis re-armed after a boot-time outage feeds the gauges too."""
    while True:
        try:
            await asyncio.sleep(interval_s)
            await flusher.within_deadline(_take_snapshot(role, state), _SNAPSHOT_DEADLINE_S)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — observability must never crash the app
            logger.debug("metric snapshot failed: %s", exc)
        # Its own session and try, so a secops failure never costs a snapshot.
        try:
            await flusher.within_deadline(_check_deadman(state), _DEADMAN_DEADLINE_S)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — observability must never crash the app
            logger.warning("secops dead-man check failed: %s", type(exc).__name__)


# Only successful, exact health probes may be cacheable. Everything else, including
# development docs and unknown routes, is treated as potentially carrying PHI — a new
# endpoint is no-store by default and forgetting to think about it fails safe.
_CACHEABLE_PATHS = frozenset({"/health", "/healthz", "/health/ready", "/readyz"})


def _is_cacheable_path(path: str) -> bool:
    return path in _CACHEABLE_PATHS


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Baseline security response headers on every response. The edge owns SPA HTML
    CSP; application download handlers keep their stricter content-specific CSP.

    Also stamps ``Cache-Control: no-store`` on everything that isn't explicitly cacheable.
    The AUTHENTICATED surface once carried no cache
    directive at all — `/me`, `/members`, `/documents`, `/treatment-cycles`. The written
    invariant only ever covered the public share-link paths, because those hand decrypted
    content to an anonymous browser; but an authenticated response carries exactly the same
    decrypted content, and with no directive the browser writes it to its disk cache and a
    shared cache may apply heuristic freshness (RFC 9111 §4.2.2). A regimen name is a
    diagnosis; leaving one in a cache file that outlives the session is precisely what the
    encryption model exists to prevent.

    ``private`` is deliberately paired with ``no-store``, not used instead of it: ``private``
    only bars *shared* caches and still permits the browser copy, which is the one that
    survives on a shared machine. ``Vary: Authorization`` keeps two accounts on one URL from
    ever colliding in any cache that ignores the rest.

    ``setdefault`` throughout, so a handler that has already chosen its own policy (the
    public file/report responses set their own ``no-store``) keeps it.
    """

    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        response = await call_next(request)
        _stamp_security_headers(
            response.headers, request.url.path, status_code=response.status_code
        )
        return response


def _stamp_security_headers(headers: MutableHeaders, path: str, *, status_code: int = 200) -> None:
    """The SecurityHeadersMiddleware baseline. Also applied by the JSON 500 handler, which
    answers from outside that middleware (an unhandled exception never comes back through it)."""
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("Referrer-Policy", "no-referrer")
    if not (200 <= status_code < 300 and _is_cacheable_path(path)):
        headers.setdefault("Cache-Control", "no-store, private")
        session_path = path.startswith(("/auth/", "/admin/auth/"))
        if session_path:
            headers["Cache-Control"] = "no-store, private"
        required = ("Origin", "Authorization", "Cookie") if session_path else ("Authorization",)
        entries: dict[str, str] = {}
        for value in headers.getlist("Vary"):
            for item in value.split(","):
                if item.strip():
                    entries.setdefault(item.strip().lower(), item.strip())
        for item in required:
            entries[item.lower()] = item
        headers["Vary"] = ", ".join(entries.values())


# Hard cap on UNAUTHENTICATED public write bodies. FastAPI buffers a JSON body in full
# BEFORE validation runs (schema max_length caps apply too late), so without this an
# anonymous chunked POST could balloon process memory. 512 KiB comfortably covers every
# public payload (the intake handler additionally self-caps at 256 KiB).
_PUBLIC_BODY_MAX_BYTES = 512 * 1024
# All other writes (including auth): count RECEIVED bytes before FastAPI buffers/parses
# them, with a Content-Length fast reject. The largest legitimate JSON payloads are well
# under 8 MiB. Only registered upload ROUTES get a larger cap; claiming multipart never
# exempts a JSON route. Uploads stream through this middleware without extra buffering.
_JSON_BODY_MAX_BYTES = 8 * 1024 * 1024
_AUTH_BODY_MAX_BYTES = 64 * 1024
# Operator ceremonies (password, CLI capability, WebAuthn JSON) under /admin/auth/.
_OPERATOR_AUTH_BODY_MAX_BYTES = 32 * 1024
# The plan names no body-read budget. One absolute deadline for the whole (≤64 KiB) auth body
# bounds a slow-drip client before admission, yet leaves a slow mobile link time to deliver a
# real sign-in body. Five seconds still ends inside the 6 s native write deadline, so the
# client sees the typed 408 rather than its own timeout.
_AUTH_BODY_READ_TIMEOUT_SECONDS = 5.0

# Postmark carries whole emails (a 25 MB attachment arrives as ~35 MB of JSON).
# This exact path streams under DM_INBOUND_WEBHOOK_MAX_MB in inbound_webhook.py;
# every other /webhooks path, including billing, keeps the public cap.
_INBOUND_MAIL_WEBHOOK_PATH = "/webhooks/inbound-mail/postmark"

# File-upload routes, and the size each one's handler enforces. FastAPI parses the WHOLE
# multipart body (spooling every file) before auth or the handler runs, so the handlers' own
# Content-Length check (app/api/uploads.py reject_oversized_body) fired only after the client
# had sent every byte: on a slow uplink an over-limit scan uploaded for minutes and THEN
# failed, and a retry after a token refresh sent it all again. PublicBodyCapMiddleware answers
# from the declared Content-Length instead, before one body byte is read, and counts
# received bytes when the length is missing, invalid or understated. The caps are the
# handlers' own, plus the same 1 MiB allowance reject_oversized_body gives the multipart
# envelope and form fields, so the gate only ever refuses what the handler would have; the
# handlers' streaming reads stay the authoritative per-file cap; this gate bounds the
# whole request, including chunked bodies. tests/test_main_resilience.py fails when a new
# UploadFile route is missing here.
_FAMILY_PATH = r"/families/[^/]+"
_ROUTE_IMPORT_PATH = re.compile(rf"{_FAMILY_PATH}/workout-sessions/import/?")
_HEALTH_IMPORT_PATH = re.compile(rf"{_FAMILY_PATH}/measurements/import(?:/preview)?/?")
_VOICE_INTENT_PATH = re.compile(rf"{_FAMILY_PATH}/voice-intent/?")
# The archive cap is many GiB, and the multipart body is spooled to disk before auth runs:
# it is granted only while archive import is on, and only to a request carrying a valid
# access token (signature, type and expiry; no database read). Anyone else gets the JSON cap.
_ARCHIVE_IMPORT_PATH = re.compile(rf"{_FAMILY_PATH}/(?:archive|exports)/import/?")
_MULTIPART_ENVELOPE_BYTES = 1024 * 1024


def _background_import_cap(settings: Settings) -> int:
    from app.services.export_jobs import max_import_bytes

    return max_import_bytes(settings)


_UPLOAD_CAPS: tuple[tuple[re.Pattern[str], Callable[[Settings], int]], ...] = (
    # /api/v1/documents delegates to the same handler as the internal route.
    (
        re.compile(rf"(?:{_FAMILY_PATH}|/api/v1)/documents/?"),
        lambda s: s.max_upload_mb * 1024 * 1024,
    ),
    (
        _ROUTE_IMPORT_PATH,
        lambda s: min(s.max_upload_mb, 25) * 1024 * 1024,
    ),
    (
        _HEALTH_IMPORT_PATH,
        lambda s: min(s.max_upload_mb, 25) * 1024 * 1024,
    ),
    (re.compile(rf"{_FAMILY_PATH}/collections/?"), lambda s: s.max_unpacked_mb * 1024 * 1024),
    # A sealed copy's envelope (ADR-0061): the handler's own cap is the largest envelope.
    (
        re.compile(rf"{_FAMILY_PATH}/outward-blobs/[^/]+/?"),
        lambda s: s.max_upload_mb * 1024 * 1024 + 64 * 1024,
    ),
    # The handler's own cap: a background import is stored whole before it runs.
    (re.compile(rf"{_FAMILY_PATH}/exports/import/?"), _background_import_cap),
    (
        _ARCHIVE_IMPORT_PATH,
        lambda s: s.max_archive_mb * 1024 * 1024 * ARCHIVE_TOTAL_CAP_MULTIPLIER,
    ),
    (re.compile(rf"{_FAMILY_PATH}/members/[^/]+/photo/?"), lambda _s: MAX_PHOTO_BYTES),
    (re.compile(rf"{_FAMILY_PATH}/meal-photos/?"), lambda _s: MAX_MEAL_PHOTO_BYTES),
    (re.compile(r"/voice/transcribe/?"), lambda _s: _VOICE_MAX_BYTES),
)


def _upload_cap_bytes(path: str) -> int | None:
    """The file-size cap the handler behind ``path`` enforces, or None when ``path`` is not a
    file-upload route."""
    for pattern, cap in _UPLOAD_CAPS:
        if pattern.fullmatch(path):
            return cap(get_settings())
    return None


def _carries_access_token(scope) -> bool:  # type: ignore[no-untyped-def]
    from app.security.tokens import decode_token

    for name, value in scope.get("headers") or ():
        if name == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            if scheme.lower() != "bearer" or not token:
                return False
            try:
                decode_token(token, expected_type="access")
            except Exception:  # noqa: BLE001 - any refusal means "not authenticated" here
                return False
            return True
    return False


_CAPABILITY_INTAKE_SUBMIT = ["capabilities", "intake", "submit"]


def _auth_body_cap_bytes(path: str) -> int | None:
    # ASGI path is already decoded, including newlines and encoded separators.
    # Match whole prefix segments so suffixes and slash redirects cannot evade the cap.
    if path.startswith("/api/v1/"):
        path = path[len("/api/v1") :]
    segments = path.split("/")[1:]
    if segments[:2] == ["admin", "auth"]:
        return _OPERATOR_AUTH_BODY_MAX_BYTES
    auth = (
        segments[:1] == ["auth"]
        # Capability open/actions (JSON only); intake submissions keep 512 KiB.
        or (segments[:1] == ["capabilities"] and segments[:3] != _CAPABILITY_INTAKE_SUBMIT)
        or segments[:2] == ["invitations", "accept"]
        or segments[:2] == ["me", "api-tokens"]
        # The patient MCP connector's OAuth endpoints (/api/v1/oauth/*, stripped above).
        or segments[:1] == ["oauth"]
        or (
            len(segments) >= 3
            and bool(segments[1])
            and (
                (segments[0] == "families" and segments[2] in {"leave", "erase"})
                or (segments[0] == "units" and segments[2] == "recovery-phrase")
            )
        )
    )
    return _AUTH_BODY_MAX_BYTES if auth else None


class _BodyCapExceeded(HTTPException):
    """Stops body parsing; FastAPI can also answer it through its exception handler."""


class PublicBodyCapMiddleware:
    """Count received write-body bytes before passing them to the app. Public bodies
    are buffered/replayed up to 512 KiB, auth bodies up to 64 KiB before dispatch;
    other routes stream under the JSON or registered upload cap. Content-Length is an
    early reject, never the only check. Over-limit bodies answer 413/no-store before
    response headers start and are not drained. Late reads stop
    without starting a second response. The exact Postmark path remains exempt: its handler
    streams under its own larger cap."""

    def __init__(self, app) -> None:
        self.app = app

    @staticmethod
    async def _send_refusal(send, body: bytes, *, status: int = 413) -> None:  # type: ignore[no-untyped-def]
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        # /webhooks is the second unauthenticated write surface (billing): same cap.
        # The buffered body is replayed byte-exact, so raw-body HMAC verification
        # (the provider's signature header) is unaffected; real billing events are a few KB.
        if scope["type"] != "http" or scope.get("method") not in ("POST", "PUT", "PATCH", "DELETE"):
            return await self.app(scope, receive, send)
        path = get_route_path(scope)
        if path == _INBOUND_MAIL_WEBHOOK_PATH:
            # Its handler performs the capped streaming read; never buffer it here.
            return await self.app(scope, receive, send)
        public = path.startswith(("/shared", "/webhooks")) or path == "/capabilities/intake/submit"
        upload_cap = _upload_cap_bytes(path) if not public else None
        if (
            upload_cap is not None
            and _ARCHIVE_IMPORT_PATH.fullmatch(path)
            and not (get_settings().archive_import_enabled and _carries_access_token(scope))
        ):
            upload_cap = None
        detail: str | dict[str, str]
        auth_cap = _auth_body_cap_bytes(path)
        if auth_cap is not None:
            cap = auth_cap
            detail = {
                "code": "payload_too_large",
                "message": f"Request body exceeds {cap // 1024} KiB.",
            }
        elif public:
            cap, detail = _PUBLIC_BODY_MAX_BYTES, "submission too large"
        elif upload_cap is not None:
            cap, detail = upload_cap + _MULTIPART_ENVELOPE_BYTES, "upload exceeds the size limit"
        else:
            cap, detail = _JSON_BODY_MAX_BYTES, "request body too large"
        from app.services.admission_observer import record

        record("body-limit")
        if (
            _ROUTE_IMPORT_PATH.fullmatch(path)
            or _HEALTH_IMPORT_PATH.fullmatch(path)
            or _VOICE_INTENT_PATH.fullmatch(path)
        ):
            detail = ParserFailure(ParserCode.input_limit_exceeded).detail
        error_body = (
            json.dumps({"detail": detail}).encode()
            if auth_cap is not None
            else JSONResponse({"detail": detail}).body
        )
        # Decimal comparison also handles very long/zero-padded headers without int()'s
        # digit limit. Invalid lengths still go through the received-byte counter.
        clen = next((v for k, v in scope.get("headers", []) if k == b"content-length"), b"")
        clen = clen.lstrip(b"0") or b"0"
        cap_text = str(cap).encode()
        if clen.isdigit() and (
            len(clen) > len(cap_text) or (len(clen) == len(cap_text) and clen > cap_text)
        ):
            return await self._send_refusal(send, error_body)

        if not public and auth_cap is None:
            total = 0
            rejected = False
            response_started = False

            async def capped_receive():  # type: ignore[no-untyped-def]
                nonlocal total, rejected
                if total > cap:
                    raise _BodyCapExceeded(413, detail, headers={"cache-control": "no-store"})
                message = await receive()
                if message["type"] == "http.request":
                    total += len(message.get("body", b""))
                    if total > cap:
                        rejected = True
                        if not response_started:
                            await self._send_refusal(send, error_body)
                        raise _BodyCapExceeded(413, detail, headers={"cache-control": "no-store"})
                return message

            async def capped_send(message):  # type: ignore[no-untyped-def]
                nonlocal response_started
                # A body parser/inner middleware may catch or group the receive exception.
                # After rejection, never append its replacement 400/500 to the response.
                if not rejected:
                    if message["type"] == "http.response.start":
                        response_started = True
                    await send(message)

            try:
                return await self.app(scope, capped_receive, capped_send)
            except Exception:  # noqa: BLE001 — inner BaseHTTPMiddleware can group the cap exception
                if not rejected:
                    raise
                return None
        chunks: list[bytes] = []
        total = 0
        loop = asyncio.get_running_loop()
        read_deadline = (
            loop.time() + _AUTH_BODY_READ_TIMEOUT_SECONDS if auth_cap is not None else None
        )
        timed_out = False
        try:
            async with asyncio.timeout_at(read_deadline) as deadline:
                while True:
                    message = await receive()
                    # Buffered messages may never yield to the timeout callback.
                    if read_deadline is not None and loop.time() >= read_deadline:
                        timed_out = True
                        break
                    if message["type"] != "http.request":
                        # Client disconnected before the body finished — nothing to run.
                        return
                    body = message.get("body", b"")
                    total += len(body)
                    if total > cap:
                        break
                    if body:
                        chunks.append(body)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            if not deadline.expired():
                raise
            timed_out = True
        if timed_out:
            chunks.clear()
            return await self._send_refusal(
                send,
                json.dumps(
                    {
                        "detail": {
                            "code": "request_timeout",
                            "message": "Request body took too long. Try again.",
                        }
                    }
                ).encode(),
                status=408,
            )
        if total > cap:
            return await self._send_refusal(send, error_body)
        full = b"".join(chunks)
        replayed = False

        async def replay():  # type: ignore[no-untyped-def]
            nonlocal replayed
            if replayed:
                # The whole body was delivered: later reads (a streamed response watching
                # for disconnect) wait on the transport, as ASGI requires.
                return await receive()
            replayed = True
            return {"type": "http.request", "body": full, "more_body": False}

        await self.app(scope, replay, send)


_GENERATED_DOC_PREFIXES = (
    "/docs",
    "/redoc",
    "/openapi.json",
    "/api/docs",
    "/api/redoc",
    "/api/openapi.json",
    "/api/v1/docs",
    "/api/v1/redoc",
    "/api/v1/openapi.json",
    "/api/api/v1",
)
_MAX_DOCS_RAW_PATH_BYTES = 8192


def _normalise_docs_path(raw_path: bytes | str, root_path: str = "") -> str | None:
    """Comparison only; refuse oversized, invalid UTF-8 or too-deep encoded paths."""
    # Bound work before decoding, prefix stripping or allocating path segments.
    if len(raw_path) > _MAX_DOCS_RAW_PATH_BYTES:
        return None
    try:
        if isinstance(raw_path, bytes):
            path = raw_path.decode("utf-8", errors="strict")
        else:
            if len(raw_path.encode("utf-8", errors="strict")) > _MAX_DOCS_RAW_PATH_BYTES:
                return None
            path = raw_path
        if root_path:
            routed_path = get_route_path({"path": path, "root_path": root_path})
            if routed_path != path:
                path, root_path = routed_path, ""
        for _ in range(4):
            decoded = unquote(path, errors="strict")
            if decoded == path:
                break
            path = decoded
        if unquote(path, errors="strict") != path:
            return None
        if root_path:
            # An escaped root prefix is visible to Starlette after URL decoding.
            # Strip it once; a literal /prefix/prefix must retain the second one.
            path = get_route_path({"path": path, "root_path": root_path})
    except UnicodeError:
        return None
    # Fold compatibility characters before structural cleanup: NFKC can
    # introduce separators/dot segments (e.g. fullwidth slash and full stop).
    path = unicodedata.normalize("NFKC", path).casefold().replace("\\", "/")
    # Starlette's route patterns end in "$", which also matches before ONE final newline, so
    # "/docs\n" routes to the docs. Compare without it. Other control characters can't make a
    # route match, and refusing them outright broke legitimate values (barcode "LOT%0A12").
    path = path.removesuffix("\n")
    parts: list[str] = []
    for part in path.split("/"):
        if part == "..":
            if parts:
                parts.pop()
        elif part and part != ".":
            parts.append(part)
    result = "/" + "/".join(parts)
    if parts and path.endswith(("/", "/.", "/..")):
        result += "/"
    return result


class GeneratedDocsDenialMiddleware:
    """Authoritative refusal of the generated docs and their aliases outside routing, including
    mounted v1.

    Edge denial is a convenience layer. Never rewrite an allowed request, read
    its body, or buffer its response (in particular, preserve SSE streaming).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            # ASGI allows raw_path to be absent or None; fall back to the decoded path either way.
            raw_path = scope.get("raw_path") or scope["path"]

            # Starlette strips root_path only on an exact match or '/' boundary.
            # Refuse both the original target and the routing-relative reading.
            def readings() -> Iterator[tuple[bytes | str, str]]:
                # Lazy, so an oversized raw target is refused before any stripping work.
                yield raw_path, ""
                if scope.get("raw_path"):
                    # Starlette routes on the server-decoded path; never trust that it agrees.
                    yield scope["path"], ""
                if scope.get("root_path"):
                    yield raw_path, scope["root_path"]
                    # Starlette's own routing view: the server-decoded path with root_path
                    # stripped literally (an encoded root such as /p%72efix included).
                    yield get_route_path(scope), ""

            for target, root_path in readings():
                path = _normalise_docs_path(target, root_path)
                if path is None or any(
                    path == prefix or path.startswith(prefix + "/")
                    for prefix in _GENERATED_DOC_PREFIXES
                ):
                    response = JSONResponse(
                        {"detail": "Not Found"},
                        status_code=404,
                        headers={"Cache-Control": "no-store"},
                    )
                    _stamp_security_headers(response.headers, scope["path"], status_code=404)
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)


class _CorsOutermostApp(FastAPI):
    """FastAPI with CORS wrapped around the WHOLE built stack, outside Starlette's
    ServerErrorMiddleware.

    FastAPI always puts ServerErrorMiddleware outside every ``add_middleware`` layer, so with
    CORS added as one, an unhandled exception was answered from OUTSIDE CORS: no
    Access-Control-Allow-Origin, so a cross-origin browser (a self-hoster serving the SPA from
    another origin) could not read the 500 at all — fetch rejected as if nothing had answered
    and the web app said "Not connected" while the server was up and failing. Every response
    the stack does produce (successes, handled errors, preflights) passes through the same
    CORSMiddleware with the same options as before."""

    def __init__(self, *, cors_origins: list[str], **kwargs: Any) -> None:
        self._cors_origins = cors_origins
        super().__init__(**kwargs)

    def build_middleware_stack(self) -> ASGIApp:
        cors = CORSMiddleware(
            RateLimitResponses(super().build_middleware_stack()),
            allow_origins=self._cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "X-Client",
                "X-Client-Version",
                "X-Client-Capabilities",
                "X-Device-Id",
                "X-Device-Name",
                "X-Session-Transport",
                "X-Auth-Context-Epoch",
                "X-DossierMD-CSRF",
                "Idempotency-Key",
                "X-Archive-Passphrase",
                "X-Share-Password",
                # A password-protected sealed copy is opened from the web origin (ADR-0061).
                "X-Share-Auth",
                "X-Step-Up-Token",
                "X-Operator-Step-Up",
                "X-Capability-Handle",
                "X-DossierMD-Schedule-Contract",
                "X-Display-Locale",
                "X-Display-Timezone",
                "X-Vault-Grant",
                "X-Graduation-Key",
                "X-Event-Origin",
            ],
            expose_headers=[
                "Date",
                "Retry-After",
                "Content-Disposition",
                "X-Next-Cursor",
                "X-Catalogue-Scope",
                "X-Request-ID",
                "X-RateLimit-Limit",
                "X-RateLimit-Remaining",
                "X-RateLimit-Reset",
                "X-Vault-Epoch",
                "X-Vault-Private-Omitted",
                "X-Archive-Unreadable-Days",
            ],
        )

        async def stamped(scope: Scope, receive: Receive, send: Send) -> None:
            from app.services.recent_auth import send_egress_message

            scope["dossiermd.egress_transport"] = True

            async def send_stamped(message: Message) -> None:
                if scope["type"] == "http" and message["type"] == "http.response.start":
                    _stamp_security_headers(
                        MutableHeaders(scope=message), scope["path"], status_code=message["status"]
                    )
                await send_egress_message(scope, message, send)

            await cors(scope, receive, send_stamped)

        # Deny before every inner layer, including CORS/preflight and session work.
        # Access logging stays outermost so refused targets are logged by template.
        return AccessLogMiddleware(GeneratedDocsDenialMiddleware(stamped), routes=self.routes)


def create_app() -> FastAPI:
    from app.observability.private_logging import install_private_logging
    from app.services.measurement import MeasurementDataUnreadable
    from app.services.measurement_summary import MeasurementSummaryTooLarge
    from app.services.sleep import SleepDataUnreadable

    settings = get_settings()
    # Before lifespan dependency start-up: template-only access events, no dependency
    # URL/SQL emitters, and class/frame-only exceptions on every output handler.
    install_private_logging()
    app = _CorsOutermostApp(
        cors_origins=list(
            dict.fromkeys(
                settings.cors_origins
                + settings.browser_user_origins
                + settings.browser_admin_origins
            )
        ),
        title=settings.app_name,
        license_info={
            "name": "PolyForm Shield 1.0.0",
            "identifier": "LicenseRef-PolyForm-Shield-1.0.0",
        },
        lifespan=lifespan,
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )
    # add_middleware inserts at index 0, so the first added is the innermost layer; Metrics
    # beside it times the routed handler. CORS is not in this list: _CorsOutermostApp wraps it
    # around the whole stack so even an unhandled 500 keeps its CORS headers.
    app.add_middleware(AuditContextMiddleware)
    app.add_middleware(realtime.EventOriginMiddleware)
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(PublicBodyCapMiddleware)
    # Stamps received_at at HTTP header arrival (before streaming slow multipart uploads)
    # and binds X-Vault-Grant into a task-local ContextVar for open_family_cipher.
    from app.security.grant_context import VaultGrantMiddleware

    app.add_middleware(VaultGrantMiddleware)
    # ADR-0062: parses the client version/capability signal and applies the minimum-version
    # floor. Inside the security headers, so the 426 carries them.
    from app.services.client_signal import ClientSignalMiddleware

    app.add_middleware(ClientSignalMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    from app.api.restore_gate import (
        RESTORE_REFUSALS,
        RestoreGateMiddleware,
        restore_refusal_handler,
    )

    # Outside the middleware above: a restore/replay refusal raised by an inner middleware's
    # own session maps to the same 409/503/404 as one raised in a route.
    app.add_middleware(RestoreGateMiddleware)
    # Outermost user middleware, so a blocked network costs no session and no gate read.
    app.add_middleware(blocks.NetworkBlockMiddleware)
    for refusal in RESTORE_REFUSALS:
        app.add_exception_handler(refusal, restore_refusal_handler)

    @app.exception_handler(MeasurementSummaryTooLarge)
    async def measurement_summary_too_large(
        request: Request, exc: MeasurementSummaryTooLarge
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            headers={"Cache-Control": "no-store"},
            content={
                "detail": {
                    "code": "measurement_summary_too_large",
                    "message": "Choose a shorter date range to calculate this summary.",
                }
            },
        )

    from app.schemas.read_budgets import RAW_READING_CAP, RAW_WINDOW_TOO_LARGE_MESSAGE
    from app.services.measurement import MeasurementReadTooLarge

    @app.exception_handler(MeasurementReadTooLarge)
    async def _raw_window_too_large(request: Request, exc: MeasurementReadTooLarge) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "detail": {
                    "code": "raw_window_too_large",
                    "message": RAW_WINDOW_TOO_LARGE_MESSAGE,
                    "max_readings": RAW_READING_CAP,
                }
            },
            headers={"Cache-Control": "no-store"},
        )

    from app.services.clinical_text import CLINICAL_TEXT_MESSAGE, ClinicalTextTooLarge

    @app.exception_handler(ClinicalTextTooLarge)
    async def _clinical_text_too_large(request: Request, exc: ClinicalTextTooLarge) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "detail": {"code": "clinical_text_too_large", "message": CLINICAL_TEXT_MESSAGE}
            },
            headers={"Cache-Control": "no-store"},
        )

    from app.schemas.foreground import KMS_BUSY_CODE, KMS_BUSY_MESSAGE, kms_busy_headers
    from app.security.kms import KMSBusy

    @app.exception_handler(KMSBusy)
    async def _kms_busy(request: Request, exc: KMSBusy) -> JSONResponse:
        """A key-service refusal is a retryable 503, never a 401/403, so no client ends
        a session, wipes a vault or drops a queued capture on it."""
        request.state.failure = describe(exc)  # what the operator's list of recent errors names
        return JSONResponse(
            status_code=503,
            content={"detail": {"code": KMS_BUSY_CODE, "message": KMS_BUSY_MESSAGE}},
            headers=kms_busy_headers(exc.retry_after_seconds),
        )

    from app.services.catalogue_budget import CatalogueBusy, catalogue_busy_body

    @app.exception_handler(CatalogueBusy)
    async def _catalogue_busy(request: Request, exc: CatalogueBusy) -> JSONResponse:
        request.state.failure = describe(exc)
        return JSONResponse(
            status_code=503,
            content=catalogue_busy_body(),
            headers={"Retry-After": "1", "Cache-Control": "no-store"},
        )

    from parser_runner.contract import ParserCode, ParserFailure, failure_status

    @app.exception_handler(ParserFailure)
    async def _parser_refusal(request: Request, exc: ParserFailure) -> JSONResponse:
        request.state.failure = describe(exc)
        code = exc.code
        status = failure_status(code)
        headers = (
            {"Retry-After": "1" if code == ParserCode.parser_busy else "5"}
            if status == 503
            else None
        )
        return JSONResponse(
            {"detail": code.value if status == 422 else exc.detail},
            status_code=status,
            headers=headers,
        )

    @app.exception_handler(MeasurementDataUnreadable)
    async def _measurement_data_unreadable(
        request: Request, exc: MeasurementDataUnreadable
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"detail": {"code": "measurement_data_unreadable"}},
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(SleepDataUnreadable)
    async def _sleep_data_unreadable(request: Request, exc: SleepDataUnreadable) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"detail": {"code": "sleep_data_unreadable"}},
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(LockedPrivateEpochError)
    @app.exception_handler(PrivateSlotUnavailableError)
    async def _private_key_required(
        request: Request, exc: PrivateSlotUnavailableError | LockedPrivateEpochError
    ) -> JSONResponse:
        """A read of one private entry, not a list that leaves it out: the same answer
        ``open_family_cipher`` gives, for ciphers opened without its block."""
        family_id = request_grant_family_id()
        if family_id is None:
            raise exc
        refusal = vault_private_key_required_exception(family_id=family_id)
        return JSONResponse(
            {"detail": refusal.detail}, status_code=refusal.status_code, headers=refusal.headers
        )

    @app.exception_handler(Exception)
    async def _json_internal_error(request: Request, exc: Exception) -> JSONResponse:
        """An unhandled exception becomes a JSON 500 instead of Starlette's ``text/plain``
        one. The web client reads a non-JSON 5xx as an edge/proxy page (server unreachable)
        and a JSON one as the API answering with a failure, so the app's own 500 must be
        JSON to be reported as an error rather than as "offline". ServerErrorMiddleware
        re-raises after sending this; the outer access boundary records only the exception
        class and frame locations, keeping request secrets out of Uvicorn tracebacks.
        It is sent from outside SecurityHeadersMiddleware,
        so it stamps the same baseline headers itself."""
        response = JSONResponse(status_code=500, content={"detail": "Internal Server Error"})
        _stamp_security_headers(response.headers, request.url.path, status_code=500)
        return response

    from app.services.measurement_units import MeasurementRefusal

    @app.exception_handler(MeasurementRefusal)
    async def _measurement_refusal(request: Request, exc: MeasurementRefusal) -> JSONResponse:
        from app.schemas.measurement_reference import MeasurementRefusalOut

        detail = MeasurementRefusalOut.model_validate(exc.detail).model_dump(exclude_unset=True)
        return JSONResponse(
            status_code=422, content={"detail": detail}, headers={"Cache-Control": "no-store"}
        )

    @app.exception_handler(RequestValidationError)
    async def _json_safe_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Drop each error's ``input`` so passwords and other submitted secrets never echo
        in a 422, including secrets nested in an oversized list. Keep field locations,
        messages and context so clients can explain the failure. Python's ``json`` module
        parses ``NaN``/``Infinity`` but refuses to emit them; sanitise non-finite floats in
        the remaining context so rejected values cannot turn their own 422 into a 500.
        (The /api/v1 sub-app has its own handler and is unaffected.)
        """
        from app.schemas.measurement_reference import measurement_refusal_from_errors

        refusal = measurement_refusal_from_errors(exc.errors())
        if refusal is not None:
            return JSONResponse(
                status_code=422, content={"detail": refusal}, headers={"Cache-Control": "no-store"}
            )
        # A malformed typed onset age answers the record writer's own structured
        # refusal (never the submitted value), scoped to exactly those body fields.
        from app.services.record_onset import ONSET_REFUSAL
        from app.services.record_onset import RESERVED_KEYS as _ONSET_KEYS

        # Only when onset is the ONLY problem: any other error keeps the ordinary 422 list.
        errors = exc.errors()
        if errors and all(
            len(error.get("loc", ())) >= 2
            and error["loc"][0] == "body"
            and error["loc"][1] in _ONSET_KEYS
            for error in errors
        ):
            return JSONResponse(
                status_code=422,
                content={"detail": ONSET_REFUSAL},
                headers={"Cache-Control": "no-store"},
            )
        if request.headers.get("x-session-transport") == "browser" and request.url.path.startswith(
            ("/auth/", "/admin/auth/")
        ):
            return JSONResponse(
                status_code=422,
                content={
                    "detail": {
                        "code": "invalid_request",
                        "message": "The sign-in request could not be accepted.",
                    }
                },
            )
        return JSONResponse(
            status_code=422,
            content={
                "detail": jsonable_encoder(
                    [
                        {key: value for key, value in error.items() if key != "input"}
                        for error in exc.errors()
                    ],
                    custom_encoder={
                        float: lambda v: v if math.isfinite(v) else repr(v),
                    },
                )
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def retry_http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code == 429:
            return rate_limit_response(exc)
        if exc.status_code >= 500:
            request.state.failure = describe(exc)
        return await http_exception_handler(request, exc)

    app.include_router(api_router)
    from app.api.record_explanations import router as record_explanations_router

    app.include_router(record_explanations_router)
    from app.api.erasure import router as erasure_router

    app.include_router(erasure_router)
    # The public developer API data plane — a SEPARATE FastAPI
    # instance with its own direct OpenAPI contract, separate from the internal
    # client contract. The outer guard denies HTTP docs even with dev registration.
    app.mount("/api/v1", api_v1)
    original_openapi = app.openapi

    def session_openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        schema = original_openapi()
        try:
            register_session_schemas(schema)
        except ValueError:
            app.openapi_schema = None
            raise
        return schema

    app.openapi = session_openapi  # type: ignore[method-assign]
    return app


app = create_app()
