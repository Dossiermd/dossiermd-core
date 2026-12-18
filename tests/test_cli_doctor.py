"""``python -m app.cli doctor`` and ``server-fingerprint``.

doctor prints PASS or FAIL with a one-line fix for each check and exits non-zero when any
check fails; server-fingerprint prints what the "Verify server security keys" dialog shows.
"""

from __future__ import annotations

import argparse

import httpx
import pytest

from app import selfhost_cli
from app.config import get_settings
from app.security.opaque import b64u_decode
from app.security.vault_grant import server_key_dialog_value

pytestmark = pytest.mark.asyncio


def _args(**kw) -> argparse.Namespace:
    return argparse.Namespace(**{"send_to": None, "ca_file": None, **kw})


async def _passing(args):
    return None


async def test_server_fingerprint_matches_what_the_apps_show(client, capsys, monkeypatch):
    asked: list[str] = []

    async def from_api(api_url):
        asked.append(api_url)
        return (await client.get("/auth/vault-epoch")).json()

    monkeypatch.setattr(selfhost_cli, "_vault_epoch", from_api)
    epoch = await from_api("first")
    issuer = b64u_decode(epoch["epoch"]["issuer_public_key"])
    pub_recovery = b64u_decode(epoch["pub_recovery"]) if epoch["pub_recovery"] else None
    await selfhost_cli.server_fingerprint(_args(api_url="http://localhost:8000"))
    assert capsys.readouterr().out.strip() == server_key_dialog_value(issuer, pub_recovery)
    assert asked[-1] == "http://localhost:8000"


async def test_server_fingerprint_with_no_api_says_so(monkeypatch):
    async def down(api_url):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(selfhost_cli, "_vault_epoch", down)
    with pytest.raises(selfhost_cli.SelfHostCliError, match="is it running"):
        await selfhost_cli.server_fingerprint(_args(api_url="http://localhost:8000"))


async def test_doctor_passes_when_every_check_passes(monkeypatch, capsys):
    monkeypatch.setattr(selfhost_cli, "CHECKS", [("one", _passing), ("two", _passing)])
    await selfhost_cli.doctor(_args())
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("DossierMD ")
    assert out[1:] == ["PASS  one", "PASS  two"]


async def test_doctor_fails_with_a_fix_and_never_prints_exception_text(monkeypatch, capsys):
    async def failing(args):
        return "do this"

    async def crashing(args):
        raise RuntimeError("postgresql://dm:hunter2@db/dm")

    monkeypatch.setattr(
        selfhost_cli, "CHECKS", [("ok", _passing), ("bad", failing), ("broken", crashing)]
    )
    with pytest.raises(selfhost_cli.SelfHostCliError, match="2 check"):
        await selfhost_cli.doctor(_args())
    out = capsys.readouterr().out
    assert "PASS  ok" in out
    assert "FAIL  bad: do this" in out
    assert "FAIL  broken: the check could not run (RuntimeError)" in out
    assert "hunter2" not in out


async def test_the_test_message_is_sent_only_when_asked(monkeypatch, capsys):
    from app.services.email import MailResult

    sent: list[str] = []

    async def send_email(intent, subject, text):
        sent.append(intent.to)
        assert intent.purpose == "secops"
        return MailResult("sent")

    monkeypatch.setattr("app.services.email.send_email", send_email)
    monkeypatch.setattr(selfhost_cli, "CHECKS", [])
    await selfhost_cli.doctor(_args())
    assert sent == []
    await selfhost_cli.doctor(_args(send_to="me@example.org"))
    assert sent == ["me@example.org"]
    assert "PASS  test message sent" in capsys.readouterr().out


async def test_an_unsent_test_message_fails(monkeypatch):
    from app.services.email import MailResult

    async def send_email(intent, subject, text):
        return MailResult("failed")

    monkeypatch.setattr("app.services.email.send_email", send_email)
    assert "(failed)" in await selfhost_cli._check_mail(_args(send_to="me@example.org"))


async def test_a_development_server_fails_the_production_check(monkeypatch):
    monkeypatch.setattr(get_settings(), "environment", "development")
    assert "DM_ENVIRONMENT=production" in (await selfhost_cli._check_production(_args()))


async def test_a_dossiermd_com_value_is_named(monkeypatch):
    monkeypatch.setattr(get_settings(), "web_base_url", "https://app.eu.dossiermd.com")
    fix = await selfhost_cli._check_no_default_domain(_args())
    assert fix is not None and "DM_WEB_BASE_URL" in fix
    monkeypatch.setattr(get_settings(), "web_base_url", "https://app.example.org")
    assert await selfhost_cli._check_no_default_domain(_args()) is None


async def test_the_ledger_check_writes_and_removes_a_probe(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "blob_backend", "db")
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))
    assert await selfhost_cli._check_ledger(_args()) is None
    assert not any(p.is_file() for p in tmp_path.rglob("*"))
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(blocker))
    assert "DM_ERASURE_LEDGER_DIR" in (await selfhost_cli._check_ledger(_args()))


async def test_an_unresolvable_proxy_service_is_named(monkeypatch):
    monkeypatch.setattr(get_settings(), "trusted_proxy_peers", ["service:no-such-edge-x7"])
    fix = await selfhost_cli._check_proxy_peers(_args())
    assert fix is not None and "no-such-edge-x7" in fix
    monkeypatch.setattr(get_settings(), "trusted_proxy_peers", ["203.0.113.7"])
    assert await selfhost_cli._check_proxy_peers(_args()) is None


async def test_the_web_checks_need_https_and_a_200_through_the_edge(monkeypatch):
    seen: list[str] = []
    status = {"code": 200}

    async def fake_get(args, url):
        seen.append(url)
        return httpx.Response(status["code"])

    monkeypatch.setattr(selfhost_cli, "_get", fake_get)
    monkeypatch.setattr(get_settings(), "web_base_url", "http://app.example.org")
    assert "https://" in (await selfhost_cli._check_https(_args()))
    assert seen == []
    monkeypatch.setattr(get_settings(), "web_base_url", "https://app.example.org/")
    assert await selfhost_cli._check_https(_args()) is None
    assert await selfhost_cli._check_auth_route(_args()) is None
    assert seen == [
        "https://app.example.org/api/healthz",
        "https://app.example.org/api/auth/account-policy",
    ]
    status["code"] = 502
    assert "502" in (await selfhost_cli._check_auth_route(_args()))


async def test_a_bad_certificate_is_a_failure_with_a_fix(monkeypatch):
    async def refused(args, url):
        raise httpx.ConnectError("certificate verify failed")

    monkeypatch.setattr(selfhost_cli, "_get", refused)
    monkeypatch.setattr(get_settings(), "web_base_url", "https://app.example.org")
    assert "--ca-file" in (await selfhost_cli._check_https(_args()))


async def test_the_commands_are_on_the_cli():
    from app.cli import build_parser

    parser = build_parser()
    assert parser.parse_args(["doctor", "--send-to", "a@b.c"]).send_to == "a@b.c"
    assert parser.parse_args(["server-fingerprint"]).command == "server-fingerprint"
    assert parser.parse_args(["bootstrap-owner"]).command == "bootstrap-owner"
