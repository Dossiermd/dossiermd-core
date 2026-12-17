"""``python -m app.cli bootstrap-owner``: the one-time link that creates the first owner.

A server whose sign-up is by invitation only has no one to send the first invitation. The link
opens sign-up for one account, once, for an hour, and never once any owner exists.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import func, select

import app.db as appdb
from app import selfhost_cli
from app.config import get_settings
from app.models.audit import AuditAction, AuditLog
from app.models.family import Membership, Role
from app.models.instance_setting import InstanceSetting
from app.services import owner_setup
from tests.test_tno_account_support import register, register_finish_body, register_start

pytestmark = pytest.mark.asyncio

PASSWORD = "Correct-Horse-Battery-77!"
INVALID = owner_setup.SETUP_INVALID


@pytest.fixture
def closed(monkeypatch):
    monkeypatch.setattr(get_settings(), "signup_mode", "invite")
    monkeypatch.setattr(get_settings(), "web_base_url", "https://app.example.org")


async def _link(capsys) -> str:
    await selfhost_cli.bootstrap_owner(argparse.Namespace())
    out = capsys.readouterr()
    assert "expires in 60 minutes" in out.err
    url = out.out.strip()
    assert url.startswith("https://app.example.org/register#setup=")
    return parse_qs(urlparse(url).fragment)["setup"][0]


async def _sign_up(client, email: str, token: str | None):
    started, blind = await register_start(client, email=email, password=PASSWORD, setup_token=token)
    if started.status_code != 200:
        return started
    body, _ = register_finish_body(started.json(), blind, email=email, password=PASSWORD)
    if token is not None:
        body["setup_token"] = token
    return await client.post("/auth/opaque/register/finish", json=body)


async def _owners() -> int:
    async with appdb.SessionLocal() as session:
        return int(
            await session.scalar(
                select(func.count()).select_from(Membership).where(Membership.role == Role.owner)
            )
            or 0
        )


@pytest.mark.usefixtures("closed")
async def test_the_link_creates_one_owner_while_sign_up_is_closed(client, capsys):
    token = await _link(capsys)
    finished = await _sign_up(client, "first@example.com", token)
    assert finished.status_code == 201, finished.text
    assert await _owners() == 1
    async with appdb.SessionLocal() as session:
        assert await session.get(InstanceSetting, owner_setup.SETUP_KEY) is None
        actions = set(await session.scalars(select(AuditLog.action)))
    assert {AuditAction.owner_setup_issue, AuditAction.owner_setup_use} <= actions
    # Spent: the same link opens nothing again.
    again = await _sign_up(client, "second@example.com", token)
    assert again.status_code == 400, again.text
    assert again.json()["detail"] == INVALID
    assert await _owners() == 1


@pytest.mark.usefixtures("closed")
async def test_closed_sign_up_without_the_link_still_refuses(client, capsys):
    await _link(capsys)
    refused = await _sign_up(client, "nobody@example.com", None)
    assert refused.status_code == 400
    assert refused.json()["detail"]["code"] == "signup_closed"
    wrong = await _sign_up(client, "nobody@example.com", "not-the-token")
    assert wrong.json()["detail"] == INVALID
    assert await _owners() == 0


@pytest.mark.usefixtures("closed")
async def test_an_expired_link_is_refused(client, capsys):
    token = await _link(capsys)
    async with appdb.SessionLocal() as session:
        row = await session.get(InstanceSetting, owner_setup.SETUP_KEY)
        assert row is not None
        past = datetime.now(UTC) - timedelta(seconds=1)
        row.value = {**row.value, "expires_at": past.isoformat()}
        await session.commit()
    refused = await _sign_up(client, "late@example.com", token)
    assert refused.json()["detail"] == INVALID
    assert await _owners() == 0


@pytest.mark.usefixtures("closed")
async def test_a_new_link_replaces_the_old_one(client, capsys):
    old = await _link(capsys)
    new = await _link(capsys)
    assert (await _sign_up(client, "old@example.com", old)).json()["detail"] == INVALID
    assert (await _sign_up(client, "new@example.com", new)).status_code == 201


async def test_no_link_once_an_owner_exists(client, capsys, monkeypatch):
    monkeypatch.setattr(get_settings(), "web_base_url", "https://app.example.org")
    await register(client, email="owner@example.com", password=PASSWORD)
    with pytest.raises(selfhost_cli.SelfHostCliError, match="an owner already exists"):
        await selfhost_cli.bootstrap_owner(argparse.Namespace())
    assert capsys.readouterr().out == ""


@pytest.mark.usefixtures("closed")
async def test_a_link_issued_before_an_owner_appeared_is_dead(client, capsys, monkeypatch):
    token = await _link(capsys)
    monkeypatch.setattr(get_settings(), "signup_mode", "open")
    await register(client, email="owner@example.com", password=PASSWORD)
    refused = await _sign_up(client, "late@example.com", token)
    assert refused.json()["detail"] == INVALID
    assert await _owners() == 1


async def test_no_link_without_a_web_address(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "web_base_url", "")
    monkeypatch.setattr(get_settings(), "public_base_url", "")
    monkeypatch.setattr(get_settings(), "environment", "production")
    with pytest.raises(selfhost_cli.SelfHostCliError, match="DM_WEB_BASE_URL"):
        await selfhost_cli.bootstrap_owner(argparse.Namespace())
