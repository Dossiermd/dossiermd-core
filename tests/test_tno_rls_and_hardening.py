"""Regression tests for split-role PostgreSQL RLS, mail-split isolation,
and outbound egress allowlist enforcement."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from httpx import ASGITransport
from pydantic import SecretStr

from app.config import get_settings
from app.security.egress_guard import check_egress_url, is_allowed_egress_host
from app.security.grant_context import with_vault_bundle
from app.security.rls import (
    TENANT_RLS_TABLES,
    active_rls_family_ids,
    bind_session_rls_context,
    build_rls_policy_sql,
    with_rls_families,
)
from app.security.vault_grant import VaultKeyBundle
from app.services.inbound_mail import split_sandbox
from app.services.inbound_mail.mail_split_service import create_mail_split_app
from app.services.inbound_mail.split_sandbox import (
    SplitFailed,
    parse_ics_isolated,
    set_mail_split_transport_for_tests,
    split_isolated,
)
from tests.device_transport import forget_devices


def test_rls_policy_ddl_and_postgres_session_guc_binding():
    forget_devices()  # other tests' families, whose keys the harness would offer here
    for tbl in TENANT_RLS_TABLES:
        ddl = build_rls_policy_sql(tbl)
        assert len(ddl) == 4
        assert f'ALTER TABLE "{tbl}" ENABLE ROW LEVEL SECURITY' == ddl[0]
        # Never forced: the owner runs pg_dump, which refuses a table whose policies bind it.
        assert f'ALTER TABLE "{tbl}" NO FORCE ROW LEVEL SECURITY' == ddl[1]
        assert f'ALTER TABLE "{tbl}" FORCE ROW LEVEL SECURITY' not in ddl
        assert "TO PUBLIC" in ddl[3]
        assert "current_setting('app.allowed_family_ids', true)" in ddl[3]
        # Fail closed, with no session switch that turns the policy off.
        assert "rls_mode" not in ddl[3]

    with pytest.raises(ValueError):
        build_rls_policy_sql("measurements; DROP TABLE users")

    f1 = uuid.UUID("11111111-1111-4111-8111-111111111111")
    f2 = uuid.UUID("22222222-2222-4222-8222-222222222222")

    # 1. Explicit with_rls_families binds sorted CSV on PostgreSQL, no-op on SQLite
    pg_conn = MagicMock()
    pg_conn.dialect = SimpleNamespace(name="postgresql")
    sqlite_conn = MagicMock()
    sqlite_conn.dialect = SimpleNamespace(name="sqlite")
    fake_session = SimpleNamespace(info={})

    with with_rls_families([f2, f1]):
        bind_session_rls_context(fake_session, sqlite_conn)  # type: ignore[arg-type]
        sqlite_conn.execute.assert_not_called()

        bind_session_rls_context(fake_session, pg_conn)  # type: ignore[arg-type]
        pg_conn.execute.assert_called_once()
        params = pg_conn.execute.call_args[0][1]
        assert params == {"csv": f"{f1},{f2}"}
        assert fake_session.info["rls_allowed_family_ids"] == f"{f1},{f2}"

    # 2. Automatic derivation from active VaultKeyBundle in GrantRequestContext
    bundle = VaultKeyBundle(
        family_id=f1,
        key_epoch=1,
        dk_standard=bytearray(b"\x11" * 32),
        dk_private=None,
    )
    with with_vault_bundle(bundle):
        assert active_rls_family_ids() == frozenset({f1})


def test_rls_scope_ignores_unverified_and_refused_grant_bundles():
    """A grant is opened before any membership check: its family id is a claim, not scope."""
    from fastapi import HTTPException

    from app.security.grant_context import GrantRequestContext, _grant_ctx, _refuse

    def _bundle(fid: uuid.UUID) -> VaultKeyBundle:
        return VaultKeyBundle(
            family_id=fid, key_epoch=1, dk_standard=bytearray(b"\x22" * 32), dk_private=None
        )

    unchecked, refused, checked = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    refused_bundle = _bundle(refused)
    ctx = GrantRequestContext(
        bundles={
            unchecked: _bundle(unchecked),
            refused: refused_bundle,
            checked: _bundle(checked),
        },
        checked={refused, checked},
    )
    tok = _grant_ctx.set(ctx)
    try:
        _refuse(ctx, refused, HTTPException(status_code=403, detail="no"))
        assert refused not in ctx.bundles
        assert bytes(refused_bundle.dk_standard) == b"\x00" * 32
        assert active_rls_family_ids() == frozenset({checked})
    finally:
        ctx.clear()
        _grant_ctx.reset(tok)


@pytest.mark.asyncio
async def test_mail_split_routes_mime_and_ics_remotely_without_local_child(monkeypatch):
    token = "mail-split-token-" + "x" * 32
    split_app = create_mail_split_app(token)
    set_mail_split_transport_for_tests(ASGITransport(app=split_app))

    settings = get_settings()
    monkeypatch.setattr(settings, "mail_split_url", "http://mail-split.internal")
    monkeypatch.setattr(settings, "mail_split_token", SecretStr(token))

    async def private(url, **_kw):
        assert url == "http://mail-split.internal"
        return ("10.0.0.9",)

    monkeypatch.setattr("app.services.net_guard.resolve_private_service_url", private)

    # Prove caller NEVER invokes local _split_in_child / _ics_in_child when mail-split is set.
    def _forbid_local(*_a, **_kw):
        raise AssertionError("local child must not run in api/worker when mail-split is set")

    monkeypatch.setattr(split_sandbox, "_split_in_child", _forbid_local)
    monkeypatch.setattr(split_sandbox, "_ics_in_child", _forbid_local)

    try:
        raw_mime = (
            b"From: lab@example.org\r\n"
            b"Subject: Cardiology Report\r\n"
            b"MIME-Version: 1.0\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
            b"Sinus rhythm normal."
        )
        res = await split_isolated(raw_mime, include_data=True)
        assert res.subject == "Cardiology Report"
        assert "Sinus rhythm normal." in res.body_text

        raw_ics = (
            b"BEGIN:VCALENDAR\r\n"
            b"VERSION:2.0\r\n"
            b"BEGIN:VEVENT\r\n"
            b"UID:evt-1@example.org\r\n"
            b"DTSTART:20261215T090000Z\r\n"
            b"DTEND:20261215T093000Z\r\n"
            b"SUMMARY:Follow-up Consult\r\n"
            b"END:VEVENT\r\n"
            b"END:VCALENDAR\r\n"
        )
        proposals = await parse_ics_isolated(raw_ics, "UTC", part_id="1")
        assert len(proposals) == 1
        assert proposals[0].title == "Follow-up Consult"

        # A wrong mail-split token fails closed without falling back to a local child.
        monkeypatch.setattr(settings, "mail_split_token", SecretStr("wrong-" + "y" * 32))
        with pytest.raises(SplitFailed, match="mail-split status 401"):
            await split_isolated(raw_mime, include_data=True)
    finally:
        set_mail_split_transport_for_tests(None)


def test_outbound_egress_allowlist_permits_vpc_and_providers_and_blocks_exfil():
    # Loopback, RFC1918 VPC, Docker service names, and approved providers pass
    assert is_allowed_egress_host("127.0.0.1") is True
    assert is_allowed_egress_host("10.24.0.15") is True
    assert is_allowed_egress_host("postgres") is True
    assert is_allowed_egress_host("api.pwnedpasswords.com") is True
    assert is_allowed_egress_host("api.ouraring.com") is True

    # Unknown external host and raw public IP are rejected
    assert is_allowed_egress_host("exfil.attacker.example") is False
    assert is_allowed_egress_host("198.51.100.42") is False

    check_egress_url("https://api.pwnedpasswords.com/range/ABCDE", mode="enforce")
    with pytest.raises(PermissionError, match="outbound egress blocked"):
        check_egress_url("https://exfil.attacker.example/drop", mode="enforce")
    with pytest.raises(PermissionError, match="outbound egress blocked"):
        check_egress_url("http://198.51.100.42:8443/steal", mode="enforce")


def test_the_egress_allowlist_reads_the_one_outside_host_list(monkeypatch):
    """One list of outside hosts: the egress guard and the tripwire (exec_guard) both read
    app/security/outbound_hosts.py, so a host added there is allowed by both, and a host the
    server never contacts (a vendor's browser sign-in page) is on neither."""
    from app.config import get_settings
    from app.security.egress_guard import configured_allowed_hosts
    from app.security.outbound_hosts import allowed_hosts

    monkeypatch.delenv("DM_EGRESS_EXTRA_HOSTS", raising=False)
    assert configured_allowed_hosts() == allowed_hosts(get_settings())
    assert is_allowed_egress_host("cloud.ouraring.com") is False  # Oura's sign-in page
    monkeypatch.setattr(get_settings(), "recovery_hsm_url", "https://recovery.example.net")
    monkeypatch.setattr(get_settings(), "egress_allowed_hosts", "a.example.net, b.example.net")
    assert {"recovery.example.net", "a.example.net", "b.example.net"} <= configured_allowed_hosts()


def test_the_egress_allowlist_never_allows_aws_shared_s3_endpoints(monkeypatch):
    """A bucket set with no endpoint names AWS's shared S3 endpoints for the tripwire, but the
    egress guard allows only the bucket's own name: a path-style request through
    s3.amazonaws.com reaches any bucket, an attacker's included."""
    from app.config import get_settings
    from app.security.egress_guard import configured_allowed_hosts
    from app.security.outbound_hosts import allowed_hosts

    monkeypatch.delenv("DM_EGRESS_EXTRA_HOSTS", raising=False)
    settings = get_settings()
    monkeypatch.setattr(settings, "blob_s3_bucket", "dm-blobs")
    monkeypatch.setattr(settings, "blob_s3_endpoint_url", "")
    monkeypatch.setattr(settings, "blob_s3_region", "eu-west-1")
    shared = {"s3.amazonaws.com", "s3.eu-west-1.amazonaws.com"}
    assert shared <= allowed_hosts(settings)  # the tripwire still expects them
    egress = configured_allowed_hosts()
    assert not shared & egress
    assert {"dm-blobs.s3.amazonaws.com", "dm-blobs.s3.eu-west-1.amazonaws.com"} <= egress
    assert is_allowed_egress_host("s3.eu-west-1.amazonaws.com") is False
    assert is_allowed_egress_host("dm-blobs.s3.eu-west-1.amazonaws.com") is True
    # A region written in another case still names the same shared endpoint.
    for region in ("EU-West-1", " eu-west-1 "):
        monkeypatch.setattr(settings, "blob_s3_region", region)
        assert "s3.eu-west-1.amazonaws.com" in allowed_hosts(settings)
        assert "s3.eu-west-1.amazonaws.com" not in configured_allowed_hosts()
    assert is_allowed_egress_host("S3.EU-WEST-1.AMAZONAWS.COM.") is False
    monkeypatch.setattr(settings, "blob_s3_region", "eu-west-1")
    # An endpoint the operator wrote out is theirs to allow, as before.
    monkeypatch.setattr(
        settings, "audit_sink_s3_endpoint_url", "https://s3.eu-west-1.amazonaws.com"
    )
    assert "s3.eu-west-1.amazonaws.com" in configured_allowed_hosts()


@pytest.mark.asyncio
async def test_mail_split_refuses_a_public_service_address(monkeypatch):
    """DM_MAIL_SPLIT_URL receives decrypted mail: like the parser runner it must be a private
    service origin, and nothing is posted to any other address."""
    settings = get_settings()
    monkeypatch.setattr(settings, "mail_split_url", "https://mail-split.example")
    monkeypatch.setattr(settings, "mail_split_token", SecretStr("t" * 40))

    async def public(url, **_kw):
        raise ValueError("invalid private service origin")

    monkeypatch.setattr("app.services.net_guard.resolve_private_service_url", public)
    with pytest.raises(SplitFailed, match="address refused"):
        await split_isolated(b"Subject: x\r\n\r\nbody", include_data=False)
