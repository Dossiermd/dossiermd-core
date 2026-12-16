# tests/inbound_mail_helpers.py
"""Shared setup for the Email-in worker/API tests.

Message BYTES come from tests/inbound_mail_fixtures.py; logins, auth headers and the
flag/domain switch are the shared helpers in tests/test_inbound_foundation.py (re-exported
here in the tuple shape the mail tests use). This module adds what they need on top: trusted
senders, delivery, the AI queue, and summary/payload readers."""

from __future__ import annotations

import base64
import datetime
import gzip
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

import pytest
from sqlalchemy import select

import app.db as _db
from app.models.feature_flag import FeatureFlag
from app.models.inbound_mail import (
    InboundMessage,
    InboundVia,
    SenderTrust,
    TrustedSender,
    TrustedSenderOrigin,
)
from app.schemas.inbound_mail import InboundSummary
from app.services import ai_queue, malware
from app.services.inbound_mail import process as inbound_process
from app.services.inbound_mail.constants import SCAN_MAX_FILE_BYTES
from app.services.inbound_mail.receive import ReceiveResult, receive_message
from app.services.inbound_mail.trust import from_address
from app.services.inbound_mail.types import TrustResult
from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup
from tests.test_inbound_foundation import auth_header, consent_body, enable_email_in
from tests.test_inbound_foundation import register as register_login

PASSWORD = "correct horse battery staple"
DOMAIN = "in.test.dossiermd.local"
LAB_TEXT = "Haemoglobin 14.2 g/dL (13.0 - 17.0)\nVitamin D 72 nmol/L (50 - 125)\n"


@lru_cache(maxsize=1)
def limits_canary_fixture() -> bytes:
    return gzip.compress(bytes(SCAN_MAX_FILE_BYTES + 1024 * 1024), mtime=0)


class FakeClamd:
    """One shared daemon double: canary and document replies are independent."""

    def __init__(self, response="stream: OK\x00", canary_response=None):
        self.response = response
        self.canary_response = (
            "stream: Heuristics.Limits.Exceeded.MaxFileSize FOUND\x00"
            if canary_response is None
            else canary_response
        )
        self.requests: list[bytes] = []

    async def reply(self, data):
        self.requests.append(data)
        response = self.canary_response if data == limits_canary_fixture() else self.response
        if isinstance(response, Exception):
            raise response
        if callable(response):
            return await response(data)
        return response

    def install(self, monkeypatch):
        from app.config import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings, "clamav_host", "synthetic-clamd")
        monkeypatch.setattr(settings, "malware_scan_fail_closed", False)
        monkeypatch.setattr(malware, "_scanner", None)
        monkeypatch.setattr(malware, "_email_in_scanner", None)
        monkeypatch.setattr(malware, "_limits_cache", {}, raising=False)

        async def instream(scanner, data):
            return await self.reply(data)

        monkeypatch.setattr(malware.ClamAVScanner, "_instream", instream)
        return self


@pytest.fixture
def fake_clamd(monkeypatch):
    return FakeClamd().install(monkeypatch)


def auth(token: str) -> dict[str, str]:
    return auth_header(token)


@dataclass
class Ctx:
    token: str
    unit_id: str
    self_id: str
    user_id: uuid.UUID
    address: str


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


async def set_flag(enabled: bool) -> None:
    """Create or flip the `email_in` flag row (a missing row resolves OFF for this flag)."""
    async with _db.SessionLocal() as session:
        row = (
            await session.execute(select(FeatureFlag).where(FeatureFlag.key == "email_in"))
        ).scalar_one_or_none()
        if row is None:
            session.add(
                FeatureFlag(key="email_in", description="test", default_enabled=enabled, rules={})
            )
        else:
            row.default_enabled = enabled
        await session.commit()


async def turn_on_email_in(monkeypatch, *, via: InboundVia = InboundVia.cli) -> None:
    # Mail delivery has its own tests. Never print confirmation capabilities in worker tests.

    class SilentSender:
        async def send(self, **kwargs) -> None:
            return None

    from app.services import email as email_service

    try:
        current = email_service.get_email_sender()
    except RuntimeError:
        current = None
    # A test that also takes the `mail` fixture keeps that capture: it records every send without
    # printing, and an invited co-member's proof code has to be read back from it.
    if getattr(current, "sent", None) is None:
        monkeypatch.setattr("app.services.email.get_email_sender", SilentSender)
    await enable_email_in(monkeypatch, domain=DOMAIN, via=via, hosted=via == InboundVia.postmark)


async def register(client, email: str) -> tuple[str, str, str, uuid.UUID]:
    """The shared `register`, as the (token, unit_id, self_id, user_id) tuple the tests use."""
    ctx = await register_login(client, email)
    return ctx["token"], ctx["unit_id"], ctx["self_id"], uuid.UUID(ctx["user_id"])


async def enable_address(client, token: str) -> str:
    resp = await client.post(
        "/me/inbound-address", json=await consent_body(client, token), headers=auth(token)
    )
    assert resp.status_code in (200, 201), resp.text
    address = resp.json()["address"]
    assert address and address.endswith("@" + DOMAIN), address
    return address


async def setup_account(
    client, monkeypatch, email: str, *, via: InboundVia = InboundVia.cli
) -> Ctx:
    await turn_on_email_in(monkeypatch, via=via)
    token, unit_id, self_id, user_id = await register(client, email)
    return Ctx(token, unit_id, self_id, user_id, await enable_address(client, token))


async def add_co_member(
    client, owner_token: str, unit_id: str, email: str, role: str, *, mail
) -> str:
    """Invite a second login into the SAME unit (tests/test_graduation.py precedent)."""
    # Inbox setup silences unrelated outbound mail; this ceremony still needs delivered proof.
    from unittest.mock import patch

    with patch("app.services.email.get_email_sender", lambda: mail):
        inv = await client.post(
            f"/units/{unit_id}/invitations",
            json={"email": email, "role": role},
            headers=auth(owner_token),
        )
        assert inv.status_code == 201, inv.text
        resp = await complete_invite_signup(
            client,
            mail,
            path="/auth/register-and-accept",
            body={
                "acceptance": valid_acceptance(),
                "token": inv.json()["token"],
                "password": PASSWORD,
                "display_name": email.split("@")[0],
                "country": "GB",
            },
        )
        assert resp.status_code == 201, resp.text
        token = resp.json()["access_token"]
        if role in ("owner", "admin"):
            uid = (await client.get("/me", headers=auth(token))).json()["id"]
            confirmed = await client.post(
                f"/families/{unit_id}/memberships/{uid}/confirm-role", headers=auth(owner_token)
            )
            assert confirmed.status_code == 200, confirmed.text
            assert confirmed.json()["role"] == role
            assert confirmed.json()["pending_role"] is None
        return token


async def add_person(
    client, token: str, unit_id: str, name: str, birth_date: str | None = None
) -> str:
    body: dict[str, object] = {"display_name": name, "relationship_label": "Child"}
    if birth_date:
        body["birth_date"] = birth_date
    resp = await client.post(f"/families/{unit_id}/members", json=body, headers=auth(token))
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def trust(user_id: uuid.UUID, *addresses: str) -> None:
    """Mark addresses as CONFIRMED trusted senders (skips the confirmation-link dance)."""
    async with _db.SessionLocal() as session:
        for address in addresses:
            row = (
                await session.execute(
                    select(TrustedSender).where(
                        TrustedSender.user_id == user_id, TrustedSender.address == address.lower()
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                session.add(
                    TrustedSender(
                        user_id=user_id,
                        address=address.lower(),
                        origin=TrustedSenderOrigin.own,
                        confirmed_at=_now(),
                    )
                )
            else:
                row.confirmed_at = _now()
        await session.commit()


def patch_trust(monkeypatch) -> None:
    """Replace the DKIM check with "trusted iff the From is a confirmed sender". The DKIM tests cover
    the real path; these tests are about what happens AFTER the verdict."""

    async def fake_classify(raw: bytes, confirmed: set[str], *, dnsfunc=None) -> TrustResult:
        sender = from_address(raw)
        trusted = sender is not None and sender in confirmed
        return TrustResult(
            trust=SenderTrust.trusted if trusted else SenderTrust.unknown,
            from_address=sender,
            dkim_domain="test" if trusted else None,
        )

    monkeypatch.setattr(inbound_process, "classify", fake_classify)


def dkim_sign(raw: bytes, *, domain: str, selector: str = "sel") -> tuple[bytes, Callable]:
    """Sign `raw` with a throwaway RSA key; return (signed bytes, a dkimpy-style dnsfunc that
    serves the matching TXT record). dnsfunc convention = dkimpy's: (name, timeout=5)."""
    import dkim
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    public_der = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    header = dkim.sign(
        raw,
        selector.encode(),
        domain.encode(),
        private_pem,
        include_headers=[b"from", b"to", b"subject", b"date", b"message-id"],
    )
    txt = b"v=DKIM1; k=rsa; p=" + base64.b64encode(public_der)
    wanted = f"{selector}._domainkey.{domain}"

    def dnsfunc(name, timeout=5):
        text = name.decode() if isinstance(name, bytes) else str(name)
        return txt if text.rstrip(".") == wanted else None

    return header + raw, dnsfunc


async def deliver(raw: bytes, to: str) -> ReceiveResult:
    async with _db.SessionLocal() as session:
        return await receive_message(session, None, raw, [to], InboundVia.cli)


async def drain(now: datetime.datetime | None = None) -> int:
    """Run queued AI jobs until the queue is empty; returns how many ran."""
    ran = 0
    while await ai_queue.process_next_ai_job(_db.SessionLocal, now=now):
        ran += 1
    return ran


async def items(user_id: uuid.UUID) -> list[InboundMessage]:
    async with _db.SessionLocal() as session:
        return list(
            (
                await session.execute(
                    select(InboundMessage)
                    .where(InboundMessage.owner_user_id == user_id)
                    .order_by(InboundMessage.received_at)
                )
            ).scalars()
        )


async def only_item(user_id: uuid.UUID) -> InboundMessage:
    rows = await items(user_id)
    assert len(rows) == 1, rows
    return rows[0]


async def summary_of(message_id: uuid.UUID) -> InboundSummary:
    async with _db.SessionLocal() as session:
        msg = await session.get(InboundMessage, message_id)
        assert msg is not None
        return await inbound_process.load_summary(session, msg)


async def payload_of(message_id: uuid.UUID) -> tuple[bytes | None, bytes | None]:
    """(raw_ciphertext, summary_ciphertext) — both deferred, so read them explicitly."""
    async with _db.SessionLocal() as session:
        row = (
            await session.execute(
                select(InboundMessage.raw_ciphertext, InboundMessage.summary_ciphertext).where(
                    InboundMessage.id == message_id
                )
            )
        ).one()
        return row[0], row[1]
