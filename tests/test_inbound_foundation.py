# tests/test_inbound_foundation.py
"""Email in — the foundation: models, migration, flag gate, schemas.

Also the SHARED helpers every later Email-in test imports:
``auth_header``, ``register``, ``enable_email_in`` and ``FakeRedis``.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import subprocess
import sys
import uuid

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

import app.db as _db
from app.config import Settings, get_settings
from app.deps import CurrentUser
from app.extensions import inbound_disclosure
from app.models.document import DocumentType
from app.models.feature_flag import FeatureFlag
from app.models.inbound_mail import (
    OPEN_STATUSES,
    TERMINAL_STATUSES,
    InboundAddress,
    InboundMessage,
    InboundStatus,
    InboundVia,
    SenderTrust,
    TrustedSender,
    TrustedSenderOrigin,
)
from app.models.schedule import CalendarEvent
from app.models.user import User
from app.schemas.inbound_mail import (
    InboundSummary,
    InboxFileAppointment,
    InboxFilePart,
    InboxFileRequest,
    InboxProposalOut,
)
from app.security.principal import Principal
from app.services.feature_flags import KNOWN_FLAGS
from app.services.inbound_mail import constants
from app.services.inbound_mail.gate import (
    email_in_configured,
    email_in_enabled,
    imap_configured,
    postmark_configured,
    require_email_in,
)
from tests.account_acceptance import valid_acceptance
from tests.window_counter import CountsInWindow

_ROOT = pathlib.Path(__file__).resolve().parents[1]


# --- shared helpers (imported by later Email-in tests) -----------------------------------


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def register(client, email: str) -> dict[str, str]:
    """Register a login with its own unit; return token, unit/self/user ids."""
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0].capitalize(),
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    me = (await client.get("/me", headers=auth_header(token))).json()
    unit_id = me["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=auth_header(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return {"token": token, "unit_id": unit_id, "self_id": self_id, "user_id": me["id"]}


def configure_processor_policy(monkeypatch, *, via=InboundVia.cli, hosted=False):
    """Synthetic route metadata only; never grants a user's consent."""
    values = {
        "deployment_kind": "hosted" if hosted else "self_hosted",
        "deployment_region": "eu",
        "inbound_processor_id": "postmark" if hosted else f"operator-{via.value}",
        "inbound_processing_region": "us" if hosted else "local",
        "inbound_provider_retention_days": 7 if hosted else 0,
        "inbound_processor_policy_version": (
            "2026-10-19-postmark-us-r7-v1" if hosted else f"2026-10-19-operator-{via.value}-v1"
        ),
        "inbound_processor_route_id": (
            "postmark:123:inbound"
            if hosted or via == InboundVia.postmark
            else f"{via.value}:synthetic-v1"
        ),
        "inbound_processor_privacy_url": "https://example.test/privacy/email-in",
        "inbound_processor_disclosure": ""
        if hosted
        else (
            f"This test deployment receives mail through its local {via.value.upper()} route "
            "and retains no upstream provider copy."
        ),
    }
    for key, value in values.items():
        monkeypatch.setattr(get_settings(), key, value)
    if hosted:
        # An extension may render the hosted wording itself; the core alone needs one set.
        processor = values["inbound_processor_id"]
        if not inbound_disclosure(get_settings(), processor, processor, "us", 7, ""):
            monkeypatch.setattr(get_settings(), "inbound_processor_disclosure", "Synthetic.")


async def consent_body(client, token, action="enable"):
    state = (await client.get("/me/inbound-address", headers=auth_header(token))).json()
    policy = state["processor_policy"]
    return {
        "action": action,
        "processor_consent": {
            "accepted": True,
            "version": policy["version"],
            "fingerprint": policy["fingerprint"],
        },
        "previous_address_id": state["address_id"],
    }


async def enable_email_in(
    monkeypatch, domain: str = "in.test", *, via=InboundVia.cli, hosted=False
) -> None:
    """Configure a synthetic policy and flag, never a consent receipt."""
    monkeypatch.setattr(get_settings(), "inbound_address_domain", domain)
    configure_processor_policy(monkeypatch, via=via, hosted=hosted)
    async with _db.SessionLocal() as session:
        row = (
            await session.execute(select(FeatureFlag).where(FeatureFlag.key == "email_in"))
        ).scalar_one_or_none()
        if row is None:
            session.add(
                FeatureFlag(key="email_in", description="Email in", default_enabled=True, rules={})
            )
        else:
            row.default_enabled = True
        await session.commit()


class FakeRedis(CountsInWindow):
    """Just enough of redis/arq for rate limits and the AI-queue wake."""

    def __init__(self) -> None:
        self.store: dict[str, int] = {}
        self.expiries: dict[str, int] = {}
        self.jobs: list[str] = []

    async def incr(self, key: str) -> int:
        self.store[key] = self.store.get(key, 0) + 1
        return self.store[key]

    async def expire(self, key: str, seconds: int, *, nx: bool = False) -> bool:
        if key not in self.store or (nx and key in self.expiries):
            return False
        self.expiries[key] = seconds
        return True

    async def enqueue_job(self, name: str, *args, **kwargs) -> None:
        self.jobs.append(name)


async def _user(user_id: str) -> User:
    async with _db.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(user_id))
        assert user is not None
        return user


async def _flags(client, token: str, family_id: str | None = None) -> dict[str, bool]:
    resp = await client.get(
        "/feature-flags",
        params={"family_id": family_id} if family_id else {},
        headers=auth_header(token),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# --- the flag gate -------------------------------------------------------------------------


def test_email_in_ships_default_off() -> None:
    defaults = {key: default for key, _desc, default in KNOWN_FLAGS}
    assert defaults["email_in"] is False


@pytest.mark.asyncio
async def test_feature_flags_hide_email_in_when_unconfigured(client, monkeypatch) -> None:
    ctx = await register(client, "unconfigured@example.com")
    await enable_email_in(monkeypatch)
    monkeypatch.setattr(get_settings(), "inbound_address_domain", "")
    assert (await _flags(client, ctx["token"], ctx["unit_id"]))["email_in"] is False


@pytest.mark.asyncio
async def test_feature_flags_email_in_missing_row_is_off(client, monkeypatch) -> None:
    ctx = await register(client, "norow@example.com")
    monkeypatch.setattr(get_settings(), "inbound_address_domain", "in.test")
    assert (await _flags(client, ctx["token"], ctx["unit_id"]))["email_in"] is False


@pytest.mark.asyncio
async def test_feature_flags_email_in_on_when_configured_and_enabled(client, monkeypatch) -> None:
    ctx = await register(client, "flagon@example.com")
    await enable_email_in(monkeypatch)
    assert (await _flags(client, ctx["token"], ctx["unit_id"]))["email_in"] is True
    assert (await _flags(client, ctx["token"]))["email_in"] is False


@pytest.mark.asyncio
async def test_require_email_in_404s_until_enabled(client, monkeypatch) -> None:
    ctx = await register(client, "gate@example.com")
    user = await _user(ctx["user_id"])
    current = CurrentUser(user=user, principal=Principal.user(str(user.id)))
    family_id = uuid.UUID(ctx["unit_id"])
    async with _db.SessionLocal() as session:
        with pytest.raises(HTTPException) as err:
            await require_email_in(family_id=family_id, current=current, session=session)
        assert err.value.status_code == 404
        assert await email_in_enabled(session, user, family_id=family_id) is False
    await enable_email_in(monkeypatch)
    async with _db.SessionLocal() as session:
        assert (
            await require_email_in(family_id=family_id, current=current, session=session) is current
        )
        assert await email_in_enabled(session, user, family_id=family_id) is True


def test_config_predicates_and_ip_list() -> None:
    bare = Settings(inbound_address_domain="")
    assert not email_in_configured(bare)
    assert not postmark_configured(bare) and not imap_configured(bare)
    s = Settings(
        inbound_address_domain="in.eu.example.com",
        inbound_postmark_user="pm",
        inbound_postmark_password="secret",
        inbound_imap_host="imap.example.com",
        inbound_imap_user="u",
        inbound_imap_password="p",
        inbound_postmark_ips="1.1.1.1, 2.2.2.2",
    )
    assert email_in_configured(s) and postmark_configured(s) and imap_configured(s)
    assert s.inbound_postmark_ips == ["1.1.1.1", "2.2.2.2"]
    # Empty by default: no IP check.
    assert Settings().inbound_postmark_ips == []
    no_password = Settings(inbound_address_domain="in.test", inbound_postmark_user="pm")
    assert not postmark_configured(no_password)


def test_validate_for_production_rejects_bad_inbound_config() -> None:
    s = Settings(
        environment="production",
        inbound_postmark_user="pm",
        inbound_imap_after="archive",
    )
    with pytest.raises(RuntimeError) as err:
        s.validate_for_production()
    assert "DM_INBOUND_POSTMARK_USER requires DM_INBOUND_POSTMARK_PASSWORD" in str(err.value)
    assert "DM_INBOUND_IMAP_AFTER must be 'delete' or 'move:<folder>'" in str(err.value)


# --- models ----------------------------------------------------------------------------------


async def _address_row(session, ctx: dict[str, str], *, enabled: bool = True) -> InboundAddress:
    row = InboundAddress(
        user_id=uuid.UUID(ctx["user_id"]),
        family_id=uuid.UUID(ctx["unit_id"]),
        token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        token_wrapped="d3JhcHBlZA==",
        slug="maya",
        enabled=enabled,
    )
    session.add(row)
    await session.flush()
    return row


def _message_row(address: InboundAddress, dedup: str) -> InboundMessage:
    now = datetime.datetime.now(datetime.UTC)
    return InboundMessage(
        family_id=address.family_id,
        address_id=address.id,
        owner_user_id=address.user_id,
        received_at=now,
        via=InboundVia.cli,
        dedup_hash=dedup,
        status=InboundStatus.received,
        expires_at=now + datetime.timedelta(days=constants.EXPIRY_DAYS),
    )


@pytest.mark.asyncio
async def test_inbound_message_round_trip_and_dedup_is_unique(client) -> None:
    ctx = await register(client, "rows@example.com")
    async with _db.SessionLocal() as session:
        address = await _address_row(session, ctx)
        msg = _message_row(address, "a" * 64)
        session.add(msg)
        await session.commit()
        assert msg.aad_context("raw_ciphertext") == f"inbound:{msg.id}|raw_ciphertext".encode()
        assert msg.raw_storage_backend == "db"
        assert msg.attachment_count == 0 and msg.is_private is False
        session.add(_message_row(address, "a" * 64))
        with pytest.raises(IntegrityError):
            await session.commit()


@pytest.mark.asyncio
async def test_one_enabled_address_per_user(client) -> None:
    ctx = await register(client, "oneaddr@example.com")
    async with _db.SessionLocal() as session:
        await _address_row(session, ctx, enabled=False)
        await _address_row(session, ctx, enabled=True)
        await session.commit()
        session.add(
            InboundAddress(
                user_id=uuid.UUID(ctx["user_id"]),
                family_id=uuid.UUID(ctx["unit_id"]),
                token_hash="b" * 64,
                token_wrapped="x",
                slug="maya",
                enabled=True,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()


@pytest.mark.asyncio
async def test_trusted_sender_unique_per_user(client) -> None:
    ctx = await register(client, "senders@example.com")
    uid = uuid.UUID(ctx["user_id"])
    async with _db.SessionLocal() as session:
        session.add(TrustedSender(user_id=uid, address="a@b.c", origin=TrustedSenderOrigin.own))
        await session.commit()
        session.add(
            TrustedSender(user_id=uid, address="a@b.c", origin=TrustedSenderOrigin.accepted)
        )
        with pytest.raises(IntegrityError):
            await session.commit()


def test_status_sets_and_enums() -> None:
    assert OPEN_STATUSES == {
        InboundStatus.received,
        InboundStatus.processing,
        InboundStatus.policy_paused,
        InboundStatus.ready,
        InboundStatus.held,
        InboundStatus.failed,
    }
    assert TERMINAL_STATUSES == {
        InboundStatus.filed,
        InboundStatus.discarded,
        InboundStatus.expired,
    }
    assert {t.value for t in SenderTrust} == {"trusted", "unknown", "unverified"}
    assert {v.value for v in InboundVia} == {"postmark", "imap", "cli"}


def test_calendar_event_and_document_type_additions() -> None:
    assert DocumentType("email") is DocumentType.email
    columns = CalendarEvent.__table__.c
    assert "document_id" in columns and "external_uid_hash" in columns
    assert columns["document_id"].nullable and columns["external_uid_hash"].nullable


# --- schemas ---------------------------------------------------------------------------------


def test_file_request_defaults_and_limits() -> None:
    req = InboxFileRequest(member_id=uuid.uuid4())
    assert req.keep_email is True and req.private is False
    assert req.parts == [] and req.appointments == []
    assert InboxFilePart(part_id="2").document_type is DocumentType.letter
    assert InboxFilePart(part_id="2").password is None
    with pytest.raises(ValidationError):
        InboxFilePart(part_id="2", password="x" * 257)
    assert InboundSummary().proposal_uid_hashes == {}
    with pytest.raises(ValidationError):
        InboxFileAppointment(proposal_id="txt:0", action="add", time="9:00")
    with pytest.raises(ValidationError):
        InboxFileRequest(
            member_id=uuid.uuid4(),
            parts=[{"part_id": str(i)} for i in range(constants.MAX_ATTACHMENTS + 1)],
        )


def test_inbound_summary_round_trips_as_json() -> None:
    summary = InboundSummary(
        from_address="maya@example.com",
        subject="Fwd: results",
        body_text="hello",
        proposals=[
            InboxProposalOut(
                proposal_id="ics:2:0",
                kind="new",
                date=datetime.date(2026, 10, 14),
                time="09:30",
                confidence=1.0,
                source="ics",
            )
        ],
    )
    again = InboundSummary.model_validate_json(summary.model_dump_json())
    assert again == summary


# --- import hygiene + migration ---------------------------------------------------------------


def test_constants_and_types_import_nothing_privileged() -> None:
    code = (
        "import json, sys\n"
        "import app.services.inbound_mail.constants, app.services.inbound_mail.types\n"
        "bad = sorted(m for m in sys.modules if m.startswith("
        "('app.config', 'app.db', 'app.security', 'app.models')))\n"
        "print(json.dumps(bad))\n"
    )
    out = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", code], cwd=_ROOT, capture_output=True, text=True, check=True
    )
    assert json.loads(out.stdout) == []
    assert constants.INBOUND_PRINCIPAL == Principal.worker("inbound-mail")


# Additive receipts; legacy rows are never interpreted as consent.
def test_processor_receipt_columns_are_nullable_without_defaults():
    columns = InboundAddress.__table__.c
    for name in ("processor_consent_version", "processor_consented_at", "processor_policy_digest"):
        assert name in columns
        assert columns[name].nullable
        assert columns[name].default is None and columns[name].server_default is None
    assert columns.processor_consent_version.type.length == 64
    assert columns.processor_policy_digest.type.length == 64
    assert columns.processor_consented_at.type.timezone


async def test_legacy_and_current_receipts_round_trip_without_backfill(client):
    ctx = await register(client, "receipt@example.com")
    now = datetime.datetime(2026, 10, 19, 12, tzinfo=datetime.UTC)
    async with _db.SessionLocal() as session:
        legacy = await _address_row(session, ctx, enabled=False)
        current = await _address_row(session, ctx)
        current.processor_consent_version = "synthetic-current-v1"
        current.processor_consented_at = now
        current.processor_policy_digest = "a" * 64
        await session.commit()
        ids = legacy.id, current.id
    async with _db.SessionLocal() as session:
        legacy, current = [await session.get(InboundAddress, key) for key in ids]
        assert legacy.processor_consent_version is None
        assert legacy.processor_consented_at is None and legacy.processor_policy_digest is None
        assert current.processor_consent_version == "synthetic-current-v1"
        assert current.processor_consented_at.replace(tzinfo=datetime.UTC) == now
        assert current.processor_policy_digest == "a" * 64


def test_processor_consent_schema_defaults_and_bounds():
    from app.schemas.inbound_mail import (
        InboundAddressAction,
        InboundAddressOut,
        InboundProcessorConsent,
        InboundProcessorPolicyOut,
    )
    from app.services.inbound_mail.policy import processor_policy, processor_policy_digest
    from tests.test_inbound_processor_policy import policy_settings

    action = InboundAddressAction(action="enable")
    assert action.processor_consent is None and action.previous_address_id is None
    out = InboundAddressOut(enabled=False, attachments_scanned=False)
    assert out.consent_required and not out.consent_current and not out.setup_available
    assert out.processor_policy is None and out.address is None and out.address_id is None
    # Old clients decode, but the gate must refuse missing fingerprints.
    assert InboundProcessorConsent(accepted=True, version="v1").fingerprint is None
    consent = InboundProcessorConsent(accepted=True, version="v1", fingerprint="a" * 64)
    assert (
        InboundAddressAction(
            action="rotate", processor_consent=consent, previous_address_id=uuid.uuid4()
        ).processor_consent
        == consent
    )
    for accepted in ("true", 1, 0, None):
        with pytest.raises(ValidationError):
            InboundProcessorConsent(accepted=accepted, version="v1")
    for version in ("", "v" * 65):
        with pytest.raises(ValidationError):
            InboundProcessorConsent(accepted=True, version=version)
    for fingerprint in ("", "A" * 64, "g" * 64, "a" * 63, "a" * 65):
        with pytest.raises(ValidationError):
            InboundProcessorConsent(accepted=True, version="v1", fingerprint=fingerprint)
    policy = processor_policy(policy_settings())
    public = {
        key: getattr(policy, key)
        for key in (
            "version",
            "processor",
            "processing_region",
            "retention_days",
            "disclosure",
            "privacy_url",
        )
    }
    public["fingerprint"] = processor_policy_digest(policy)
    result = InboundProcessorPolicyOut(**public).model_dump()
    assert result == public
    assert (
        not {
            "token",
            "token_hash",
            "token_wrapped",
            "processor_consented_at",
            "route_id",
            "domain",
            "via",
        }
        & result.keys()
    )
    with pytest.raises(ValidationError):
        InboundProcessorPolicyOut(**(public | {"fingerprint": "G" * 64}))


def test_paused_status_is_open_but_not_running():
    assert InboundStatus.policy_paused in OPEN_STATUSES
    assert InboundStatus.policy_paused not in TERMINAL_STATUSES
    from app.services.inbound_mail.process import _RUNNABLE

    assert InboundStatus.policy_paused not in _RUNNABLE
