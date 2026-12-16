# ruff: noqa: F811
"""Only explicitly configured, canonical browser/certificate origins may prove presence."""

import base64

import pytest

from app.config import Settings
from tests.recent_auth_cases import clock, egress_actor, receipt_store  # noqa: F401
from tests.test_security_hardening import _SVC_KMS, _prod_settings

ANDROID = "android:apk-key-hash:" + base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")


@pytest.mark.parametrize(
    "origin", [ANDROID, "https://app.example.com", "https://app.example.com:8443"]
)
def test_canonical_configured_origin_is_accepted(origin):
    assert Settings._valid_webauthn_origin(origin)
    _prod_settings(**_SVC_KMS, webauthn_origins=origin).validate_for_production()


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "http://app.example.com",
        "https:",
        "https:///app.example.com",
        "custom:app.example.com",
        "android:apk-key-hash:",
        ANDROID + "=",
        ANDROID[:-1],
        ANDROID[:-1] + "!",
        ANDROID[:-1] + "9",
        "https://user@app.example.com",
        "https://app.example.com/",
        "https://app.example.com/path",
        "https://app.example.com?q=1",
        "https://app.example.com#x",
        "https://app.example.com:bad",
        "https://app.example.com:99999",
        "https://localhost",
        "https://127.0.0.1",
        "https://[::1]",
        " https://app.example.com",
        "https://APP.example.com",
        "https://app.example.com:",
    ],
)
def test_malformed_or_nonpublic_origin_is_refused_without_crashing(origin):
    assert not Settings._valid_webauthn_origin(origin)


@pytest.mark.parametrize(
    "origins", ["", "custom:host", "https://app.example.com/path", ANDROID + "="]
)
def test_production_validation_uses_canonical_origin_guard(origins):
    with pytest.raises(RuntimeError, match="DM_WEBAUTHN_ORIGINS"):
        _prod_settings(**_SVC_KMS, webauthn_origins=origins).validate_for_production()


def test_development_keeps_localhost_http():
    Settings(webauthn_origins="http://localhost:7401").validate_for_production()


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [True, False])
async def test_signed_android_assertion_requires_explicit_certificate_allowlist(
    client, egress_actor, receipt_store, monkeypatch, listed
):
    from app.config import get_settings
    from tests.recent_auth_cases import add_passkey, assertion

    settings = get_settings()
    monkeypatch.setattr(settings, "webauthn_origins", ANDROID)
    credential = await add_passkey(egress_actor)
    body = {"family_id": egress_actor.family_id, "purpose": "bulk_egress"}
    begin = await client.post(
        "/auth/step-up/passkey/begin", headers=egress_actor.headers, json=body
    )
    assert begin.status_code == 200
    options = begin.json()
    other = "android:apk-key-hash:" + base64.urlsafe_b64encode(
        bytes(reversed(range(32)))
    ).decode().rstrip("=")
    response = await client.post(
        "/auth/step-up",
        headers=egress_actor.headers,
        json={
            **body,
            "passkey_handle": options["handle"],
            "credential": assertion(
                credential, options["options"], origin=ANDROID if listed else other
            ),
        },
    )
    assert response.status_code == (200 if listed else 400)
    assert bool(receipt_store.receipts) == listed
    assert (await client.get("/me", headers=egress_actor.headers)).status_code == 200
