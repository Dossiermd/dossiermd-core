# tests/test_inbound_webhook.py

"""The hosted Email-in entry point: Postmark's inbound webhook.

Postmark cannot sign requests, so the transport guard is basic auth + a source-IP allowlist —
and the real guard is that trust is decided later from the message itself. These tests pin
the transport rules, the retry semantics (200 for anything Postmark should NOT retry, 5xx for
a transient failure), and that this one path — and only this path — escapes the 512 KiB
public-body cap in favour of its own.
"""

from __future__ import annotations

import base64
import hmac
import json
from email.message import EmailMessage

import httpx
import pytest
from sqlalchemy import select

from app.main import app
from app.models.feature_flag import FeatureFlag
from app.models.inbound_mail import InboundMessage, InboundStatus, InboundVia
from tests.edition import hosted
from tests.test_inbound_foundation import auth_header as _auth
from tests.test_inbound_foundation import consent_body, register

URL = "/webhooks/inbound-mail/postmark"
_ENV = {
    "DM_INBOUND_ADDRESS_DOMAIN": "in.dossiermd.test",
    "DM_DEPLOYMENT_REGION": "eu",
    "DM_INBOUND_PROCESSOR_ID": "postmark",
    "DM_INBOUND_PROCESSING_REGION": "us",
    "DM_INBOUND_PROVIDER_RETENTION_DAYS": "7",
    "DM_INBOUND_PROCESSOR_POLICY_VERSION": "2026-10-19-postmark-us-r7-v1",
    "DM_INBOUND_PROCESSOR_ROUTE_ID": "postmark:123:inbound",
    "DM_INBOUND_PROCESSOR_PRIVACY_URL": "https://example.test/privacy/email-in",
    "DM_INBOUND_PROCESSOR_DISCLOSURE": "Synthetic Postmark test processing policy.",
    "DM_INBOUND_POSTMARK_USER": "postmark",
    "DM_INBOUND_POSTMARK_PASSWORD": "pm-secret-0123456789",
}
_EXTRA = ("DM_INBOUND_WEBHOOK_MAX_MB", "DM_INBOUND_POSTMARK_IPS")


def _basic(user: str = "postmark", password: str = "pm-secret-0123456789") -> dict[str, str]:
    raw = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


@pytest.fixture
def postmark_env(monkeypatch):
    from app.config import get_settings

    for key, value in _ENV.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    yield
    for key in (*_ENV, *_EXTRA):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()


def _setenv(monkeypatch, key: str, value: str) -> None:
    from app.config import get_settings

    monkeypatch.setenv(key, value)
    get_settings.cache_clear()


async def _flag_on() -> None:
    import app.db as _db

    async with _db.SessionLocal() as session:
        session.add(FeatureFlag(key="email_in", description="on", default_enabled=True, rules={}))
        await session.commit()


async def _owner(client, email: str) -> tuple[str, str]:
    """Register a user and turn Email in on for them; returns (access token, address)."""
    token = (await register(client, email))["token"]  # the shared helper
    on = await client.post(
        "/me/inbound-address", json=await consent_body(client, token), headers=_auth(token)
    )
    assert on.status_code in (200, 201), on.text
    return token, on.json()["address"]


def _raw(to: str, *, msg_id: str = "<m-1@mail.example.com>", body: str = "See attached.") -> str:
    m = EmailMessage()
    m["From"] = "Maya <maya@example.com>"
    m["To"] = to
    m["Subject"] = "Your results"
    m["Date"] = "Tue, 29 Sep 2026 09:00:00 +0000"
    m["Message-ID"] = msg_id
    m.set_content(body)
    return m.as_bytes().decode("utf-8")


def _payload(raw: str, original: str, *, cc: list[str] | None = None) -> dict:
    return {
        "RawEmail": raw,
        "OriginalRecipient": original,
        "ToFull": [{"Email": original, "Name": ""}],
        "CcFull": [{"Email": e, "Name": ""} for e in (cc or [])],
        "BccFull": [],
    }


async def _messages() -> list[InboundMessage]:
    import app.db as _db

    async with _db.SessionLocal() as session:
        return list((await session.execute(select(InboundMessage))).scalars())


@pytest.mark.asyncio
async def test_404_when_postmark_is_not_configured(client):
    resp = await client.post(URL, json={"RawEmail": "x"}, headers=_basic())
    assert resp.status_code == 404
    assert resp.headers.get("cache-control", "").startswith("no-store")


@pytest.mark.asyncio
async def test_404_when_the_flag_is_off_for_everyone(client, postmark_env):
    # Configured, but no email_in flag row (the seed migration ships it off).
    resp = await client.post(URL, json={"RawEmail": "x"}, headers=_basic())
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_bad_or_missing_credentials_are_401(client, postmark_env):
    await _flag_on()
    for headers in (
        {},
        _basic(password="wrong"),
        _basic(user="nobody"),
        {"Authorization": "Basic %%%"},
    ):
        resp = await client.post(URL, json={"RawEmail": "x"}, headers=headers)
        assert resp.status_code == 401
        assert resp.headers.get("www-authenticate") == 'Basic realm="dossiermd-inbound"'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "credential_bytes",
    [b"\xe9", b"\xc3\xa9", b"\xff", b"YQ", b"bm9jb2xvbg==", b"%%%"],
    ids=["latin1", "utf8", "non-ascii", "bad-padding", "no-colon", "bad-alphabet"],
)
async def test_malformed_raw_auth_header_rejects_without_body_read(
    client, postmark_env, credential_bytes
):
    await _flag_on()
    chunks_read = []

    async def chunks():
        chunks_read.append(True)
        yield b"unread body"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as raw_client:
        resp = await raw_client.post(
            URL, content=chunks(), headers=[(b"authorization", b"Basic " + credential_bytes)]
        )
    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == 'Basic realm="dossiermd-inbound"'
    assert resp.headers.get("cache-control", "").startswith("no-store")
    assert chunks_read == []


@pytest.mark.asyncio
async def test_an_unlisted_source_ip_is_403(client, postmark_env, monkeypatch):
    await _flag_on()
    _setenv(monkeypatch, "DM_INBOUND_POSTMARK_IPS", "203.0.113.9")
    resp = await client.post(URL, json={"RawEmail": "x"}, headers=_basic())
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_an_empty_ip_allowlist_disables_the_ip_check(client, postmark_env, monkeypatch):
    # Empty by default; public ingress forwards client IPs through the trusted edge.
    await _flag_on()
    _setenv(monkeypatch, "DM_INBOUND_POSTMARK_IPS", "")
    resp = await client.post(URL, json={"TextBody": "hi"}, headers=_basic())
    assert resp.status_code == 400  # past the IP and auth checks, stopped by the missing RawEmail


@pytest.mark.asyncio
async def test_a_listed_source_ip_passes(client, postmark_env, monkeypatch):
    await _flag_on()
    _setenv(monkeypatch, "DM_INBOUND_POSTMARK_IPS", "127.0.0.1, 203.0.113.9")
    resp = await client.post(URL, json={"TextBody": "hi"}, headers=_basic())
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_raw_email_is_required(client, postmark_env):
    await _flag_on()
    resp = await client.post(URL, json={"TextBody": "hi"}, headers=_basic())
    assert resp.status_code == 400
    assert "RawEmailEnabled" in resp.json()["detail"]
    bad = await client.post(
        URL, content=b"not json", headers={**_basic(), "content-type": "application/json"}
    )
    assert bad.status_code == 400


@pytest.mark.asyncio
async def test_a_forward_is_stored_for_its_address(client, postmark_env):
    await _flag_on()
    _token, address = await _owner(client, "maya@example.com")
    resp = await client.post(URL, json=_payload(_raw(address), address), headers=_basic())
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "ok"}
    assert resp.headers.get("cache-control", "").startswith("no-store")
    [msg] = await _messages()
    assert msg.via == InboundVia.postmark
    assert msg.status == InboundStatus.received


@pytest.mark.asyncio
async def test_postmark_retry_is_idempotent(client, postmark_env):
    """Postmark retries a delivery it thinks failed; one Inbox item."""
    await _flag_on()
    _token, address = await _owner(client, "retry@example.com")
    body = _payload(_raw(address), address)
    first = await client.post(URL, json=body, headers=_basic())
    second = await client.post(URL, json=body, headers=_basic())
    assert (first.status_code, second.status_code) == (200, 200)
    assert len(await _messages()) == 1


@pytest.mark.asyncio
async def test_an_unknown_address_is_dropped_with_a_200(client, postmark_env):
    await _flag_on()
    stranger = "nobody-zzzzzzzzzzzz@in.dossiermd.test"
    resp = await client.post(URL, json=_payload(_raw(stranger), stranger), headers=_basic())
    assert resp.status_code == 200  # never make Postmark retry mail we will never accept
    assert await _messages() == []


@pytest.mark.asyncio
async def test_our_address_is_found_in_cc(client, postmark_env):
    await _flag_on()
    _token, address = await _owner(client, "cc@example.com")
    body = _payload(_raw("someone@else.example"), "someone@else.example", cc=[address.upper()])
    resp = await client.post(URL, json=body, headers=_basic())
    assert resp.status_code == 200
    assert len(await _messages()) == 1


@pytest.mark.asyncio
async def test_a_body_over_the_webhook_cap_is_413(client, postmark_env, monkeypatch):
    await _flag_on()
    _setenv(monkeypatch, "DM_INBOUND_WEBHOOK_MAX_MB", "1")
    resp = await client.post(
        URL,
        content=json.dumps(_payload("x", "unknown@example.com")).encode() + b" " * (1024 * 1024),
        headers={**_basic(), "content-type": "application/json"},
    )
    assert resp.status_code == 413
    assert resp.headers.get("cache-control", "").startswith("no-store")
    assert await _messages() == []


@pytest.mark.asyncio
async def test_this_path_escapes_the_public_512_kib_cap(client, postmark_env):
    await _flag_on()
    _token, address = await _owner(client, "big@example.com")
    raw = _raw(address, body="x" * (700 * 1024))
    resp = await client.post(URL, json=_payload(raw, address), headers=_basic())
    assert resp.status_code == 200, resp.text
    assert len(await _messages()) == 1


@pytest.mark.asyncio
async def test_other_webhooks_keep_the_public_cap(client):
    resp = await client.post(
        "/webhooks/billing",
        content=b"x" * (600 * 1024),
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 413  # the bypass is for exactly one path


@pytest.mark.asyncio
async def test_a_transient_failure_is_a_500_so_postmark_retries(client, postmark_env, monkeypatch):
    await _flag_on()
    _token, address = await _owner(client, "flaky@example.com")

    async def boom(*args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr("app.api.inbound_webhook.receive_message", boom)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as raw_client:
        resp = await raw_client.post(URL, json=_payload(_raw(address), address), headers=_basic())
    assert resp.status_code == 500
    assert resp.headers.get("cache-control", "").startswith("no-store")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rules, expected",
    [({}, 404), ({"deny": {"countries": ["GB"]}}, 404), ({"allow": {"countries": ["GB"]}}, 400)],
)
async def test_default_off_flag_needs_allow_targets(client, postmark_env, rules, expected):
    import app.db as _db

    async with _db.SessionLocal() as session:
        session.add(FeatureFlag(key="email_in", default_enabled=False, rules=rules))
        await session.commit()
    resp = await client.post(URL, json={"TextBody": "hi"}, headers=_basic())
    assert resp.status_code == expected
    assert resp.headers.get("cache-control", "").startswith("no-store")


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [[], None, "x", 1, {}, {"RawEmail": ""}, {"RawEmail": 1}])
async def test_unknown_payload_shapes_are_400(client, postmark_env, payload):
    await _flag_on()
    resp = await client.post(URL, content=json.dumps(payload), headers=_basic())
    assert resp.status_code == 400
    assert resp.headers.get("cache-control", "").startswith("no-store")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "envelope",
    [
        {},
        {"OriginalRecipient": None},
        {"OriginalRecipient": 1},
        {"OriginalRecipient": []},
        {"OriginalRecipient": " "},
        {"ToFull": None},
        {"ToFull": "unknown@example.com"},
        {"ToFull": {}},
        {"ToFull": []},
        {"ToFull": [None]},
        {"ToFull": [{}]},
        {"ToFull": [{"Email": 1}]},
        {"ToFull": [{"Email": " "}]},
        {"To": None},
        {"To": []},
        {"To": " "},
        {"OriginalRecipient": "unknown@example.com", "CcFull": {}},
        {"OriginalRecipient": "unknown@example.com", "BccFull": [{"Email": None}]},
        {"OriginalRecipient": "unknown@example.com", "ToFull": [1]},
        {"OriginalRecipient": "unknown@example.com", "To": 1},
    ],
)
async def test_malformed_envelope_is_a_200_drop(client, postmark_env, monkeypatch, envelope):
    await _flag_on()

    resp = await client.post(URL, json={"RawEmail": "x", **envelope}, headers=_basic())
    assert resp.status_code == 200
    assert resp.headers.get("cache-control", "").startswith("no-store")
    assert resp.json() == {"status": "ok"}
    assert await _messages() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "envelope",
    [
        {"OriginalRecipient": "unknown@example.com"},
        {"ToFull": [{"Email": "unknown@example.com"}]},
        {"To": "Unknown <unknown@example.com>"},
    ],
)
async def test_valid_unknown_envelope_is_a_200_drop(client, postmark_env, envelope):
    await _flag_on()
    resp = await client.post(URL, json={"RawEmail": "x", **envelope}, headers=_basic())
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert await _messages() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["To", "ToFull"])
async def test_to_only_envelope_receives_without_original_recipient(client, postmark_env, field):
    await _flag_on()
    _token, address = await _owner(client, "to-only@example.com")
    value = "Recipient <" + address.upper() + ">" if field == "To" else [{"Email": address.upper()}]
    resp = await client.post(URL, json={"RawEmail": _raw(address), field: value}, headers=_basic())
    assert resp.status_code == 200
    assert len(await _messages()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    ["(" * 2000 + "x" + ")" * 2000 + " unknown@example.com", "x" * 1025],
    ids=["review-nested-comments", "overlong-to"],
)
async def test_hostile_textual_to_is_a_200_drop_without_receipt(
    client, postmark_env, monkeypatch, text
):
    await _flag_on()
    receipts = []

    async def unexpected_receipt(*args, **kwargs):
        receipts.append(True)
        raise AssertionError("hostile envelope reached receive")

    monkeypatch.setattr("app.api.inbound_webhook.receive_message", unexpected_receipt)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as raw_client:
        resp = await raw_client.post(URL, json={"RawEmail": "x", "To": text}, headers=_basic())
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers.get("cache-control", "").startswith("no-store")
    assert receipts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "x" * 1025,
        "(" * 17 + "x" + ")" * 17 + " unknown@example.com",
        ",".join(f"u{i}@x" for i in range(17)),
    ],
    ids=["length", "comments", "recipient-count"],
)
async def test_textual_to_bounds_are_checked_before_parser(client, postmark_env, monkeypatch, text):
    await _flag_on()
    parses = []

    def unexpected_parse(*args, **kwargs):
        parses.append(True)
        raise AssertionError("out-of-bounds envelope reached parser")

    monkeypatch.setattr("app.services.inbound_mail.addresses.getaddresses", unexpected_parse)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as raw_client:
        resp = await raw_client.post(URL, json={"RawEmail": "x", "To": text}, headers=_basic())
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers.get("cache-control", "").startswith("no-store")
    assert parses == []


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [RecursionError, ValueError, RuntimeError, IndexError])
async def test_textual_to_parser_exceptions_are_a_200_drop(
    client, postmark_env, monkeypatch, caplog, error_type
):
    await _flag_on()
    receipts = []

    def failed_parse(*args, **kwargs):
        raise error_type("fake sensitive parser content")

    async def unexpected_receipt(*args, **kwargs):
        receipts.append(True)
        raise AssertionError("failed parsing reached receive")

    monkeypatch.setattr("app.services.inbound_mail.addresses.getaddresses", failed_parse)
    monkeypatch.setattr("app.api.inbound_webhook.receive_message", unexpected_receipt)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as raw_client:
        resp = await raw_client.post(
            URL, json={"RawEmail": "x", "To": "unknown@example.com"}, headers=_basic()
        )
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers.get("cache-control", "").startswith("no-store")
    assert receipts == []
    assert "fake sensitive parser content" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["OriginalRecipient", "ToFull"])
async def test_structured_recipients_skip_hostile_textual_to(
    client, postmark_env, monkeypatch, field
):
    await _flag_on()
    parses = []

    from app.services.inbound_mail.addresses import getaddresses as real_parse

    def bounded_parse(values, **kwargs):
        parses.extend(values)
        return real_parse(values, **kwargs)

    monkeypatch.setattr("app.services.inbound_mail.addresses.getaddresses", bounded_parse)
    value = (
        "unknown@example.com"
        if field == "OriginalRecipient"
        else [{"Email": "unknown@example.com"}]
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as raw_client:
        resp = await raw_client.post(
            URL, json={"RawEmail": "x", "To": "(" * 2000, field: value}, headers=_basic()
        )
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers.get("cache-control", "").startswith("no-store")
    assert parses and all(v == "unknown@example.com" for v in parses)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "x" * (1024 - len(" <unknown@example.com>")) + " <unknown@example.com>",
        "(" * 16 + "x" + ")" * 16 + " unknown@example.com",
        ",".join(f"u{i}@x" for i in range(16)),
    ],
    ids=["length-boundary", "comment-boundary", "recipient-boundary"],
)
async def test_textual_to_at_each_bound_is_allowed(client, postmark_env, text):
    await _flag_on()
    resp = await client.post(URL, json={"RawEmail": "x", "To": text}, headers=_basic())
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [b'"\xff"', b'{"RawEmail": "\\ud800", "OriginalRecipient":"unknown@example.com"}', b"[" * 2000],
    ids=["invalid-utf8", "surrogate", "deep-json"],
)
async def test_malformed_unicode_or_deep_json_is_400(client, postmark_env, content):
    await _flag_on()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as raw_client:
        resp = await raw_client.post(URL, content=content, headers=_basic())
    assert resp.status_code == 400
    assert resp.headers.get("cache-control", "").startswith("no-store")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        {},
        _basic(password="wrong"),
        _basic(user="nobody"),
        {"Authorization": "Basic /w=="},
        {"Authorization": "Basic bm9jb2xvbg=="},
    ],
)
async def test_auth_rejection_is_no_store(client, postmark_env, headers):
    await _flag_on()
    resp = await client.post(URL, json={"RawEmail": "x"}, headers=headers)
    assert resp.status_code == 401
    assert resp.headers.get("cache-control", "").startswith("no-store")


@pytest.mark.asyncio
async def test_both_credentials_are_compared_even_when_user_is_wrong(
    client, postmark_env, monkeypatch
):
    await _flag_on()
    compare = hmac.compare_digest
    calls = []

    def compared(left, right):
        calls.append((left, right))
        return compare(left, right)

    monkeypatch.setattr("hmac.compare_digest", compared)
    resp = await client.post(URL, json={"RawEmail": "x"}, headers=_basic(user="nobody"))
    assert resp.status_code == 401
    assert calls == [(b"nobody", b"postmark"), (b"pm-secret-0123456789", b"pm-secret-0123456789")]


@pytest.mark.asyncio
async def test_proxy_ip_check_requires_one_verified_assertion(client, postmark_env, monkeypatch):
    await _flag_on()
    _setenv(monkeypatch, "DM_INBOUND_POSTMARK_IPS", "203.0.113.9")
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "client_ip_mode", "caddy")
    monkeypatch.setattr(get_settings(), "trusted_proxy_peers", ["127.0.0.1"])
    from app.services.proxy_peers import ProxyPeerSet

    monkeypatch.setattr(app.state, "client_proxy_peers", ProxyPeerSet(["127.0.0.1"]), raising=False)
    resp = await client.post(
        URL,
        json={"TextBody": "hi"},
        headers={**_basic(), "x-forwarded-for": "203.0.113.9"},
    )
    assert resp.status_code == 400
    rejected = await client.post(
        URL,
        json={"TextBody": "hi"},
        headers={**_basic(), "x-forwarded-for": "203.0.113.9, 198.51.100.1"},
    )
    assert rejected.status_code == 403
    assert rejected.headers.get("cache-control", "").startswith("no-store")


@pytest.mark.asyncio
async def test_our_address_is_found_in_bcc(client, postmark_env):
    await _flag_on()
    _token, address = await _owner(client, "bcc@example.com")
    body = _payload(_raw("someone@else.example"), "someone@else.example")
    body["BccFull"] = [{"Email": " " + address.upper() + " "}]
    resp = await client.post(URL, json=body, headers=_basic())
    assert resp.status_code == 200
    assert len(await _messages()) == 1


@pytest.mark.asyncio
async def test_chunked_body_is_stopped_at_the_webhook_cap(client, postmark_env, monkeypatch):
    await _flag_on()
    _setenv(monkeypatch, "DM_INBOUND_WEBHOOK_MAX_MB", "1")
    chunks_read = []
    body = json.dumps(_payload("x", "unknown@example.com")).encode()

    async def chunks():
        for i in range(4):
            chunks_read.append(i)
            yield body + b" " * (512 * 1024 - len(body)) if i == 0 else b" " * (512 * 1024)

    resp = await client.post(URL, content=chunks(), headers=_basic())
    assert resp.status_code == 413
    assert chunks_read == [0, 1, 2]
    assert resp.headers.get("cache-control", "").startswith("no-store")
    assert await _messages() == []


@pytest.mark.asyncio
async def test_exact_webhook_cap_is_allowed(client, postmark_env, monkeypatch):
    await _flag_on()
    _setenv(monkeypatch, "DM_INBOUND_WEBHOOK_MAX_MB", "1")
    body = json.dumps(_payload("x", "unknown@example.com")).encode()
    resp = await client.post(URL, content=body + b" " * (1024 * 1024 - len(body)), headers=_basic())
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    ["/webhooks/billing", URL + "/", URL + "/extra"]
    # The contact form is a hosted route; the core answers that path as a retired link.
    + (["/shared/contact"] if hosted() else []),
)
async def test_other_public_paths_keep_the_chunked_cap(client, path):
    chunks_read = []

    async def chunks():
        for i in range(3):
            chunks_read.append(i)
            yield b" " * (300 * 1024)

    resp = await client.post(path, content=chunks())
    assert resp.status_code == 413
    assert chunks_read == [0, 1]


@pytest.mark.asyncio
async def test_retired_sender_confirmation_reads_no_chunks(client):
    """The retired confirm-sender path answers 410 before the body cap reads."""
    chunks_read = []

    async def chunks():
        for i in range(3):
            chunks_read.append(i)
            yield b" " * (300 * 1024)

    resp = await client.post("/inbound/confirm-sender", content=chunks())
    assert resp.status_code == 410
    assert chunks_read == []


@pytest.mark.asyncio
async def test_gates_reject_without_reading_the_body(client, postmark_env):
    await _flag_on()
    chunks_read = []

    async def chunks():
        chunks_read.append(True)
        yield b"x" * (600 * 1024)

    resp = await client.post(URL, content=chunks())
    assert resp.status_code == 401
    assert chunks_read == []


@pytest.mark.asyncio
async def test_receive_failure_does_not_escape_with_content(
    client, postmark_env, monkeypatch, caplog
):
    await _flag_on()

    async def boom(*args, **kwargs):
        raise RuntimeError("fake sensitive email content")

    monkeypatch.setattr("app.api.inbound_webhook.receive_message", boom)
    # Default ASGI transport rethrows unhandled failures, like the production server.
    # The webhook must handle the failure so no content-bearing traceback escapes.
    with caplog.at_level("ERROR", logger="mm.inbound_webhook"):
        resp = await client.post(URL, json=_payload("x", "unknown@example.com"), headers=_basic())
    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal Server Error"}
    assert resp.headers.get("cache-control", "").startswith("no-store")
    records = [r for r in caplog.records if r.name == "mm.inbound_webhook"]
    assert len(records) == 1
    assert records[0].getMessage() == "postmark inbound webhook failed: RuntimeError"
    assert records[0].exc_info is None
    assert "fake sensitive email content" not in caplog.text


def test_recipients_are_normalized_and_deduplicated_in_envelope_order():
    from app.api.inbound_webhook import _recipients

    assert _recipients(
        {
            "OriginalRecipient": " FIRST@EXAMPLE.COM ",
            "ToFull": [{"Email": "second@example.com"}, {"Email": "FIRST@example.com"}],
            "CcFull": [{"Email": "third@example.com"}],
            "BccFull": [{"Email": "fourth@example.com"}, {"Email": " SECOND@EXAMPLE.COM "}],
        }
    ) == ["first@example.com", "second@example.com", "third@example.com", "fourth@example.com"]


@pytest.mark.asyncio
async def test_webhook_also_bypasses_the_generic_json_cap(client, postmark_env):
    await _flag_on()
    # Padding alone exceeds the 8 MiB generic JSON cap, but stays in the webhook cap.
    resp = await client.post(
        URL,
        content=json.dumps(_payload("x", "unknown@example.com")).encode()
        + b" " * (9 * 1024 * 1024),
        headers=_basic(),
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_declared_oversize_rejects_before_reading_body(client, postmark_env, monkeypatch):
    await _flag_on()
    _setenv(monkeypatch, "DM_INBOUND_WEBHOOK_MAX_MB", "1")
    chunks_read = []

    async def chunks():
        chunks_read.append(True)
        yield json.dumps(_payload("x", "unknown@example.com")).encode()

    resp = await client.post(
        URL, content=chunks(), headers={**_basic(), "content-length": "1048577"}
    )
    assert resp.status_code == 413
    assert chunks_read == []


@pytest.mark.asyncio
async def test_huge_declared_length_is_413_instead_of_a_permanent_500(client, postmark_env):
    await _flag_on()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as raw_client:
        resp = await raw_client.post(
            URL,
            content=json.dumps(_payload("x", "unknown@example.com")).encode(),
            headers={**_basic(), "content-length": "9" * 5000},
        )
    assert resp.status_code == 413
    assert resp.headers.get("cache-control", "").startswith("no-store")


@pytest.mark.asyncio
async def test_declared_length_with_leading_zeroes_keeps_its_numeric_value(client, postmark_env):
    await _flag_on()
    body = json.dumps(_payload("x", "unknown@example.com")).encode()
    resp = await client.post(
        URL, content=body, headers={**_basic(), "content-length": "0" * 5000 + str(len(body))}
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_owner_flag_is_enforced_by_the_receive_core(client, postmark_env):
    await _flag_on()
    ctx = await register(client, "owner-off@example.com")
    enabled = await client.post(
        "/me/inbound-address",
        json=await consent_body(client, ctx["token"]),
        headers=_auth(ctx["token"]),
    )
    assert enabled.status_code == 200
    address = enabled.json()["address"]
    import app.db as _db

    async with _db.SessionLocal() as session:
        flag = (
            await session.execute(select(FeatureFlag).where(FeatureFlag.key == "email_in"))
        ).scalar_one()
        flag.default_enabled = False
        flag.rules = {"allow": {"users": ["unrelated-user"]}}
        await session.commit()
    resp = await client.post(URL, json=_payload(_raw(address), address), headers=_basic())
    assert resp.status_code == 200
    assert await _messages() == []


@pytest.mark.asyncio
async def test_stored_raw_email_keeps_exact_utf8_bytes(client, postmark_env):
    await _flag_on()
    _token, address = await _owner(client, "utf8@example.com")
    raw = _raw(address) + "\nCafé — 結果\n"
    resp = await client.post(URL, json=_payload(raw, address), headers=_basic())
    assert resp.status_code == 200
    [msg] = await _messages()
    import app.db as _db
    from app.services.inbound_mail.storage import decrypt_raw

    async with _db.SessionLocal() as session:
        assert await decrypt_raw(session, msg, reason="verify test receipt") == raw.encode("utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,peer",
    [("unverified_proxy", "127.0.0.1"), ("app_platform", "127.0.0.2"), ("direct", "127.0.0.1")],
)
async def test_forged_direct_webhook_headers_cannot_satisfy_allowlist(
    client, postmark_env, monkeypatch, mode, peer
):
    from app.config import get_settings

    await _flag_on()
    _setenv(monkeypatch, "DM_INBOUND_POSTMARK_IPS", "203.0.113.9")
    monkeypatch.setattr(get_settings(), "client_ip_mode", mode)
    monkeypatch.setattr(
        get_settings(), "trusted_proxy_peers", [peer] if mode == "app_platform" else []
    )
    from app.services.proxy_peers import ProxyPeerSet

    monkeypatch.setattr(app.state, "client_proxy_peers", ProxyPeerSet([peer]), raising=False)
    response = await client.post(
        URL,
        json={"RawEmail": "synthetic"},
        headers={
            **_basic(),
            "X-Forwarded-For": "203.0.113.9",
            "X-Edge-Client-Ip": "203.0.113.9",
            "Forwarded": "for=203.0.113.9",
            "X-Real-IP": "203.0.113.9",
        },
    )
    assert response.status_code == 403


async def test_consent_denied_and_unknown_recipient_share_success_body(
    client, postmark_env, monkeypatch
):
    from unittest.mock import AsyncMock, Mock

    import app.db as db
    from app.models.inbound_mail import InboundAddress
    from app.services.inbound_mail import receive

    await _flag_on()
    _, address = await _owner(client, "revoked-webhook@example.com")
    async with db.SessionLocal() as session:
        row = await session.scalar(select(InboundAddress).where(InboundAddress.enabled.is_(True)))
        row.processor_consented_at = None
        await session.commit()
    monkeypatch.setattr(receive, "open_family_cipher", Mock(side_effect=AssertionError("crypto")))
    monkeypatch.setattr(receive, "put_raw", AsyncMock(side_effect=AssertionError("store")))
    denied = await client.post(URL, json=_payload(_raw(address), address), headers=_basic())
    unknown = await client.post(
        URL, json=_payload(_raw(address), "unknown@example.com"), headers=_basic()
    )
    assert denied.status_code == unknown.status_code == 200
    assert denied.json() == unknown.json() == {"status": "ok"}
    assert await _messages() == []


@pytest.mark.asyncio
async def test_a_busy_key_service_is_a_retryable_503_not_an_acceptance(
    client, postmark_env, armed_kms
):
    """A refused family unwrap answers 503 + Retry-After (Postmark redelivers), never
    200 and never a 500; nothing is stored, and the redelivery is accepted exactly once."""
    await _flag_on()
    _token, address = await _owner(client, "kms-busy@example.com")
    body = _payload(_raw(address), address)
    armed_kms.armed = True
    resp = await client.post(URL, json=body, headers=_basic())
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"]["code"] == "kms_busy"
    assert resp.headers["retry-after"] == "7"
    assert await _messages() == []
    armed_kms.armed = False
    again = await client.post(URL, json=body, headers=_basic())
    assert again.status_code == 200, again.text
    assert len(await _messages()) == 1
