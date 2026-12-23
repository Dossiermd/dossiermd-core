# app/api/inbound_webhook.py

"""Postmark inbound-mail webhook — an entry point for Email in.

An unauthenticated write surface, and Postmark cannot sign its requests (basic auth only).
So the transport guard is basic auth compared in constant time plus an OPTIONAL source-IP
allowlist (empty by default), matched against the client address the configured proxy mode
resolves; a request whose address that mode cannot verify never matches. The REAL guard is
that trust is decided later, from the message itself: our own DKIM check against the owner's
trusted senders, and the secret address token. A forged POST therefore gets no further than an
ordinary email to that address would: a held, unread "unknown sender" item.

Retry semantics (Postmark retries on any non-2xx): accepted, duplicate AND dropped mail all
answer 200 — never make Postmark retry mail we will never accept — while a transient failure
(the database, the blob store) answers a generic 500 so the delivery is retried; the core's
dedup makes the retry safe.

This path is EXEMPT from ``PublicBodyCapMiddleware``'s 512 KiB cap (a 25 MB attachment arrives
as ~35 MB of JSON); it enforces ``DM_INBOUND_WEBHOOK_MAX_MB`` itself, streaming, before any
parsing. Logs never carry addresses, subjects or content — only an exception class name.
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.deps import get_redis
from app.models.inbound_mail import InboundVia
from app.security.kms import KMSBusy
from app.services.feature_flags import feature_may_be_enabled
from app.services.inbound_mail.addresses import recipient_addresses
from app.services.inbound_mail.gate import postmark_configured
from app.services.inbound_mail.health import note_drops
from app.services.inbound_mail.receive import receive_message
from app.services.ratelimit import client_identity
from app.services.secops import SignalKind, emit

logger = logging.getLogger("mm.inbound_webhook")

router = APIRouter(prefix="/webhooks/inbound-mail", tags=["email-in"])

#: Exempted from the public body cap by exact match in ``app/main.py``.
POSTMARK_PATH = "/webhooks/inbound-mail/postmark"
BASIC_REALM = "dossiermd-inbound"
_RECIPIENT_LISTS = ("ToFull", "CcFull", "BccFull")


def _authorized(header: str, user: str, password: str) -> bool:
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic" or not value.strip():
        return False
    try:
        decoded = base64.b64decode(value.strip(), validate=True).decode("utf-8")
    except ValueError:  # invalid base64, non-ASCII input or invalid decoded UTF-8
        return False
    got_user, sep, got_password = decoded.partition(":")
    if not sep:
        return False
    user_ok = hmac.compare_digest(got_user.encode(), user.encode())
    password_ok = hmac.compare_digest(got_password.encode(), password.encode())
    return user_ok and password_ok


async def _read_capped(request: Request, max_bytes: int) -> bytes:
    declared = request.headers.get("content-length", "").lstrip("0")
    cap = str(max_bytes)
    # Compare decimal strings without int(): a hostile long header exceeds Python's
    # integer-conversion digit limit, even when it is mostly leading zeroes.
    if (
        declared.isascii()
        and declared.isdigit()
        and (len(declared) > len(cap) or (len(declared) == len(cap) and declared > cap))
    ):
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "message too large")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "message too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _recipients(payload: dict[str, Any]) -> list[str]:
    out: dict[str, None] = {}

    def add(value: Any) -> None:
        if isinstance(value, str):
            for address in recipient_addresses(value):
                out.setdefault(address, None)

    add(payload.get("OriginalRecipient"))
    add(payload.get("To"))
    for key in _RECIPIENT_LISTS:
        entries = payload.get(key)
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict):
                    add(entry.get("Email"))
    return list(out)


@router.post("/postmark")
async def postmark_inbound(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> dict[str, str]:
    response.headers["cache-control"] = "no-store"
    s = get_settings()
    if not postmark_configured(s) or not await feature_may_be_enabled(session, "email_in"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "feature not available")
    if s.inbound_postmark_ips and client_identity(request).ip not in set(s.inbound_postmark_ips):
        emit(SignalKind.WEBHOOK_FORGED, request=request, attrs={"provider": "postmark"})
        raise HTTPException(status.HTTP_403_FORBIDDEN, "forbidden")
    if not _authorized(
        request.headers.get("authorization", ""),
        s.inbound_postmark_user,
        s.inbound_postmark_password.get_secret_value(),
    ):
        emit(SignalKind.WEBHOOK_FORGED, request=request, attrs={"provider": "postmark"})
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "unauthorized",
            headers={"WWW-Authenticate": f'Basic realm="{BASIC_REALM}"'},
        )
    try:
        body = await _read_capped(request, s.inbound_webhook_max_mb * 1024 * 1024)
    except HTTPException:
        await note_drops(redis, ["too_large"])
        raise
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "body is not JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "body is not a JSON object")
    raw = payload.get("RawEmail")
    if not isinstance(raw, str) or not raw:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "RawEmail missing — turn on RawEmailEnabled for this Postmark server's inbound stream",
        )
    try:
        raw_bytes = raw.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "RawEmail is not valid UTF-8") from exc
    recipients = _recipients(payload)
    if not recipients:
        await note_drops(redis, ["unknown_address"])
        return {"status": "ok"}
    try:
        await receive_message(session, redis, raw_bytes, recipients, InboundVia.postmark)
    except KMSBusy:
        # A retryable 503 + Retry-After (the central handler), never an acceptance and
        # never a 500. Nothing for the refused family committed; the sender's redelivery
        # dedups against any family that did.
        raise
    except Exception as exc:
        logger.error("postmark inbound webhook failed: %s", type(exc).__name__)
        # An unhandled failure is logged by the ASGI server with its exception text.
        # Handle it here so content cannot escape in a traceback; 500 still retries.
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "Internal Server Error"
        ) from None
    return {"status": "ok"}
