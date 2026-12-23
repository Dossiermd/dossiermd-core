"""Regression tests for the essential security invariants (SECURITY.md, CLAUDE.md
"Security invariants"). Each of these properties is enforced somewhere in the code but was
guarded only by review or source-grep — a refactor could quietly break one and every other
test would still pass. This file turns them into executing assertions:

1. SSRF guard (`net_guard.validate_public_url`) blocks non-public targets (invariant #5).
2. Production refuses to boot with insecure defaults (`Settings.validate_for_production`).
3. Capability tokens are stored HASHED, never raw (invariant #3).
4. Public share/report responses carry `cache-control: no-store` (invariant #4).
5. Inline serving is restricted to a safe type-list; active content (HTML/SVG) is
   force-downloaded so it can't run script in the app origin (invariant #4).
6. Tier-2 (`exclude_from_processing`) never egresses through a physician report link
   (invariant #1). (Owner-facing export/backup DO include Tier-2 by design — that is the
   GDPR full-export path, not a third-party egress, so it's intentionally not asserted here.)
"""

from __future__ import annotations

import base64
import os

import pytest
from sqlalchemy import select

from app import db
from app.config import Settings, degenerate_master_key_problem
from app.models.document import DocumentShareLink
from app.models.report import ProfileShareLink
from app.services.net_guard import validate_public_url
from app.services.share_link import check_share_password, hash_token
from tests.account_acceptance import valid_acceptance
from tests.auth_settings import AUTH_SETTINGS
from tests.capability_client import document_content, invite_preview, report_content
from tests.capability_helpers import link_token
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)
from tests.source_roots import python_sources

pytestmark = pytest.mark.usefixtures("enforced_mode")

# A valid, non-degenerate 32-byte master key (base64) for the pass cases. Not the suite's
# fixed test key (tests/conftest.py): production and staging refuse that one.
_GOOD_MASTER_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="
_STRONG_JWT = "a-strong-random-secret-value-0123456789"


# --- 1. SSRF guard (invariant #5) --------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",  # loopback
        "http://169.254.169.254/latest/meta-data/",  # cloud metadata (link-local)
        "http://10.0.0.5/internal",  # private
        "http://192.168.1.1/",  # private
        "http://[::1]/",  # IPv6 loopback
        "http://0.0.0.0/",  # unspecified
        "https://0.0.0.0/",  # unspecified over https
    ],
)
def test_validate_public_url_blocks_non_public_hosts(url):
    with pytest.raises(ValueError):
        validate_public_url(url)


@pytest.mark.parametrize("url", ["ftp://example.com/x", "file:///etc/passwd", "gopher://x/"])
def test_validate_public_url_rejects_non_http_schemes(url):
    with pytest.raises(ValueError):
        validate_public_url(url)


def test_validate_public_url_rejects_missing_host():
    with pytest.raises(ValueError):
        validate_public_url("http:///no-host")


def test_validate_public_url_allows_a_public_host(monkeypatch):
    # Don't hit real DNS: resolve the host to a fixed public address.
    monkeypatch.setattr(
        "app.services.net_guard.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    validate_public_url("https://downloads.example.org/dump.jsonl.gz")  # must not raise


# --- 2. Production config refusal --------------------------------------------

# Production-only delivery settings: a real SMTP relay and a non-localhost passkey RP. Staging
# deliberately doesn't need them (see Settings.validate_for_production).
_PROD_DELIVERY = dict(
    **AUTH_SETTINGS,
    tno_mode="enforce",
    email_backend="smtp",
    smtp_host="smtp.example.com",
    webauthn_rp_id="example.com",
    webauthn_origins="https://app.example.com",
)


def test_production_refuses_insecure_defaults():
    """The promise self-hosters rely on: the app won't start in production with the dummy
    key/secret — otherwise a fresh deploy ships with a known, public master key."""
    insecure = Settings(
        **AUTH_SETTINGS,
        environment="production",
        client_ip_mode="direct",
        jwt_secret="dev-only-change-me",
        master_key="",
    )
    with pytest.raises(RuntimeError) as exc:
        insecure.validate_for_production()
    msg = str(exc.value)
    assert "DM_JWT_SECRET" in msg
    assert "DM_MASTER_KEY" in msg


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_production_refuses_a_wildcard_cors_origin(environment):
    """The API allows credentials cross-origin, so "*" would let any site use the session."""
    settings = Settings(
        **{
            **_PROD_DELIVERY,
            "environment": environment,
            "client_ip_mode": "direct",
            "cors_origins": ["https://app.example.com", "*"],
        }
    )
    with pytest.raises(RuntimeError, match=r"DM_CORS_ORIGINS must list exact origins"):
        settings.validate_for_production()
    exact = settings.model_copy(update={"cors_origins": ["https://app.example.com"]})
    try:
        exact.validate_for_production()
    except RuntimeError as exc:
        assert "DM_CORS_ORIGINS" not in str(exc)


@pytest.mark.parametrize("environment", ["production", "staging"])
@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        (
            "cors_origins",
            ["https://app.example.com", "http://localhost:7401"],
            "DM_CORS_ORIGINS must list only https:// origins",
        ),
        ("web_base_url", "http://app.example.com", "DM_WEB_BASE_URL must be an https://"),
        ("public_base_url", "http://app.example.com", "DM_PUBLIC_BASE_URL must be an https://"),
        (
            "admin_console_origin",
            "http://localhost:7402",
            "DM_ADMIN_CONSOLE_ORIGIN is not a usable operator console origin",
        ),
    ],
)
def test_production_refuses_plain_http_addresses(environment, field, value, message):
    """Credentialed CORS to a plain-HTTP origin, reset and invite links over plain HTTP, and
    an operator console origin that would refuse every operator sign-in at run time with a
    503: each stops the start-up instead."""
    base = {
        **_PROD_DELIVERY,
        "environment": environment,
        "client_ip_mode": "direct",
        "web_base_url": "https://app.example.com",
    }
    settings = Settings(**{**base, field: value})
    with pytest.raises(RuntimeError, match=message):
        settings.validate_for_production()
    fixed = settings.model_copy(update={field: Settings(**base).model_dump()[field]})
    try:
        fixed.validate_for_production()
    except RuntimeError as exc:
        assert message not in str(exc)


def test_production_rejects_weak_jwt_secret():
    """A set-but-weak JWT secret must NOT pass: HS256 signs both realms, so a short/low-entropy
    secret is offline-crackable from any captured token and forges every token."""
    weak = Settings(
        **AUTH_SETTINGS,
        environment="production",
        client_ip_mode="direct",
        jwt_secret="hunter2",  # set, not the default, but far below 256 bits
        master_key=_GOOD_MASTER_KEY,
        auto_create_schema=False,
        sql_echo=False,
        # `local` keeps the master key in the same process that parses uploaded documents, so
        # it now needs an explicit acknowledgement in prod/staging. A
        # single-tenant self-host opting in is exactly what this flag is for.
        allow_local_kms_in_prod=True,
    )
    with pytest.raises(RuntimeError) as exc:
        weak.validate_for_production()
    assert "DM_JWT_SECRET" in str(exc.value)


@pytest.mark.parametrize(
    "secret",
    [
        "0123456789abcdef0123456789abcdef",  # 32 hex digits: only 16 bytes
        "a" * 48,  # long, but one repeated character
        "ab" * 32,  # long, but two distinct characters
    ],
)
def test_production_rejects_jwt_secrets_that_only_look_long(secret):
    settings = Settings(
        **_PROD_DELIVERY,
        environment="production",
        client_ip_mode="direct",
        jwt_secret=secret,
        master_key=_GOOD_MASTER_KEY,
        auto_create_schema=False,
        sql_echo=False,
        allow_local_kms_in_prod=True,
        web_base_url="https://app.example.com",
    )
    with pytest.raises(RuntimeError, match="DM_JWT_SECRET is too weak"):
        settings.validate_for_production()


@pytest.mark.parametrize("environment", ["production", "staging"])
@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"session_mode": "prepare"}, "DM_SESSION_MODE must be 'enforce'"),
        (
            {"database_url": "postgresql+asyncpg://dossiermd:dossiermd@db:5432/dossiermd"},
            "DM_DATABASE_URL uses the published development password",
        ),
    ],
)
def test_production_refuses_prepare_sessions_and_the_development_db_password(
    environment, override, message
):
    settings = Settings(
        **{
            **_PROD_DELIVERY,
            "environment": environment,
            "client_ip_mode": "direct",
            "jwt_secret": _STRONG_JWT,
            "master_key": _GOOD_MASTER_KEY,
            "auto_create_schema": False,
            "sql_echo": False,
            "allow_local_kms_in_prod": True,
            "web_base_url": "https://app.example.com",
            **override,
        }
    )
    with pytest.raises(RuntimeError, match=message):
        settings.validate_for_production()


def test_production_accepts_high_entropy_jwt_secret_forms():
    """Both a 43-char token_urlsafe(32) and a base64-encoded 32-byte value clear the floor."""
    import base64 as _b64
    import secrets as _secrets

    for good in (_secrets.token_urlsafe(32), _b64.b64encode(_secrets.token_bytes(32)).decode()):
        Settings(
            environment="production",
            client_ip_mode="direct",
            jwt_secret=good,
            master_key=_GOOD_MASTER_KEY,
            auto_create_schema=False,
            sql_echo=False,
            allow_local_kms_in_prod=True,  # isolating the JWT check from the KMS one
            web_base_url="https://app.example.com",
            **_PROD_DELIVERY,
        ).validate_for_production()  # must not raise


def test_production_rejects_sql_echo_and_auto_create():
    insecure = Settings(
        **AUTH_SETTINGS,
        environment="production",
        client_ip_mode="direct",
        jwt_secret="a-strong-random-secret-value-0123456789",
        master_key=_GOOD_MASTER_KEY,
        auto_create_schema=True,
        sql_echo=True,
    )
    with pytest.raises(RuntimeError) as exc:
        insecure.validate_for_production()
    msg = str(exc.value)
    assert "DM_AUTO_CREATE_SCHEMA" in msg
    assert "DM_SQL_ECHO" in msg


def test_production_accepts_secure_config():
    secure = Settings(
        environment="production",
        client_ip_mode="direct",
        jwt_secret="a-strong-random-secret-value-0123456789",
        master_key=_GOOD_MASTER_KEY,
        auto_create_schema=False,
        sql_echo=False,
        # `local` keeps the master key in the same process that parses uploaded documents, so
        # it now needs an explicit acknowledgement in prod/staging. A
        # single-tenant self-host opting in is exactly what this flag is for.
        allow_local_kms_in_prod=True,
        web_base_url="https://app.example.com",
        **_PROD_DELIVERY,
    )
    secure.validate_for_production()  # must not raise


def test_production_refuses_local_kms_without_an_explicit_decision():
    """An otherwise-perfect production config must NOT boot on the default KMS backend.

    `local` holds the master key in application memory for the process lifetime, in the same
    process that parses uploaded PDFs, images and zips — so a parser RCE yields the root of the
    whole system. That's a legitimate trade for a single-tenant self-host and a bad one for a
    hosted deployment, so it has to be a decision someone made rather than a default nobody
    reviewed.

    NOTE: this is a deployment-breaking change by design — an existing hosted instance must
    either move to DM_KMS_BACKEND=service or set DM_ALLOW_LOCAL_KMS_IN_PROD=true before deploying.
    """
    import pytest

    otherwise_fine = Settings(
        **AUTH_SETTINGS,
        environment="production",
        client_ip_mode="direct",
        jwt_secret="a-strong-random-secret-value-0123456789",
        master_key=_GOOD_MASTER_KEY,
        auto_create_schema=False,
        sql_echo=False,
    )
    with pytest.raises(RuntimeError, match="DM_KMS_BACKEND=local"):
        otherwise_fine.validate_for_production()


def test_service_backend_startup_needs_no_master_key():
    """Regression (2026-07-31): startup crashed every DM_KMS_BACKEND=service deploy.

    main.py's lifespan eagerly verified the master key was loadable — right for `local`
    (the key lives in this process), but with `service` the key belongs ONLY to the kms
    component and validate_for_production REQUIRES it absent here. The unconditional
    check made every correctly-configured managed api container exit at startup
    (DeployContainerExitZero). The guard must skip non-local backends — and still fail
    fast for local."""
    from app.main import _verify_master_key_loadable

    service = Settings(
        **AUTH_SETTINGS,
        environment="staging",
        tno_mode="enforce",
        client_ip_mode="direct",
        jwt_secret="a-strong-random-secret-value-0123456789",
        master_key="",  # by design: the key lives only on the kms component
        kms_backend="service",
        kms_service_token="st_" + "x" * 46,
        auto_create_schema=False,
        sql_echo=False,
        web_base_url="https://app.example.com",
    )
    service.validate_for_production()  # sanity: this config is deployable
    _verify_master_key_loadable(service)  # must not raise

    local_missing_key = Settings(kms_backend="local", master_key="")
    with pytest.raises(ValueError, match="DM_MASTER_KEY"):
        _verify_master_key_loadable(local_missing_key)


def test_development_allows_its_other_defaults():
    """Outside production the deployment checks stay off (no HTTPS origins, local KMS, schema
    auto-creation...) — only published, weak or degenerate secrets are refused there."""
    Settings(
        environment="development", jwt_secret=_STRONG_JWT, master_key=""
    ).validate_for_production()


@pytest.mark.parametrize("environment", ["development", "test", "production", "staging"])
def test_every_environment_refuses_a_weak_jwt_secret(environment):
    """A JWT secret under 32 bytes of entropy is offline-crackable from any captured token, so
    no environment may start with one."""
    settings = Settings(
        **AUTH_SETTINGS,
        environment=environment,
        client_ip_mode="direct",
        jwt_secret="short-dev-secret",
        master_key=_GOOD_MASTER_KEY,
    )
    with pytest.raises(RuntimeError, match="DM_JWT_SECRET is too weak"):
        settings.validate_for_production()


@pytest.mark.parametrize("environment", ["development", "test", "production", "staging"])
@pytest.mark.parametrize("secret", ["dev-only-change-me", "", "   "])
def test_every_environment_refuses_the_published_jwt_secret(environment, secret):
    """The default signing secret is in every copy of the source: with it anyone can forge a
    sign-in for any user or operator, so no environment may start with it (development
    included — Compose defaults to development)."""
    settings = Settings(
        **AUTH_SETTINGS,
        environment=environment,
        client_ip_mode="direct",
        jwt_secret=secret,
        master_key=_GOOD_MASTER_KEY,
    )
    with pytest.raises(RuntimeError, match="DM_JWT_SECRET"):
        settings.validate_for_production()


_DEGENERATE_KEYS = [
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",  # 32 zero bytes, base64 (the old CI key)
    "0" * 64,  # 32 zero bytes, hex
    "ff" * 32,  # one repeated byte
    "0102" * 16,  # a two-byte pattern
    base64.b64encode(b"abcd" * 8).decode(),  # a short repeating pattern
]


@pytest.mark.parametrize("environment", ["development", "production", "staging"])
@pytest.mark.parametrize("key", _DEGENERATE_KEYS)
def test_every_environment_refuses_a_degenerate_master_key(environment, key):
    assert degenerate_master_key_problem(Settings(master_key=key).master_key_bytes())
    settings = Settings(
        **AUTH_SETTINGS,
        environment=environment,
        client_ip_mode="direct",
        jwt_secret=_STRONG_JWT,
        master_key=key,
        allow_local_kms_in_prod=True,
        auto_create_schema=False,
        sql_echo=False,
        web_base_url="https://app.example.com",
    )
    with pytest.raises(RuntimeError, match="DM_MASTER_KEY is a degenerate key") as exc:
        settings.validate_for_production()
    assert "os.urandom(32)" in str(exc.value)  # says how to generate a good one


def test_random_master_keys_are_never_degenerate():
    assert degenerate_master_key_problem(base64.b64decode(_GOOD_MASTER_KEY)) is None
    for _ in range(1000):
        assert degenerate_master_key_problem(os.urandom(32)) is None


@pytest.mark.parametrize("key", ["0" * 64, "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="])
def test_rewrap_master_refuses_a_degenerate_new_key(monkeypatch, capsys, key):
    """`rewrap-master --new-key` must not move every family onto a key the API, worker and
    kms then refuse to start with. It stops before touching any data."""
    import argparse
    import asyncio

    import app.security.rotation as rotation
    from app.cli import _rewrap_master

    async def _never(*_args, **_kwargs):
        raise AssertionError("rewrap_all ran with a degenerate new key")

    monkeypatch.setattr(rotation, "rewrap_all", _never)
    with pytest.raises(SystemExit) as exc:
        asyncio.run(_rewrap_master(argparse.Namespace(new_key=key)))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "DM_MASTER_KEY is a degenerate key" in err
    assert "os.urandom(32)" in err


def test_an_unset_local_key_is_still_the_lifespan_checks_job_in_development():
    """The always-on check refuses only a SET degenerate key; an empty one stays the lifespan
    check's job (`local` needs a key, `service` must not have one)."""
    from app.main import _verify_master_key_loadable

    settings = Settings(environment="development", jwt_secret=_STRONG_JWT, master_key="")
    settings.validate_for_production()  # nothing set, so nothing degenerate
    with pytest.raises(ValueError, match="DM_MASTER_KEY is not set"):
        _verify_master_key_loadable(settings)


def test_production_refuses_equal_user_and_admin_issuers():
    """Patient and operator tokens are separate realms and never share an issuer; production
    refuses equal issuers as it refuses equal audiences."""
    settings = Settings(
        **{**_PROD_DELIVERY, "auth_admin_issuer": AUTH_SETTINGS["auth_user_issuer"]},
        environment="production",
        client_ip_mode="direct",
        jwt_secret=_STRONG_JWT,
        master_key=_GOOD_MASTER_KEY,
        allow_local_kms_in_prod=True,
        auto_create_schema=False,
        sql_echo=False,
        web_base_url="https://app.example.com",
    )
    with pytest.raises(RuntimeError) as exc:
        settings.validate_for_production()
    assert "DM_AUTH_USER_ISSUER and DM_AUTH_ADMIN_ISSUER must differ." in str(exc.value)
    # The same configuration with separate issuers deploys.
    Settings(
        **_PROD_DELIVERY,
        environment="production",
        client_ip_mode="direct",
        jwt_secret=_STRONG_JWT,
        master_key=_GOOD_MASTER_KEY,
        allow_local_kms_in_prod=True,
        auto_create_schema=False,
        sql_echo=False,
        web_base_url="https://app.example.com",
    ).validate_for_production()


def test_the_default_issuers_differ():
    defaults = Settings(_env_file=None)
    assert defaults.auth_user_issuer != defaults.auth_admin_issuer


def test_staging_refuses_insecure_defaults():
    """Staging is held to the production bar: it runs on the
    internet-adjacent private network with real crypto, so it must never be where an insecure
    default silently works."""
    insecure = Settings(
        **AUTH_SETTINGS,
        environment="staging",
        client_ip_mode="direct",
        jwt_secret="dev-only-change-me",
        master_key="",
    )
    with pytest.raises(RuntimeError) as exc:
        insecure.validate_for_production()
    msg = str(exc.value)
    assert "DM_JWT_SECRET" in msg
    assert "DM_MASTER_KEY" in msg


def test_staging_accepts_secure_config():
    Settings(
        **AUTH_SETTINGS,
        environment="staging",
        tno_mode="enforce",
        client_ip_mode="direct",
        jwt_secret="a-strong-random-secret-value-0123456789",
        master_key=_GOOD_MASTER_KEY,
        auto_create_schema=False,
        sql_echo=False,
        # `local` keeps the master key in the same process that parses uploaded documents, so
        # it now needs an explicit acknowledgement in prod/staging. A
        # single-tenant self-host opting in is exactly what this flag is for.
        allow_local_kms_in_prod=True,
        web_base_url="https://app.example.com",
    ).validate_for_production()  # must not raise


# --- HTTP helpers (mirror tests/test_share_links.py) -------------------------


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _upload(
    client, token, unit_id, self_id, *, filename, content, content_type, exclude=False
):
    r = await client.post(
        f"/families/{unit_id}/documents",
        data={
            "member_id": self_id,
            "document_type": "other",
            "exclude_from_processing": str(exclude).lower(),
        },
        files={"file": (filename, content, content_type)},
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    return r.json()[0]["id"]


async def _doc_link(client, token, unit_id, doc_id, *, password_protect=False):
    return (
        await client.post(
            f"/families/{unit_id}/documents/{doc_id}/share-links",
            json={"expires_in_days": 14, "password_protect": password_protect},
            headers=_auth(token),
        )
    ).json()


def _token_from_url(url: str) -> str:
    return link_token(url)


# --- 3. Capability tokens hashed at rest (invariant #3) ----------------------


@pytest.mark.asyncio
async def test_document_share_link_token_stored_hashed(client):
    token, unit_id, self_id = await _ctx(client, "hash-doc@example.com")
    doc_id = await _upload(
        client,
        token,
        unit_id,
        self_id,
        filename="a.pdf",
        content=b"%PDF-1.4 x",
        content_type="application/pdf",
    )
    link = await _doc_link(client, token, unit_id, doc_id)
    raw = _token_from_url(link["url"])
    async with db.SessionLocal() as s:
        row = (await s.execute(select(DocumentShareLink))).scalar_one()
    assert row.token != raw, "raw capability token must not be persisted"
    assert row.token == hash_token(raw), "stored value must be sha256(token)"


@pytest.mark.asyncio
async def test_link_password_stored_with_argon2id(client):
    token, unit_id, self_id = await _ctx(client, "hash-link-password@example.com")
    doc_id = await _upload(
        client,
        token,
        unit_id,
        self_id,
        filename="a.pdf",
        content=b"%PDF-1.4 x",
        content_type="application/pdf",
    )
    link = await _doc_link(client, token, unit_id, doc_id, password_protect=True)
    async with db.SessionLocal() as s:
        stored = (await s.execute(select(DocumentShareLink))).scalar_one().password_hash
    assert stored.startswith("$argon2id$")
    assert check_share_password(stored, link["password"])
    assert not check_share_password(stored, "AAA-BBB-CCC")


@pytest.mark.asyncio
async def test_invitation_token_stored_hashed(client):
    """Invitation tokens are capability tokens too: a DB leak must yield no working invite
    links. The raw is returned once on create; only its hash is persisted; lookup by the raw
    still resolves; and list responses never expose it."""
    from app.models.family import Invitation

    token, unit_id, self_id = await _ctx(client, "hash-invite@example.com")
    created = (
        await client.post(
            f"/units/{unit_id}/invitations",
            json={"email": "invitee@example.com", "role": "member", "name": "Rel"},
            headers=_auth(token),
        )
    ).json()
    raw = created["token"]
    assert raw, "create must return the raw token once"

    async with db.SessionLocal() as s:
        row = (await s.execute(select(Invitation))).scalar_one()
    assert row.token != raw, "raw invitation token must not be persisted"
    assert row.token == hash_token(raw), "stored value must be sha256(token)"

    # The raw still resolves via the public lookup (hash comparison), proving the flow works.
    look = await invite_preview(client, raw)
    assert look.status_code == 200 and look.json()["valid"] is True
    # ...but the list endpoint never re-exposes a usable token.
    listed = (await client.get(f"/units/{unit_id}/invitations", headers=_auth(token))).json()
    assert all(i["token"] is None for i in listed), "list must not leak invitation tokens"


@pytest.mark.asyncio
async def test_report_share_link_token_stored_hashed(client):
    token, unit_id, self_id = await _ctx(client, "hash-report@example.com")
    link = (
        await mint_report_link(
            client,
            unit_id,
            self_id,
            {"sections": ["profile"], "password_protect": False},
            _auth(token),
        )
    ).json()
    raw = _token_from_url(link["url"])
    async with db.SessionLocal() as s:
        row = (await s.execute(select(ProfileShareLink))).scalar_one()
    assert row.token != raw
    assert row.token == hash_token(raw)


# --- 4 + 5. Public responses: no-store + inline safelist (invariant #4) -------


@pytest.mark.asyncio
async def test_shared_document_sets_no_store(client):
    token, unit_id, self_id = await _ctx(client, "nostore@example.com")
    doc_id = await _upload(
        client,
        token,
        unit_id,
        self_id,
        filename="a.pdf",
        content=b"%PDF-1.4 x",
        content_type="application/pdf",
    )
    link = await _doc_link(client, token, unit_id, doc_id)
    resp = await document_content(client, _token_from_url(link["url"]))
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_shared_report_sets_no_store(client):
    token, unit_id, self_id = await _ctx(client, "nostore-report@example.com")
    link = (
        await mint_report_link(
            client,
            unit_id,
            self_id,
            {"sections": ["profile"], "password_protect": False},
            _auth(token),
        )
    ).json()
    resp = await report_content(client, _token_from_url(link["url"]))
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_active_content_is_force_downloaded_not_inline(client):
    """A shared .html / .svg must come back as an attachment with nosniff + a locked-down
    CSP — otherwise an uploaded HTML doc executes script in the viewer origin (stored XSS
    against whoever opens the physician link)."""
    token, unit_id, self_id = await _ctx(client, "xss@example.com")
    for filename, content_type, body in [
        ("evil.html", "text/html", b"<script>alert(document.cookie)</script>"),
        (
            "evil.svg",
            "image/svg+xml",
            b"<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>",
        ),
    ]:
        doc_id = await _upload(
            client,
            token,
            unit_id,
            self_id,
            filename=filename,
            content=body,
            content_type=content_type,
        )
        link = await _doc_link(client, token, unit_id, doc_id)
        resp = await document_content(client, _token_from_url(link["url"]))
        assert resp.status_code == 200
        assert resp.headers["content-disposition"].startswith("attachment"), filename
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert "default-src 'none'" in resp.headers.get("content-security-policy", "")


@pytest.mark.asyncio
async def test_safe_image_is_served_inline(client):
    """The safelist isn't just "attachment for everything": a PNG is a safe, non-active
    type and is served inline."""
    import io

    from PIL import Image

    # A decodable PNG: an image leaving through a share link is re-encoded
    # without metadata, and one that cannot be decoded is refused rather than served.
    png = io.BytesIO()
    Image.new("RGB", (1, 1)).save(png, format="PNG")
    token, unit_id, self_id = await _ctx(client, "png@example.com")
    doc_id = await _upload(
        client,
        token,
        unit_id,
        self_id,
        filename="scan.png",
        content=png.getvalue(),
        content_type="image/png",
    )
    link = await _doc_link(client, token, unit_id, doc_id)
    resp = await document_content(client, _token_from_url(link["url"]))
    assert resp.status_code == 200
    assert resp.headers["content-disposition"].startswith("inline")


# --- 6. Tier-2 never egresses through a report link (invariant #1) -----------


@pytest.mark.asyncio
async def test_tier2_record_absent_from_report_link(client):
    token, unit_id, self_id = await _ctx(client, "tier2@example.com")

    async def _record(title, exclude):
        r = await client.post(
            f"/families/{unit_id}/records",
            json={
                "member_id": self_id,
                "record_type": "note",
                "title": title,
                "exclude_from_processing": exclude,
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    await _record("PUBLICVISIBLErecord", False)
    await _record("TIER2SECRETdiagnosis", True)

    link = (
        await mint_report_link(
            client,
            unit_id,
            self_id,
            {"sections": ["records"], "password_protect": False},
            _auth(token),
        )
    ).json()
    resp = await report_content(client, _token_from_url(link["url"]))
    assert resp.status_code == 200
    body = resp.text
    assert "PUBLICVISIBLErecord" in body
    assert "TIER2SECRETdiagnosis" not in body, "Tier-2 record leaked through the report link"


@pytest.mark.asyncio
async def test_tier2_document_absent_from_report_link(client):
    token, unit_id, self_id = await _ctx(client, "tier2doc@example.com")
    await _upload(
        client,
        token,
        unit_id,
        self_id,
        filename="PUBLICFILE.pdf",
        content=b"%PDF-1.4 a",
        content_type="application/pdf",
    )
    await _upload(
        client,
        token,
        unit_id,
        self_id,
        filename="TIER2FILE.pdf",
        content=b"%PDF-1.4 b",
        content_type="application/pdf",
        exclude=True,
    )
    link = (
        await mint_report_link(
            client,
            unit_id,
            self_id,
            {"sections": ["documents"], "password_protect": False},
            _auth(token),
        )
    ).json()
    resp = await report_content(client, _token_from_url(link["url"]))
    assert resp.status_code == 200
    body = resp.text
    assert "PUBLICFILE.pdf" in body
    assert "TIER2FILE.pdf" not in body, "Tier-2 document leaked through the report link"


# --- 7. The SSE ticket is the ONE credential allowed in a URL ---------------------------


def test_sse_ticket_is_one_use_hashed_and_scoped():
    """`GET /events?ticket=…` is the only account-session credential in a URL, because
    `EventSource` cannot set an Authorization header (SECURITY.md → "Responses are never
    cached (and the one ticket that rides a URL)").

    Query-string credentials reach access logs, `Referer` and browser history, so what makes
    this one acceptable is the containment around it — and containment that isn't asserted
    erodes. Pinned: 32 random bytes, stored only as a purpose hash, admitted at most
    once within 60 seconds, and useless as a bearer anywhere else.
    """
    import hashlib

    import jwt

    from app.models.sse_ticket import TICKET_TTL_SECONDS, SseTicket
    from app.security.tokens import decode_token
    from app.services import sse_tickets

    assert TICKET_TTL_SECONDS == 60, "the ticket's short admission window is why it may ride a URL"
    raw = sse_tickets._mint()
    assert len(raw) == 43 and "." not in raw
    assert (
        sse_tickets.hash_ticket(raw)
        == hashlib.sha256(b"dossiermd/sse-ticket/v1\x00" + raw.encode("ascii")).hexdigest()
    )
    assert not {"ticket", "token", "url"} & set(SseTicket.__table__.c.keys())
    # …and useless for anything else. A leaked URL must not become a session.
    for other in ("access", "refresh", "reset", "twofa", "sse"):
        with pytest.raises(jwt.InvalidTokenError):
            decode_token(raw, expected_type=other)


def test_no_other_endpoint_takes_a_token_query_param():
    """Keep the exception narrow: exactly one route may accept `token` as a query parameter
    for authentication. Mailed capability links carry their token in the URL FRAGMENT, which
    never reaches a server; the old path/query forms answer 410.

    Walks the LIVE OpenAPI specs (the `_file_upload_routes` precedent in
    test_main_resilience.py): `app.routes` holds `_IncludedRouter` objects with no `dependant`
    on current FastAPI, so walking it inspected nothing and this guard passed vacuously."""
    from pathlib import Path

    from app.api.v1 import api_v1
    from app.main import app

    # The last capability tokens that rode the query string (the invitation
    # lookup and guest-thread links); none may come back.
    known_capability_links: set[str] = set()
    offenders = []
    seen_known = set()
    operations = 0
    saw_events_ticket = False
    for prefix, spec in (("", app.openapi()), ("/api/v1", api_v1.openapi())):
        for path, ops in spec["paths"].items():
            for op in ops.values():
                if not isinstance(op, dict):
                    continue
                operations += 1
                for param in op.get("parameters", []):
                    if param.get("in") == "query" and param.get("name") == "ticket":
                        if prefix + path == "/events":
                            saw_events_ticket = True
                    if param.get("in") != "query" or param.get("name") != "token":
                        continue
                    if prefix + path in known_capability_links:
                        seen_known.add(prefix + path)
                    else:
                        offenders.append(f"{prefix + path} ({param['name']})")
    # The walk must actually see the app, and must see the one sanctioned exception — otherwise
    # it has gone vacuous again and the assertion below proves nothing.
    assert operations > 100, f"the spec walk saw only {operations} operations"
    assert saw_events_ticket, "the spec walk did not see /events's `ticket` query param"
    assert seen_known == known_capability_links, (
        "a pinned capability link no longer takes `token` in the query — drop it from the list: "
        f"{sorted(known_capability_links - seen_known)}"
    )
    # A route hidden from the schema escapes a spec walk entirely, so each reviewed one is walked
    # here by hand. The patient MCP connector's OAuth server and its root discovery documents are
    # not client API: none reads a `token` query parameter (revocation
    # takes `token` in its form body, RFC 7009).
    # The MCP core's constant 405 for GET/DELETE on an MCP path (the operator's /admin/mcp) takes
    # no parameter at all. The patient MCP endpoint (/api/v1/mcp) reads its bearer from the
    # Authorization header and its JSON-RPC body, never the query string.
    from app.api import wellknown_oauth
    from app.api.v1 import oauth as v1_oauth
    from app.mcp_patient import server as patient_mcp

    reviewed_hidden = {
        "app/api/wellknown_oauth.py": wellknown_oauth.router,
        "app/api/v1/oauth.py": v1_oauth.router,
        "app/mcp_patient/server.py": patient_mcp.router,
    }
    for router in reviewed_hidden.values():
        assert router.routes
        for route in router.routes:
            assert all(q.name != "token" for q in route.dependant.query_params), route.path

    # The MCP core (app/mcp/http.py) builds the operator's /admin/mcp router, which the hosted
    # extension mounts: every hidden route the app mounts is walked, whichever edition runs.
    def mounted(routes):
        for route in routes:
            if hasattr(route, "original_router"):
                yield from mounted(route.original_router.routes)
            else:
                yield route

    for route in mounted(app.routes):
        if getattr(route, "include_in_schema", True) is False and hasattr(route, "dependant"):
            assert all(q.name != "token" for q in route.dependant.query_params), route.path
    reviewed_files = {*reviewed_hidden, "app/mcp/http.py"}
    # Declared query params do not cover a handler that reads ``request.query_params`` itself,
    # so the raw reads are pinned too: only the OAuth authorize handler reads the query string,
    # and the authorization service reads only these non-credential names from it.
    _assert_raw_query_reads_only_authorize()
    hidden = [
        str(p)
        for p, _ in python_sources(Path("."))
        if "include_in_schema=False" in p.read_text() and str(p) not in reviewed_files
    ]
    assert not hidden, (
        "a route with include_in_schema=False escapes this spec walk — add it to this guard by "
        "hand:\n  " + "\n  ".join(hidden)
    )
    assert not offenders, (
        "a new endpoint accepts an auth token in the query string — see SECURITY.md, the SSE "
        "exception is deliberately the only one:\n  " + "\n  ".join(offenders)
    )


_AUTHORIZE_QUERY_NAMES = {
    "client_id",
    "redirect_uri",
    "state",
    "response_type",
    "code_challenge",
    "code_challenge_method",
    "resource",
    "scope",
}


def _assert_raw_query_reads_only_authorize():
    import ast
    from pathlib import Path

    readers = {}
    for path in ("app/api/wellknown_oauth.py", "app/api/v1/oauth.py"):
        tree = ast.parse(Path(path).read_text())
        for fn in ast.walk(tree):
            if isinstance(fn, ast.AsyncFunctionDef | ast.FunctionDef) and any(
                isinstance(node, ast.Attribute) and node.attr in ("query_params", "url")
                for node in ast.walk(fn)
            ):
                readers.setdefault(path, set()).add(fn.name)
    assert readers == {"app/api/v1/oauth.py": {"authorize"}}, readers
    service = ast.parse(Path("app/services/mcp_connector/oauth.py").read_text())
    (authorize,) = [
        fn
        for fn in ast.walk(service)
        if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "authorize"
    ]
    read = {
        node.args[1].value
        for node in ast.walk(authorize)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_single"
        and isinstance(node.args[1], ast.Constant)
    }
    # Non-vacuous: the walk must see the reads it pins, and nothing a credential travels in.
    assert read == _AUTHORIZE_QUERY_NAMES, read
    raw = [
        node
        for node in ast.walk(authorize)
        if isinstance(node, ast.Subscript | ast.Call)
        and "params" in ast.unparse(node)
        and "_single" not in ast.unparse(node)
    ]
    assert not raw, [ast.unparse(node) for node in raw]


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_hosted_console_escape_cannot_boot(environment):
    settings = Settings(
        **AUTH_SETTINGS,
        environment=environment,
        client_ip_mode="direct",
        deployment_kind="hosted",
        allow_console_email=True,
        email_backend="console",
        email_verification=False,
        # A hosted deployment must also pass the scanner check, which runs first.
        clamav_host="clamav",
        malware_scan_fail_closed=True,
        _env_file=None,
    )
    with pytest.raises(RuntimeError, match="DM_EMAIL_BACKEND"):
        settings.validate_for_production()


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_an_empty_console_origin_means_no_console_and_still_starts(environment):
    """An empty DM_ADMIN_CONSOLE_ORIGIN is the deliberate "no console" state (operator
    ceremonies refuse); only a set but unusable origin stops the start-up."""
    settings = Settings(
        **{
            **_PROD_DELIVERY,
            "environment": environment,
            "client_ip_mode": "direct",
            "web_base_url": "https://app.example.com",
            "admin_console_origin": "",
        }
    )
    try:
        settings.validate_for_production()
    except RuntimeError as exc:
        assert "DM_ADMIN_CONSOLE_ORIGIN" not in str(exc)
    with pytest.raises(ValueError):
        settings.operator_console()


def test_a_malformed_sign_in_seed_stops_startup_on_the_local_backend() -> None:
    """Otherwise the API reports ready and every sign-in fails."""
    from app.config import Settings
    from app.main import _verify_master_key_loadable
    from tests.auth_settings import AUTH_SETTINGS

    key = "DossierMDTestOnlyMasterKeyNotARealSecret000="
    settings = Settings(**AUTH_SETTINGS, kms_backend="local", master_key=key, khs_seed="truncated")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="DM_KHS_SEED"):
        _verify_master_key_loadable(settings)
