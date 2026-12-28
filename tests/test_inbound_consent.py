"""Processor consent gates authority before crypto and side effects."""

import datetime
import uuid
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import func, select

import app.db as db
from app.config import get_settings
from app.models.ai_job import AiJob
from app.models.family import Family, Membership, Role
from app.models.inbound_mail import (
    InboundAddress,
    InboundMessage,
    InboundStatus,
    InboundVia,
    TrustedSender,
)
from app.security import boundary
from app.services import ai_queue
from app.services.inbound_mail import addresses, process, receive
from tests.inbound_mail_fixtures import plain_trusted_forward
from tests.inbound_mail_helpers import deliver, drain, only_item, payload_of, setup_account
from tests.test_inbound_foundation import auth_header, consent_body, enable_email_in, register


@pytest.mark.parametrize(
    "consent",
    [
        None,
        {"accepted": False},
        {"accepted": True, "version": "obsolete"},
        {"accepted": True, "fingerprint": None},
        {"accepted": True, "fingerprint": "e" * 64},
    ],
)
@pytest.mark.parametrize("action", ["enable", "rotate"])
async def test_setup_requires_explicit_current_consent(client, monkeypatch, consent, action):
    ctx = await register(client, "consent@example.com")
    await enable_email_in(monkeypatch, hosted=True)
    if action == "rotate":
        ok = await client.post(
            "/me/inbound-address",
            json=await consent_body(client, ctx["token"]),
            headers=auth_header(ctx["token"]),
        )
        assert ok.status_code == 200
    body = (
        {"action": action}
        if consent is None and action == "enable"
        else await consent_body(client, ctx["token"], action)
    )
    if consent is None:
        body.pop("processor_consent", None)
    else:
        body["processor_consent"].update(consent)
    wrap = AsyncMock(side_effect=AssertionError("must not wrap"))
    mint = Mock(side_effect=AssertionError("must not mint"))
    seed = AsyncMock(side_effect=AssertionError("must not seed"))
    monkeypatch.setattr(addresses, "wrap_token", wrap)
    monkeypatch.setattr(addresses, "mint_token", mint)
    monkeypatch.setattr("app.api.inbound_address.seed_login_email", seed)
    async with db.SessionLocal() as session:
        before = [
            (r.id, r.enabled, r.processor_consented_at)
            for r in (await session.scalars(select(InboundAddress))).all()
        ]
        sender_count = await session.scalar(select(func.count()).select_from(TrustedSender))
    response = await client.post(
        "/me/inbound-address", json=body, headers=auth_header(ctx["token"])
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "inbound_processor_consent_required"
    wrap.assert_not_awaited()
    mint.assert_not_called()
    seed.assert_not_awaited()
    async with db.SessionLocal() as session:
        assert [
            (r.id, r.enabled, r.processor_consented_at)
            for r in (await session.scalars(select(InboundAddress))).all()
        ] == before
        assert await session.scalar(select(func.count()).select_from(TrustedSender)) == sender_count


@pytest.mark.parametrize("action", ["enable", "rotate"])
@pytest.mark.parametrize("change", ["retention", "wording", "route"])
async def test_setup_rejects_same_version_policy_change_mid_acceptance(
    client, monkeypatch, action, change
):
    ctx = await register(client, "change@example.com")
    await enable_email_in(monkeypatch, hosted=change == "retention")
    if action == "rotate":
        assert (
            await client.post(
                "/me/inbound-address",
                json=await consent_body(client, ctx["token"]),
                headers=auth_header(ctx["token"]),
            )
        ).status_code == 200
    body = await consent_body(client, ctx["token"], action)
    key, value = {
        "retention": ("inbound_provider_retention_days", 45),
        "wording": (
            "inbound_processor_disclosure",
            "This test route uses revised local processing terms.",
        ),
        "route": ("inbound_processor_route_id", "cli:synthetic-v2"),
    }[change]
    monkeypatch.setattr(get_settings(), key, value)
    fresh = await consent_body(client, ctx["token"], action)
    assert fresh["processor_consent"]["version"] == body["processor_consent"]["version"]
    assert fresh["processor_consent"]["fingerprint"] != body["processor_consent"]["fingerprint"]
    wrap = AsyncMock(side_effect=AssertionError("must not wrap"))
    monkeypatch.setattr(addresses, "wrap_token", wrap)
    response = await client.post(
        "/me/inbound-address", json=body, headers=auth_header(ctx["token"])
    )
    assert response.status_code == 409
    wrap.assert_not_awaited()


async def test_receipt_and_rotate_replay_are_one_binding(client, monkeypatch):
    ctx = await register(client, "replay@example.com")
    await enable_email_in(monkeypatch)
    headers = auth_header(ctx["token"])
    body = await consent_body(client, ctx["token"])
    first = (await client.post("/me/inbound-address", json=body, headers=headers)).json()
    assert first["consent_current"] and first["address_id"]
    seed = AsyncMock(side_effect=AssertionError("replay must not seed"))
    monkeypatch.setattr("app.api.inbound_address.seed_login_email", seed)
    assert (await client.post("/me/inbound-address", json=body, headers=headers)).json() == first
    rotation = await consent_body(client, ctx["token"], "rotate")
    second = (await client.post("/me/inbound-address", json=rotation, headers=headers)).json()
    assert second["address_id"] != first["address_id"]
    assert (
        await client.post("/me/inbound-address", json=rotation, headers=headers)
    ).json() == second
    async with db.SessionLocal() as session:
        rows = (await session.scalars(select(InboundAddress))).all()
        assert len(rows) == 2 and sum(r.enabled for r in rows) == 1
        assert all(
            r.processor_consented_at
            and r.processor_policy_digest == body["processor_consent"]["fingerprint"]
            for r in rows
        )


@pytest.mark.parametrize(
    "denial",
    [
        "legacy",
        "stale",
        "digest",
        "disabled",
        "viewer",
        "departed",
        "erasure",
        "flag",
        "unconfigured",
        "region",
        "route",
        "domain",
        "wording",
    ],
)
async def test_denied_display_and_receive_never_open_crypto(client, monkeypatch, denial):
    ctx = await setup_account(client, monkeypatch, "deny@example.com")
    async with db.SessionLocal() as session:
        row = await addresses.get_active_address(session, ctx.user_id)
        if denial == "legacy":
            row.processor_consented_at = None
        if denial == "stale":
            row.processor_consent_version = "old"
        if denial == "digest":
            row.processor_policy_digest = "0" * 64
        if denial == "disabled":
            row.enabled = False
        member = await session.scalar(select(Membership).where(Membership.user_id == ctx.user_id))
        if denial == "viewer":
            member.role = Role.viewer
        if denial == "departed":
            await session.delete(member)
        if denial == "erasure":
            (
                await session.get(Family, uuid.UUID(ctx.unit_id))
            ).erasure_requested_at = datetime.datetime(2026, 10, 19, 12, tzinfo=datetime.UTC)
        await session.commit()
    if denial == "flag":
        from tests.inbound_mail_helpers import set_flag

        await set_flag(False)
    for name, value in {
        "unconfigured": ("inbound_address_domain", ""),
        "region": ("deployment_region", "us"),
        "route": ("inbound_processor_route_id", "cli:changed"),
        "domain": ("inbound_address_domain", "other.test"),
        "wording": ("inbound_processor_disclosure", "Revised local processing terms."),
    }.items():
        if denial == name:
            monkeypatch.setattr(get_settings(), value[0], value[1])
    unwrap = AsyncMock(side_effect=AssertionError("must not unwrap"))
    monkeypatch.setattr(addresses, "unwrap_token", unwrap)
    monkeypatch.setattr(
        boundary, "open_public_family_cipher", Mock(side_effect=AssertionError("must not open"))
    )
    monkeypatch.setattr(receive, "put_raw", AsyncMock(side_effect=AssertionError("must not store")))
    response = await client.get("/me/inbound-address", headers=auth_header(ctx.token))
    assert response.status_code == 200
    assert response.json()["address"] is None and not response.json()["enabled"]
    assert (await deliver(plain_trusted_forward(), ctx.address)).dropped == 1
    unwrap.assert_not_awaited()
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(InboundMessage)) == 0
        assert await session.scalar(select(func.count()).select_from(AiJob)) == 0


@pytest.mark.parametrize("stage", ["queued", "after_processing", "structural", "full", "finish"])
async def test_revoked_worker_durably_pauses_and_preserves_payload(client, monkeypatch, stage):
    ctx = await setup_account(client, monkeypatch, "queued@example.com")
    assert (await deliver(plain_trusted_forward(), ctx.address)).accepted == 1
    msg = await only_item(ctx.user_id)
    before = await payload_of(msg.id)
    async with db.SessionLocal() as session:
        job = await ai_queue.claim_next_ai_job(session)
        claim = ai_queue.AiJobClaim(job.id, job.attempts)
        await session.commit()

    async def revoke():
        async with db.SessionLocal() as session:
            row = await session.get(InboundAddress, msg.address_id)
            row.processor_consented_at = None
            await session.commit()

    if stage == "queued":
        await revoke()
        monkeypatch.setattr(
            process, "decrypt_raw", AsyncMock(side_effect=AssertionError("decrypt"))
        )
    elif stage == "after_processing":
        original = process._claimed_item
        calls = 0

        async def claimed(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                await revoke()
            return await original(*args, **kwargs)

        monkeypatch.setattr(process, "_claimed_item", claimed)
        monkeypatch.setattr(
            process, "decrypt_raw", AsyncMock(side_effect=AssertionError("decrypt"))
        )
    elif stage in ("structural", "full"):
        original = process.split_isolated

        async def split(*args, **kwargs):
            if stage == "structural" and kwargs["include_data"]:
                raise AssertionError("full split after revocation")
            result = await original(*args, **kwargs)
            if kwargs["include_data"] == (stage == "full"):
                await revoke()
            return result

        monkeypatch.setattr(process, "split_isolated", split)
        from tests.inbound_mail_helpers import patch_trust, trust

        await trust(ctx.user_id, "maya@example.com")
        patch_trust(monkeypatch)
        monkeypatch.setattr(
            process, "extract_free_text", AsyncMock(side_effect=AssertionError("AI"))
        )
    else:
        original = process._finish

        async def finish(*args, **kwargs):
            await revoke()
            return await original(*args, **kwargs)

        monkeypatch.setattr(process, "_finish", finish)
    async with db.SessionLocal() as session:
        result = await process.process_inbound_message(session, msg.id, claim=claim)
    assert result == "policy_paused"
    after = await only_item(ctx.user_id)
    assert after.status == InboundStatus.policy_paused
    assert after.expires_at == msg.expires_at
    assert await payload_of(msg.id) == before
    counts = await client.get(
        f"/families/{ctx.unit_id}/inbox/counts", headers=auth_header(ctx.token)
    )
    assert counts.json()["paused"] == 1 and counts.json()["processing"] == 0


@pytest.mark.parametrize("via", list(InboundVia))
@pytest.mark.parametrize("missing", [False, True])
async def test_each_adapter_requires_exact_binding_and_route(client, monkeypatch, via, missing):
    from tests.test_inbound_foundation import configure_processor_policy

    ctx = await setup_account(client, monkeypatch, "adapter@example.com")
    configure_processor_policy(monkeypatch, via=via, hosted=via == InboundVia.postmark)
    # Re-consent explicitly to this actual route, retiring the earlier CLI binding.
    body = await consent_body(client, ctx.token)
    state = await client.post("/me/inbound-address", json=body, headers=auth_header(ctx.token))
    assert state.status_code == 200
    address = state.json()["address"]
    if missing:
        async with db.SessionLocal() as session:
            row = await addresses.get_active_address(session, ctx.user_id)
            row.processor_consented_at = None
            await session.commit()
    chosen = via if missing else next(v for v in InboundVia if v != via)
    monkeypatch.setattr(
        boundary, "open_public_family_cipher", Mock(side_effect=AssertionError("crypto"))
    )
    monkeypatch.setattr(receive, "put_raw", AsyncMock(side_effect=AssertionError("store")))
    monkeypatch.setattr(ai_queue, "enqueue_ai_job", AsyncMock(side_effect=AssertionError("queue")))
    async with db.SessionLocal() as session:
        result = await receive.receive_message(
            session, None, plain_trusted_forward(), [address], chosen
        )
        assert (result.accepted, result.duplicates, result.dropped) == (0, 0, 1)
        assert await session.scalar(select(func.count()).select_from(InboundMessage)) == 0


async def test_queue_driver_completes_pause_once_without_notification(client, monkeypatch):
    from app.models.schedule import Notification

    ctx = await setup_account(client, monkeypatch, "drain-paused@example.com")
    assert (await deliver(plain_trusted_forward(), ctx.address)).accepted == 1
    msg = await only_item(ctx.user_id)
    before = await payload_of(msg.id)
    async with db.SessionLocal() as session:
        (await session.get(InboundAddress, msg.address_id)).processor_consented_at = None
        await session.commit()
    monkeypatch.setattr(process, "decrypt_raw", AsyncMock(side_effect=AssertionError("raw")))
    assert await drain() == 1
    assert await drain() == 0
    async with db.SessionLocal() as session:
        assert (await session.get(InboundMessage, msg.id)).status == InboundStatus.policy_paused
        job = await session.scalar(select(AiJob).where(AiJob.family_id == uuid.UUID(ctx.unit_id)))
        assert job.status == "done"
        assert (
            await session.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.source_record_id == msg.id)
            )
            == 0
        )
    assert await payload_of(msg.id) == before


@pytest.mark.parametrize("action", ["accept", "always_trust", "retry"])
async def test_reprocessing_denied_before_decrypt_sender_or_queue(client, monkeypatch, action):
    from app.services.inbound_mail import actions

    ctx = await setup_account(client, monkeypatch, "no-reprocess@example.com")
    assert (await deliver(plain_trusted_forward(), ctx.address)).accepted == 1
    msg = await only_item(ctx.user_id)
    async with db.SessionLocal() as session:
        (await session.get(InboundAddress, msg.address_id)).processor_consented_at = None
        row = await session.get(InboundMessage, msg.id)
        row.status = InboundStatus.failed if action == "retry" else InboundStatus.held
        await session.commit()
    monkeypatch.setattr(actions, "decrypt_raw", AsyncMock(side_effect=AssertionError("raw")))
    monkeypatch.setattr(actions, "_enqueue", AsyncMock(side_effect=AssertionError("queue")))
    monkeypatch.setattr(
        actions, "add_accepted_sender", AsyncMock(side_effect=AssertionError("sender"))
    )
    endpoint = "retry" if action == "retry" else "accept"
    response = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/{endpoint}",
        json={"always_trust": action == "always_trust"},
        headers=auth_header(ctx.token),
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "inbound_processor_consent_required"


async def test_legacy_client_off_management_and_malformed_consent(client, monkeypatch):
    ctx = await setup_account(client, monkeypatch, "management@example.com")
    legacy = await client.post(
        "/me/inbound-address", json={"action": "enable"}, headers=auth_header(ctx.token)
    )
    assert legacy.status_code == 409
    body = await consent_body(client, ctx.token)
    body["processor_consent"]["fingerprint"] = "malformed"
    assert (
        await client.post("/me/inbound-address", json=body, headers=auth_header(ctx.token))
    ).status_code == 422
    monkeypatch.setattr(get_settings(), "inbound_address_domain", "")
    listed = await client.get("/me/trusted-senders", headers=auth_header(ctx.token))
    assert listed.status_code == 200
    sid = listed.json()[0]["id"]
    assert (
        await client.delete(f"/me/trusted-senders/{sid}", headers=auth_header(ctx.token))
    ).status_code == 204
    assert (
        await client.post(
            "/me/inbound-address", json={"action": "disable"}, headers=auth_header(ctx.token)
        )
    ).status_code == 200
    assert (await client.get("/me/inbound-address")).status_code == 401
    assert (await client.get("/me/trusted-senders")).status_code == 401


async def test_bound_family_flag_cannot_borrow_another_family_target(client, monkeypatch):
    from app.models.feature_flag import FeatureFlag
    from app.services.inbound_mail.gate import inbound_eligibility

    ctx = await setup_account(client, monkeypatch, "two-families@example.com")
    other = await register(client, "other-family@example.com")
    async with db.SessionLocal() as session:
        session.add(
            Membership(family_id=uuid.UUID(other["unit_id"]), user_id=ctx.user_id, role=Role.member)
        )
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "email_in"))
        flag.default_enabled = False
        flag.rules = {"allow": {"families": [other["unit_id"]]}}
        await session.commit()
        binding = await addresses.get_active_address(session, ctx.user_id)
        decision = await inbound_eligibility(
            session, user_id=ctx.user_id, family_id=uuid.UUID(ctx.unit_id), address_id=binding.id
        )
        assert not decision.allowed and decision.reason == "disabled"
        foreign = await inbound_eligibility(
            session,
            user_id=uuid.UUID(other["user_id"]),
            family_id=uuid.UUID(other["unit_id"]),
            address_id=binding.id,
        )
        assert not foreign.allowed and foreign.reason == "address_ineligible"
    assert (await client.get("/me/inbound-address", headers=auth_header(ctx.token))).json()[
        "address"
    ] is None
    assert (await deliver(plain_trusted_forward(), ctx.address)).dropped == 1


@pytest.mark.parametrize("previous", [None, "foreign", "unknown"])
async def test_rotation_requires_latest_owner_binding(client, monkeypatch, previous):
    ctx = await setup_account(client, monkeypatch, "rotate-owner@example.com")
    other = await setup_account(client, monkeypatch, "rotate-other@example.com")
    body = await consent_body(client, ctx.token, "rotate")
    if previous == "foreign":
        foreign = (await client.get("/me/inbound-address", headers=auth_header(other.token))).json()
        body["previous_address_id"] = foreign["address_id"]
    else:
        body["previous_address_id"] = str(uuid.uuid4()) if previous else None
    wrap = AsyncMock(side_effect=AssertionError("no mint on changed address"))
    monkeypatch.setattr(addresses, "wrap_token", wrap)
    response = await client.post("/me/inbound-address", json=body, headers=auth_header(ctx.token))
    assert response.status_code == 409 and response.json()["detail"] == "inbound_address_changed"
    wrap.assert_not_awaited()


async def test_sender_add_denied_before_confirmation_budget(client, monkeypatch):
    from app.services.inbound_mail import senders

    ctx = await setup_account(client, monkeypatch, "sender-no-consent@example.com")
    async with db.SessionLocal() as session:
        (await addresses.get_active_address(session, ctx.user_id)).processor_consented_at = None
        await session.commit()
    budget = AsyncMock(side_effect=AssertionError("must not charge confirmation"))
    monkeypatch.setattr(senders, "rate_limit", budget)
    response = await client.post(
        "/me/trusted-senders", json={"address": "new@example.org"}, headers=auth_header(ctx.token)
    )
    assert response.status_code == 409
    budget.assert_not_awaited()


async def test_acceptance_timestamp_is_utc_and_inactive_owner_never_unwraps(client, monkeypatch):
    from types import SimpleNamespace

    from app.api.inbound_address import _out
    from app.models.user import User

    ctx = await register(client, "utc-receipt@example.com")
    await enable_email_in(monkeypatch)
    instant = datetime.datetime(2026, 10, 19, 12, tzinfo=datetime.UTC)

    class Clock:
        @staticmethod
        def now(zone):
            assert zone == datetime.UTC
            return instant

    monkeypatch.setattr(addresses, "datetime", SimpleNamespace(datetime=Clock, UTC=datetime.UTC))
    body = await consent_body(client, ctx["token"])
    response = await client.post(
        "/me/inbound-address", json=body, headers=auth_header(ctx["token"])
    )
    assert response.status_code == 200
    async with db.SessionLocal() as session:
        row = await addresses.get_active_address(session, uuid.UUID(ctx["user_id"]))
        assert row.processor_consented_at.replace(tzinfo=datetime.UTC) == instant
        owner = await session.get(User, uuid.UUID(ctx["user_id"]))
        owner.is_active = False
        await session.commit()
        monkeypatch.setattr(
            addresses, "unwrap_token", AsyncMock(side_effect=AssertionError("inactive unwrap"))
        )
        assert (await _out(session, owner)).address is None


@pytest.mark.parametrize("phase", ["queued", "finish"])
async def test_pause_preserves_existing_summary_and_held_notification(client, monkeypatch, phase):
    from app.models.schedule import Notification

    ctx = await setup_account(client, monkeypatch, "preserve-held@example.com")
    assert (await deliver(plain_trusted_forward(subject="#private"), ctx.address)).accepted == 1
    assert await drain() == 1
    msg = await only_item(ctx.user_id)
    assert msg.status == InboundStatus.held
    accepted = await client.post(
        f"/families/{ctx.unit_id}/inbox/{msg.id}/accept", json={}, headers=auth_header(ctx.token)
    )
    assert accepted.status_code == 200
    before = await payload_of(msg.id)
    async with db.SessionLocal() as session:
        bells = (
            await session.execute(
                select(Notification.id, Notification.kind, Notification.source_record_id).where(
                    Notification.source_record_id == msg.id
                )
            )
        ).all()
    assert len(bells) == 1 and before[1] is not None

    async def revoke():
        async with db.SessionLocal() as session:
            (await session.get(InboundAddress, msg.address_id)).processor_consented_at = None
            await session.commit()

    if phase == "queued":
        await revoke()
    else:
        original = process._finish

        async def finish(*args, **kwargs):
            await revoke()
            return await original(*args, **kwargs)

        monkeypatch.setattr(process, "_finish", finish)
    assert await drain() == 1
    assert await payload_of(msg.id) == before
    async with db.SessionLocal() as session:
        assert (await session.get(InboundMessage, msg.id)).status == InboundStatus.policy_paused
        assert (
            await session.execute(
                select(Notification.id, Notification.kind, Notification.source_record_id).where(
                    Notification.source_record_id == msg.id
                )
            )
        ).all() == bells
