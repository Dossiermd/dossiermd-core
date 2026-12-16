"""Real HTTP/metadata regressions for the remaining target-family consumers."""

import pytest

from app import db
from app.models.feature_flag import FeatureFlag
from tests.policy_assertions import no_policy_effects
from tests.quota_cases import legacy_create_unit
from tests.target_policy_helpers import make_policy_case
from tests.test_measurements import _auth


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["food-estimate/status", "hub-templates"])
async def test_flag_dependency_returns_validation_error_for_malformed_family(client, path):
    case = await make_policy_case(client)
    response = await client.get(f"/families/not-a-uuid/{path}", headers=_auth(case.token))
    assert response.status_code == 422, response.text
    error = response.json()["detail"][0]
    assert error["loc"] == ["path", "family_id"]
    assert error["type"] == "uuid_parsing"
    assert (await client.get("/me", headers=_auth(case.token))).status_code == 200


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "feature,path", [("food_estimate", "food-estimate/status"), ("condition_hubs", "hub-templates")]
)
async def test_dependency_cannot_borrow_another_familys_allow(client, monkeypatch, feature, path):
    case = await make_policy_case(client)
    async with db.SessionLocal() as session:
        session.add(
            FeatureFlag(
                key=feature,
                default_enabled=False,
                rules={"allow": {"families": [str(case.allowed_family_id)]}},
            )
        )
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        response = await client.get(
            f"/families/{case.denied_family_id}/{path}", headers=_auth(case.token)
        )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "feature not available"
    effects.assert_zero()
    assert (await client.get("/me", headers=_auth(case.token))).status_code == 200


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_voice_transcription_without_family_refuses_before_reading_audio(client, monkeypatch):
    case = await make_policy_case(client)
    with no_policy_effects(monkeypatch) as effects:
        response = await client.post(
            "/voice/transcribe",
            headers=_auth(case.token),
            files={"file": ("voice.webm", b"synthetic", "audio/webm")},
        )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "feature not available"
    effects.assert_zero()


@pytest.mark.asyncio
async def test_ingress_prefilter_uses_registry_default_and_targeted_allow(client):
    from app.config import get_settings
    from app.services.feature_flags import feature_may_be_enabled

    get_settings().inbound_address_domain = "inbound.example.com"
    async with db.SessionLocal() as session:
        assert not await feature_may_be_enabled(session, "email_in")
        row = FeatureFlag(key="email_in", default_enabled=False, rules={})
        session.add(row)
        await session.commit()
        assert not await feature_may_be_enabled(session, "email_in")
        row.rules = {"allow": {"countries": ["GB"]}}
        await session.commit()
        assert await feature_may_be_enabled(session, "email_in")
        assert not await feature_may_be_enabled(session, "unknown")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,dataset", [("execute", "archive"), ("use", "intake_link")])
async def test_admin_execution_cannot_use_member_availability(client, kind, dataset):
    from app.services.feature_flags import PolicyAction, PolicyActor, evaluate_target_policy

    case = await make_policy_case(client)
    async with db.SessionLocal() as session:
        decision = await evaluate_target_policy(
            session,
            PolicyActor(case.user_id),
            case.denied_family_id,
            None,
            PolicyAction(kind, dataset),
        )
    assert decision.allowed is False


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "feature,scope,path",
    [
        ("measurements", "measurements:read", "measurements"),
        ("documents", "documents:read", "documents"),
        ("labs", "labs:read", "labs"),
        ("supplements", "supplements:read", "supplements"),
    ],
)
async def test_pat_domain_refuses_even_when_public_api_is_on(
    client, monkeypatch, feature, scope, path
):
    from tests.test_api_v1 import _ctx, _mint

    token, family_id, _ = await _ctx(client, f"domain-{feature}@example.com")
    pat = await _mint(client, token, [scope])
    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key=feature, default_enabled=False))
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        response = await client.get(f"/api/v1/{path}", headers=_auth(pat))
    assert response.status_code == 404, response.text
    assert response.json()["error"]["message"] == "feature not available"
    effects.assert_zero()


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_direct_assistant_access_rechecks_feature(client, monkeypatch):
    from fastapi import HTTPException

    from app.services.assistant_threads import lock_assistant_access

    case = await make_policy_case(client)
    case.prepared_feature = "assistant"
    await case.set_denial("flag_off")
    with no_policy_effects(monkeypatch) as effects, pytest.raises(HTTPException) as error:
        async with db.SessionLocal() as session:
            await lock_assistant_access(
                session, family_id=case.denied_family_id, user_id=case.user_id, write=True
            )
    assert error.value.status_code == 404
    effects.assert_zero()


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_voice_apply_rechecks_kind_and_never_opens_cipher(client, monkeypatch):
    case = await make_policy_case(client)
    case.prepared_feature = "measurements"
    await case.set_denial("flag_off")
    with no_policy_effects(monkeypatch) as effects:
        response = await client.post(
            f"/families/{case.denied_family_id}/voice-intent/apply",
            headers=_auth(case.token),
            json={
                "kind": "measurement",
                "member_id": str(case.denied_member_id),
                "metric_type": "weight",
                "value": 80,
                "unit": "kg",
            },
        )
    assert response.status_code == 404, response.text
    effects.assert_zero()


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_assistant_author_can_erase_when_feature_is_off(client, monkeypatch):
    from tests.test_assistant_authority import assistant_author_case

    author, other, family, thread = await assistant_author_case(client)
    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key="assistant", default_enabled=False))
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        foreign = await client.delete(
            f"/families/{family}/assistant/threads/{thread}", headers=_auth(other)
        )
        response = await client.delete(
            f"/families/{family}/assistant/threads/{thread}", headers=_auth(author)
        )
    assert foreign.status_code == 404
    assert response.status_code == 204, response.text
    effects.assert_zero()


@pytest.mark.asyncio
async def test_received_attachment_remains_readable_when_receiving_is_off(client, monkeypatch):
    from app.config import get_settings
    from tests.inbound_mail_fixtures import forward_with_text_attachment
    from tests.inbound_mail_helpers import (
        auth,
        deliver,
        drain,
        only_item,
        patch_trust,
        set_flag,
        setup_account,
        summary_of,
        trust,
    )

    ctx = await setup_account(client, monkeypatch, "history-policy@example.com")
    sender = "sender@mail.example"
    await trust(ctx.user_id, sender)
    patch_trust(monkeypatch)
    assert (
        await deliver(
            forward_with_text_attachment(
                sender=sender, filename="history.txt", text="Synthetic history"
            ),
            ctx.address,
        )
    ).accepted == 1
    assert await drain() == 1
    item = await only_item(ctx.user_id)
    summary = await summary_of(item.id)
    part = next(p for p in summary.parts if p.kind == "attachment")
    await set_flag(False)
    get_settings().inbound_address_domain = ""
    response = await client.get(
        f"/families/{ctx.unit_id}/inbox/{item.id}/parts/{part.part_id}", headers=auth(ctx.token)
    )
    assert response.status_code == 200, response.text
    assert b"Synthetic history" in response.content


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_stored_inbound_family_cannot_borrow_other_family_allow(client, monkeypatch):
    from sqlalchemy import select

    from tests.inbound_mail_fixtures import plain_trusted_forward
    from tests.inbound_mail_helpers import auth, deliver, setup_account

    ctx = await setup_account(client, monkeypatch, "stored-target@example.com")
    other = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Allowed elsewhere", "password": "correct horse battery staple"},
        headers=auth(ctx.token),
    )
    assert other.status_code == 201, other.text
    async with db.SessionLocal() as session:
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "email_in"))
        flag.default_enabled = False
        flag.rules = {"allow": {"families": [other.json()["id"]]}}
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        result = await deliver(plain_trusted_forward(), ctx.address)
    assert result.accepted == 0
    effects.assert_zero()


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_explanation_read_and_generation_use_only_source_family(client, monkeypatch):
    from sqlalchemy import select

    from tests.test_record_explanation_lifecycle import _setup

    ctx, _, source = await _setup(client)
    headers = _auth(ctx[0])
    path = f"/families/{ctx[1]}/record-explanations"
    payload = {"source": source.model_dump(mode="json"), "mode": "basic"}
    created = await client.post(path, headers=headers, json=payload)
    assert created.status_code == 200, created.text
    other = await legacy_create_unit(
        client,
        "/units",
        headers=headers,
        json={"name": "Allowed elsewhere", "password": "correct horse battery staple"},
    )
    assert other.status_code == 201, other.text
    async with db.SessionLocal() as session:
        flag = await session.scalar(
            select(FeatureFlag).where(FeatureFlag.key == "record_explanations")
        )
        flag.default_enabled = False
        flag.rules = {"allow": {"families": [other.json()["id"]]}}
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        read = await client.get(f"{path}/{created.json()['id']}", headers=headers)
        generate = await client.post(path, headers=headers, json=payload)
    assert read.status_code == generate.status_code == 404
    effects.assert_zero()


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_inbox_accept_rechecks_owner_after_commit_before_summary(client, monkeypatch):
    from sqlalchemy import delete

    from app.api import inbox
    from app.models.family import Membership
    from tests.inbound_mail_fixtures import plain_trusted_forward
    from tests.inbound_mail_helpers import (
        auth,
        deliver,
        drain,
        only_item,
        patch_trust,
        setup_account,
    )

    ctx = await setup_account(client, monkeypatch, "accept-policy@example.com")
    patch_trust(monkeypatch)
    assert (await deliver(plain_trusted_forward(), ctx.address)).accepted == 1
    assert await drain() == 1
    item = await only_item(ctx.user_id)

    async def revoke_after_commit(redis):
        async with db.SessionLocal() as session:
            await session.execute(delete(Membership).where(Membership.user_id == ctx.user_id))
            await session.commit()
        # Count only effects after the authorized acceptance commit.
        effects.boundary_opens = effects.kms_unwraps = 0
        effects.vendor_calls = effects.email_sends = 0

    monkeypatch.setattr(inbox, "_wake", revoke_after_commit)
    with no_policy_effects(monkeypatch) as effects:
        response = await client.post(
            f"/families/{ctx.unit_id}/inbox/{item.id}/accept", headers=auth(ctx.token), json={}
        )
    assert response.status_code == 404, response.text
    effects.assert_zero()
