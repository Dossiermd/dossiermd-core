"""The canonical capability calls for functional tests.

The token-URL and raw-body transports are retired (they answer a fixed 410). Tests
that exercise a domain through a mailed or copied link use these helpers instead: each
opens the raw token exactly as the browser does (``POST /capabilities/open``, never
consuming it) and acts with ``X-Capability-Handle``.

Every helper returns the FINAL ``httpx.Response``. When the open itself is refused (an
unknown, expired, revoked or used authority), that refusal is returned unchanged — the
uniform 404 ``capability_unavailable`` (or a 429/503) — so a test can assert it directly.
Nothing here forges a handle, patches a resolver or reads a store: the default functional
``client`` routes ``/capabilities/*`` and the invitation paths to a real handle-store double
(``tests/conftest.py``).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx

from tests.device_sharing import RECIPIENT_PAGE

HANDLE = "X-Capability-Handle"
PAGE = {RECIPIENT_PAGE: "1"}


async def open_capability(client: httpx.AsyncClient, purpose: str, token: str) -> httpx.Response:
    return await client.post("/capabilities/open", json={"purpose": purpose, "token": token})


async def handle_headers(
    client: httpx.AsyncClient, purpose: str, token: str, **extra: str
) -> dict[str, str] | httpx.Response:
    """``{"X-Capability-Handle": …, **extra}``, or the refused open response."""
    opened = await open_capability(client, purpose, token)
    if opened.status_code != 200:
        return opened
    return {HANDLE: opened.json()["handle"], **extra}


async def _act(
    client: httpx.AsyncClient,
    purpose: str,
    token: str,
    path: str,
    *,
    json: Any = None,
    headers: dict[str, str] | None = None,
    password: str | None = None,
    **kwargs: Any,
) -> httpx.Response:
    extra = dict(headers or {})
    if password is not None:
        extra["X-Share-Password"] = password
    opened = await handle_headers(client, purpose, token, **extra)
    if isinstance(opened, httpx.Response):
        return opened
    return await client.post(path, json={} if json is None else json, headers=opened, **kwargs)


# --- report / document / intake / gift / support / sender ------------------------------


async def report_meta(client, token: str) -> httpx.Response:  # type: ignore[no-untyped-def]
    return await _act(client, "report", token, "/capabilities/report/meta")


async def read_page(client, purpose: str, handle: str, password: str | None = None):  # type: ignore[no-untyped-def]
    """What a recipient sees for an opened link: the sealed copy, opened on their page."""
    sent = {HANDLE: handle, **PAGE}
    if password is not None:
        sent["X-Share-Password"] = password
    return await client.post(f"/capabilities/{purpose}/sealed", json={}, headers=sent)


async def report_content(client, token: str, *, password: str | None = None) -> httpx.Response:  # type: ignore[no-untyped-def]
    path = "/capabilities/report/sealed"
    return await _act(client, "report", token, path, password=password, headers=PAGE)


async def document_meta(client, token: str) -> httpx.Response:  # type: ignore[no-untyped-def]
    return await _act(client, "document", token, "/capabilities/document/meta")


async def document_content(client, token: str, *, password: str | None = None) -> httpx.Response:  # type: ignore[no-untyped-def]
    path = "/capabilities/document/sealed"
    return await _act(client, "document", token, path, password=password, headers=PAGE)


async def intake_meta(client, token: str) -> httpx.Response:  # type: ignore[no-untyped-def]
    return await _act(client, "intake", token, "/capabilities/intake/meta")


async def intake_catalog(client, token: str, *, password: str | None = None) -> httpx.Response:  # type: ignore[no-untyped-def]
    return await _act(client, "intake", token, "/capabilities/intake/catalog", password=password)


async def intake_submit(  # type: ignore[no-untyped-def]
    client,
    token: str,
    body: Any,
    *,
    password: str | None = None,
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
) -> httpx.Response:
    extra = dict(headers or {})
    if password is not None:
        extra["X-Share-Password"] = password
    opened = await handle_headers(client, "intake", token, **extra)
    if isinstance(opened, httpx.Response):
        return opened
    if content is not None:
        return await client.post(
            "/capabilities/intake/submit",
            content=content,
            headers={"content-type": "application/json", **opened},
        )
    return await client.post("/capabilities/intake/submit", json=body, headers=opened)


async def gift_meta(client, token: str) -> httpx.Response:  # type: ignore[no-untyped-def]
    return await _act(client, "gift", token, "/capabilities/gift/meta")


async def gift_claim(  # type: ignore[no-untyped-def]
    client, token: str, family_id: str, headers: dict[str, str]
) -> httpx.Response:
    return await _act(
        client,
        "gift",
        token,
        "/capabilities/gift/claim",
        json={"family_id": str(family_id)},
        headers=headers,
    )


async def support_thread(client, token: str) -> httpx.Response:  # type: ignore[no-untyped-def]
    return await _act(client, "support", token, "/capabilities/support/thread")


async def support_reply(client, token: str, body: dict[str, Any]) -> httpx.Response:  # type: ignore[no-untyped-def]
    return await _act(client, "support", token, "/capabilities/support/messages", json=body)


async def support_close(client, token: str) -> httpx.Response:  # type: ignore[no-untyped-def]
    return await _act(client, "support", token, "/capabilities/support/close")


async def confirm_sender(client, token: str) -> httpx.Response:  # type: ignore[no-untyped-def]
    return await _act(
        client, "sender_confirmation", token, "/capabilities/sender_confirmation/confirm"
    )


async def verify_email_link(  # type: ignore[no-untyped-def]
    client, token: str, *, password: str | None = None, headers: dict[str, str] | None = None
) -> httpx.Response:
    body = {} if password is None else {"password": password}
    return await _act(
        client,
        "verify_email",
        token,
        "/capabilities/verify_email/confirm",
        json=body,
        headers=headers,
    )


# --- invitations ------------------------------------------------------------------------


async def invite_preview(client, token: str) -> httpx.Response:  # type: ignore[no-untyped-def]
    """The accept page's preview (replaces ``GET /invitations/lookup?token=``). An unknown
    or spent token is the open's uniform 404, never ``{"valid": false}``."""
    return await _act(client, "invite", token, "/capabilities/invite/preview")


async def invite_email(client, token: str) -> str | None:  # type: ignore[no-untyped-def]
    preview = await invite_preview(client, token)
    return preview.json().get("email") if preview.status_code == 200 else None


async def invite_post(  # type: ignore[no-untyped-def]
    client, path: str, token: str, body: dict[str, Any], headers: dict[str, str] | None = None
) -> httpx.Response:
    """POST ``body`` (without any raw token) to a handle-based invitation route —
    ``/auth/register-and-accept``, ``/auth/register-and-graduate``,
    ``/invitations/accept/start``, ``/auth/invitations/verify`` or
    ``/capabilities/invite/accept`` — with the opened offer (or proof) as the header."""
    clean = {k: v for k, v in body.items() if k not in ("token", "invite_token")}
    return await _act(client, "invite", token, path, json=clean, headers=headers)


async def invite_accept(  # type: ignore[no-untyped-def]
    client,
    token: str,
    *,
    headers: dict[str, str],
    challenge_id: str | None = None,
    code: str | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {}
    if challenge_id is not None:
        body["challenge_id"] = str(challenge_id)
    if code is not None:
        body["code"] = code
    return await invite_post(client, "/capabilities/invite/accept", token, body, headers)


# --- mail -------------------------------------------------------------------------------


_FRAGMENT_LINK = re.compile(r"https?://[^\s\"'<>]+#token=[^\s\"'<>&]+")


def fragment_token(url: str) -> str:
    """The raw token of a fragment capability link (``…/landing#token=…``)."""
    parts = urlsplit(url)
    assert not parts.query, "a capability link never carries a query"
    return parse_qs(parts.fragment)["token"][0]


def mailed_link_tokens(text: str, landing: str) -> list[str]:
    """Every fragment capability token for ``landing`` (e.g. ``/verify-email``) in ``text``."""
    return [
        fragment_token(url) for url in _FRAGMENT_LINK.findall(text) if urlsplit(url).path == landing
    ]


async def issue_reset_token(user_id: Any) -> str:
    """The token of a live reset link for ``user_id``, without the mail: minted and recorded
    as ``deliver_reset_mail`` does it."""
    from app.db import SessionLocal
    from app.models.user import User
    from app.security.tokens import create_token, decode_token
    from app.services.password_reset import record_reset_authority
    from app.services.password_reset_hold import email_fingerprint, password_fingerprint

    async with SessionLocal() as session:
        user = await session.get(User, user_id)
        assert user is not None
        token = create_token(
            str(user.id),
            "reset",
            token_version=user.token_version,
            jti=uuid4().hex,
            pwf=password_fingerprint(user),
            em=email_fingerprint(user.email),
        )
        await record_reset_authority(
            session, user=user, token=token, claims=decode_token(token, expected_type="reset")
        )
        await session.commit()
    return token


async def reset_password(client, token: str, new_password: str) -> httpx.Response:  # type: ignore[no-untyped-def]
    """A reset link's completion: open the fragment token, then confirm with the handle."""
    return await _act(
        client, "reset", token, "/capabilities/reset/confirm", json={"new_password": new_password}
    )
