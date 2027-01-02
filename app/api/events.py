"""Server-Sent Events stream for real-time UI updates.

Clients open one ``GET /events`` stream (EventSource). The server forwards tiny
"this resource changed, refetch it" hints for the account and its CURRENT families.
One-directional and auto-reconnecting — the right shape for "tell me when to refetch"
without polling or the weight of WebSockets.

Admission: EventSource can't send an Authorization header, so the stream
credential rides the query string, where a proxy may log it. The client therefore mints a
**one-use opaque ticket** with the authenticated ``POST /events/ticket`` (normal bearer)
and opens ``GET /events?ticket=…``. The server stores only the ticket's purpose hash,
bound to the caller's live session (``app/services/sse_tickets.py``); admission consumes
it at most once within 60 seconds and only while that session is still current. Every
reconnect mints a new ticket. ``?token=`` and every JWT are refused with one fixed answer,
never a session end.

Open streams: before forwarding any hint, and on each 20-second heartbeat whatever the
traffic, a short fresh session repeats the shared session check and intersects the
admitted families with the CURRENT memberships; a removed family's channel is detached and
its queued hints are dropped. That one session also carries the restore/replay fence (its
transaction's ``after_begin`` gate), so a check costs one session, not two; a fence refusal
ends the stream with one ``event: recovery`` frame. A new family closes the stream after a
``profile`` hint, so the client reloads ``/me`` and reconnects with a fresh scope. A stream
that was open while this process lost Redis ends once Redis is back, so its client
reconnects and refetches what it missed. Each heartbeat is a real ``ping`` event, not an
SSE comment: a browser never shows the page a comment, so the page could not tell a quiet
stream from a dead one. No SQL
connection is held while a byte is sent or while the stream waits.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.config import get_settings
from app.db import get_session
from app.deps import CurrentUser, get_current_user
from app.realtime import EVENT_ORIGIN, channel_for, get_subscriber, user_channel
from app.schemas import SSETicket
from app.services import sse_tickets
from app.services.sessions import SessionAuthority, session_policy

router = APIRouter(tags=["events"])

_HEARTBEAT_SECONDS = 20.0
# Every admission/issuance answer, the stream included: never cached, keyed by credential.
_NO_STORE = {"Cache-Control": "no-store, private", "Vary": "Authorization, Cookie"}
_REFUSAL = {
    "code": "sse_ticket_invalid",
    "message": "Event stream unavailable. Reconnect to try again.",
}
_UNAVAILABLE = {
    "code": "realtime_unavailable",
    "message": "Live updates are unavailable. Try again shortly.",
}
_STORE_ERRORS = (DBAPIError, PoolTimeoutError, OSError, TimeoutError)
# A published hint is ``{"resource": <key>}`` or ``{"resource": <key>, "family_id": <uuid>}``, the
# second with an optional ``"origin": <32 hex>`` (app/realtime.py).
_RESOURCE = re.compile(r"[a-z][a-z0-9-]{0,63}")
_PING_FRAME = "event: ping\ndata: {}\n\n"
_PROFILE_HINT = json.dumps({"resource": "profile"})

_TICKET_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"description": "The fixed event-stream refusal (`sse_ticket_invalid`)."},
    503: {"description": "Live updates are unavailable (`realtime_unavailable`); retry later."},
}


def _clock() -> float:
    """The heartbeat's monotonic clock (tests move it to prove a busy queue cannot postpone
    the authority check)."""
    return asyncio.get_running_loop().time()


def _refused() -> HTTPException:
    """One fixed answer for every refused admission; it never echoes the input and is
    never a session end (``session_refused``)."""
    return HTTPException(status.HTTP_401_UNAUTHORIZED, dict(_REFUSAL), headers=dict(_NO_STORE))


def _unavailable() -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        dict(_UNAVAILABLE),
        headers={**_NO_STORE, "Retry-After": "5"},
    )


def _authority(current: CurrentUser) -> SessionAuthority | None:
    """The caller's validated session binding as scalars, or None without one
    (a PAT cannot mint)."""
    if current.session_id is None or current.device_id is None or current.device_epoch is None:
        return None
    policy = session_policy(get_settings(), "user")
    return SessionAuthority(
        session_id=current.session_id,
        user_id=current.user_id,
        device_id=current.device_id,
        device_epoch=current.device_epoch,
        token_version=current.token_version,
        realm="user",
        region=policy.region,
        issuer=policy.issuer,
        audience=policy.audience,
        deployment_epoch=policy.deployment_epoch,
        browser_context_id=current.browser_context_id,
        browser_epoch=current.browser_epoch,
    )


@router.post("/events/ticket", responses=_TICKET_RESPONSES)
async def events_ticket(
    response: Response,
    current: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> SSETicket:
    """Mint a one-use, 60-second ticket for opening ``GET /events``.

    Authenticated with the normal bearer, so the access token never touches a query
    string. The server keeps only the ticket's hash, bound to this live session, and
    commits it before answering; a lost answer simply means minting another.
    """
    response.headers.update(_NO_STORE)
    authority = _authority(current)
    if authority is None:
        raise _unavailable()
    try:
        issued = await sse_tickets.issue_ticket(session, authority=authority)
        await session.commit()
    except sse_tickets.TicketRefused:
        await session.rollback()
        raise _refused() from None
    except _STORE_ERRORS:
        await session.rollback()
        raise _unavailable() from None
    return SSETicket(ticket=issued.ticket)


async def _admit(raw: str, device_header: str | None) -> sse_tickets.StreamGrant:
    """Spend the ticket in a dedicated short session, committed before any byte streams."""
    __tracebackhide__ = True
    try:
        async with db.SessionLocal() as session:
            db.ordinary_session(session)
            try:
                grant = await sse_tickets.consume_ticket(
                    session, presented=raw, device_header=device_header
                )
                await session.commit()
            except BaseException:
                await session.rollback()
                raise
    except sse_tickets.TicketRefused:
        raise _refused() from None
    except _STORE_ERRORS:
        raise _unavailable() from None
    return grant


async def _current_scope(
    grant: sse_tickets.StreamGrant,
) -> sse_tickets.StreamState | tuple[str, int] | None:
    """One fresh shared check. Its transaction runs the restore/replay fence before any
    statement (``RestoreGuardedSession``'s ``after_begin``), so a refused fence comes back
    as ``(code, retry_after)`` for the stream's recovery frame; None ends the stream
    (authority over, or a store failure — fail closed). The session is closed before this
    returns."""
    from app.services.erasure.restore import (
        RestoreGateBusyError,
        RestoreReplayPendingError,
        bounded_connection,
    )

    try:
        async with db.SessionLocal() as session:
            db.ordinary_session(session)
            await bounded_connection(session)
            return await sse_tickets.current_stream_scope(session, grant=grant)
    except RestoreReplayPendingError:
        return (RestoreReplayPendingError.code, RestoreReplayPendingError.retry_after_seconds)
    except RestoreGateBusyError:
        return (RestoreGateBusyError.code, RestoreGateBusyError.retry_after_seconds)
    except (sse_tickets.StreamEnded, *_STORE_ERRORS):
        return None


def _hint(data: object) -> tuple[str, uuid.UUID | None, str | None] | None:
    """A canonical hint, or None for anything else Redis carried (never passed through)."""
    try:
        event = json.loads(data) if isinstance(data, (str, bytes)) else None
    except ValueError:
        return None
    if not isinstance(event, dict) or "resource" not in event:
        return None
    if not set(event) <= {"resource", "family_id", "origin"}:
        return None
    resource, family = event["resource"], event.get("family_id")
    origin = event.get("origin")
    if origin is not None and (
        not isinstance(origin, str) or EVENT_ORIGIN.fullmatch(origin) is None or family is None
    ):
        return None
    if not isinstance(resource, str) or _RESOURCE.fullmatch(resource) is None:
        return None
    if family is None:
        return resource, None, None
    try:
        family_id = uuid.UUID(family) if isinstance(family, str) else None
    except ValueError:
        return None
    if family_id is None or str(family_id) != family:
        return None
    return resource, family_id, origin


def _recovery_frame(refusal: tuple[str, int]) -> str:
    code, retry_after = refusal
    return (
        "event: recovery\ndata: "
        + json.dumps({"code": code, "retry_after_seconds": retry_after}, separators=(",", ":"))
        + "\n\n"
    )


async def _stream_recovery_refusal() -> tuple[str, int] | None:
    """Short current restore/replay check at stream open, before the ticket is spent
    (live checks ride ``_current_scope``'s own transaction).
    Its checkout is bounded (``bounded_connection``) and the session is closed before this
    returns, so no connection, advisory lock or recovery exemption crosses an idle wait,
    a ``yield`` or a backpressured send."""
    from app.services.erasure.restore import (
        RestoreGateBusyError,
        RestoreReplayPendingError,
        assert_restore_ready,
    )

    try:
        async with db.SessionLocal() as session:
            db.ordinary_session(session)
            await assert_restore_ready(session)
    except RestoreReplayPendingError:
        return (RestoreReplayPendingError.code, RestoreReplayPendingError.retry_after_seconds)
    except RestoreGateBusyError:
        return (RestoreGateBusyError.code, RestoreGateBusyError.retry_after_seconds)
    return None


@router.get("/events", responses=_TICKET_RESPONSES)
async def events(
    request: Request,
    ticket: str | None = Query(
        default=None,
        description="One-use 43-character base64url ticket from POST /events/ticket.",
    ),
    origin: str | None = Query(
        default=None,
        description="This tab's random id (32 hex characters), the one it sends as "
        "X-Event-Origin on its writes. Hints its own writes cause then carry `own: true`.",
    ),
) -> StreamingResponse:
    # Raw query items, not the parsed parameter: a duplicate ``ticket`` or any ``token``
    # (an old client, or a JWT) is the fixed refusal before any lookup.
    params = request.query_params
    tickets_given = params.getlist("ticket")
    if "token" in params or len(tickets_given) != 1:
        raise _refused()
    raw = tickets_given[0]
    tab = params.get("origin")
    try:
        sse_tickets.hash_ticket(raw)
    except sse_tickets.TicketRefused:
        raise _refused() from None
    from app.services.erasure.restore import RestoreGateBusyError, RestoreReplayPendingError

    redis = getattr(request.app.state, "redis", None)
    if redis is None:
        raise _unavailable()
    # Before headers and before the ticket is spent: the ordinary 409/503 refusal shape.
    try:
        refusal = await _stream_recovery_refusal()
    except _STORE_ERRORS:
        raise _unavailable() from None
    if refusal is not None:
        raise (
            RestoreReplayPendingError()
            if refusal[0] == RestoreReplayPendingError.code
            else RestoreGateBusyError()
        )
    grant = await _admit(raw, request.headers.get("x-device-id"))

    # ONE Redis pub/sub connection per process, shared by every stream (the manager
    # demultiplexes mm:events:* to a per-stream queue) — not one connection per client.
    subscriber = get_subscriber(redis)
    await subscriber.ready()  # no SQL connection is held here

    async def stream() -> AsyncIterator[str]:
        active = set(grant.family_ids)
        registered = [user_channel(grant.authority.user_id)]
        registered += [channel_for(family_id) for family_id in sorted(active, key=str)]
        queue = subscriber.register(registered)
        try:
            yield ": connected\n\n"
            yield _PING_FRAME  # at once: proof to the page that this connection delivers
            heartbeat_at = _clock() + _HEARTBEAT_SECONDS
            while True:
                if await request.is_disconnected():
                    break
                data: str | None
                try:
                    # Event traffic must not postpone the heartbeat's authority check.
                    data = await asyncio.wait_for(
                        queue.get(), timeout=max(0, heartbeat_at - _clock())
                    )
                    if data is None:
                        break  # hints were lost while Redis was away: reconnect and refetch
                except TimeoutError:
                    data = None
                beat = data is None or _clock() >= heartbeat_at
                hint = _hint(data) if data is not None else None
                if data is not None and hint is None:
                    continue  # malformed or extra-key envelope: never leaves the server
                state = await _current_scope(grant)
                if state is None:
                    break  # authority over, or the store failed after headers: fail closed
                if isinstance(state, tuple):
                    yield _recovery_frame(state)
                    break
                removed = active - state.family_ids
                if removed:
                    gone = [channel_for(family_id) for family_id in removed]
                    subscriber.unregister(gone, queue)
                    registered = [ch for ch in registered if ch not in gone]
                    active -= removed
                if state.added or state.family_ids - active:
                    # A family outside this grant (or one removed and re-added): reload /me
                    # and reconnect with a fresh ticket and scope.
                    yield f"data: {_PROFILE_HINT}\n\n"
                    break
                if beat:
                    heartbeat_at = _clock() + _HEARTBEAT_SECONDS
                if hint is None:
                    yield _PING_FRAME  # keep the connection alive through proxies
                    continue
                resource, family_id, origin = hint
                if family_id is None and resource == "memberships":
                    yield f"data: {_PROFILE_HINT}\n\n"
                    break
                if family_id is not None and family_id not in active:
                    continue  # a removed family's hint, already queued: dropped
                envelope: dict[str, str | bool] = {"resource": resource}
                if family_id is not None:
                    envelope["family_id"] = str(family_id)
                if origin is not None and origin == tab:
                    envelope["own"] = True  # never the id itself: other members read this too
                yield f"data: {json.dumps(envelope)}\n\n"
        finally:
            subscriber.unregister(registered, queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={**_NO_STORE, "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )
