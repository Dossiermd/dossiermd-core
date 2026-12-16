"""Photo availability is checked before decrypt and after each committed read audit."""

from dataclasses import dataclass

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.config import get_settings
from app.models.feature_flag import FeatureFlag
from app.services.instance_settings import set_setting
from tests.policy_assertions import (
    assert_no_new_key_unwrap,
    key_unwrap_rows,
    no_photo_policy_effects,
)
from tests.target_policy_helpers import make_policy_case
from tests.test_food_estimate import _upload_photo
from tests.test_measurements import _auth


@dataclass
class PhotoPolicyCase:
    client: object
    identity: object
    photo_id: str
    baseline: set

    async def set_photo_flag(self, enabled):
        async with db.SessionLocal() as session:
            row = await session.scalar(
                select(FeatureFlag).where(FeatureFlag.key == "food_estimate_photo")
            )
            if row is None:
                row = FeatureFlag(key="food_estimate_photo", default_enabled=True)
                session.add(row)
            row.rules = (
                {} if enabled else {"deny": {"families": [str(self.identity.denied_family_id)]}}
            )
            await session.commit()

    async def post_estimate(self):
        return await self.client.post(
            f"/families/{self.identity.denied_family_id}/food-estimate",
            headers=_auth(self.identity.token),
            json={
                "member_id": str(self.identity.denied_member_id),
                "meal_photo_id": self.photo_id,
            },
        )

    async def unwrap_rows(self):
        async with db.SessionLocal() as session:
            return await key_unwrap_rows(
                session, family_id=self.identity.denied_family_id, actor_id=self.identity.user_id
            )

    async def assert_no_new_unwrap(self):
        async with db.SessionLocal() as session:
            await assert_no_new_key_unwrap(
                session,
                family_id=self.identity.denied_family_id,
                actor_id=self.identity.user_id,
                baseline_rows=self.baseline,
            )


async def prepare_photo_policy_case(client, *, external=False):
    case = await make_policy_case(client)
    settings = get_settings()
    settings.ai_service_url = "http://127.0.0.1:8001"
    settings.ai_external_enabled = external
    async with db.SessionLocal() as session:
        await set_setting(
            session,
            "ai_chat",
            {"base_url": "https://8.8.8.8/v1" if external else "http://127.0.0.1/v1"},
        )
        await session.commit()
    photo = await _upload_photo(
        client, case.token, str(case.denied_family_id), str(case.denied_member_id)
    )
    assert photo.status_code == 201, photo.text
    consent = await client.post(
        f"/families/{case.denied_family_id}/food-estimate/consent", headers=_auth(case.token)
    )
    assert consent.status_code == 200, consent.text
    result = PhotoPolicyCase(client, case, photo.json()["id"], set())
    result.baseline = await result.unwrap_rows()
    return result


@pytest.fixture(autouse=True)
def synthetic_model_transport(monkeypatch):
    from app.api import nutrition_estimate

    nutrition_estimate._VISION_CACHE.clear()

    async def send(self, request):
        payload = (
            {"vision": True, "chat_provider": "local"}
            if request.url.path.endswith("health")
            else {"items": [{"name": "Egg", "quantity": 1}]}
        )
        return httpx.Response(200, json=payload, request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("external", [False, True])
async def test_photo_flag_off_prevents_read_audit_and_model(client, monkeypatch, external):
    case = await prepare_photo_policy_case(client, external=external)
    await case.set_photo_flag(False)
    with no_photo_policy_effects(monkeypatch) as effects:
        response = await case.post_estimate()
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "feature not available"
    effects.assert_zero()
    await case.assert_no_new_unwrap()
    with no_photo_policy_effects(monkeypatch) as status_effects:
        status = await client.get(
            f"/families/{case.identity.denied_family_id}/food-estimate/status",
            headers=_auth(case.identity.token),
        )
    assert status.json()["photo"] is False
    status_effects.assert_zero()
    text = await client.post(
        f"/families/{case.identity.denied_family_id}/food-estimate",
        headers=_auth(case.identity.token),
        json={"member_id": str(case.identity.denied_member_id), "description": "2 eggs"},
    )
    assert text.status_code == 200, text.text
    cleanup = await client.delete(
        f"/families/{case.identity.denied_family_id}/meal-photos/{case.photo_id}",
        headers=_auth(case.identity.token),
    )
    assert cleanup.status_code == 204, cleanup.text


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("external", [False, True])
async def test_allowed_photo_observes_real_read_unwrap_and_vision(client, monkeypatch, external):
    from app.api import nutrition_estimate

    case = await prepare_photo_policy_case(client, external=external)
    original_policy = nutrition_estimate._require_photo_policy
    request_session = None
    model_transactions = []

    async def observed_policy(session, *args):
        nonlocal request_session
        request_session = session
        return await original_policy(session, *args)

    original_transport = httpx.AsyncHTTPTransport.handle_async_request

    async def observed_transport(transport, request):
        if request.url.path.endswith("food-estimate"):
            model_transactions.append(request_session.in_transaction())
        return await original_transport(transport, request)

    monkeypatch.setattr(nutrition_estimate, "_require_photo_policy", observed_policy)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", observed_transport)
    with no_photo_policy_effects(monkeypatch) as effects:
        response = await case.post_estimate()
    assert response.status_code == 200, response.text
    assert effects.photo_reads == effects.vision_calls == 1
    assert effects.effects.boundary_opens == effects.effects.kms_unwraps == 1
    assert effects.effects.vendor_calls == 1
    assert len(await case.unwrap_rows() - case.baseline) == 1
    assert model_transactions == [False]


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "external,boundary",
    [(False, "decrypt_commit"), (True, "decrypt_commit"), (True, "audit_commit")],
)
async def test_photo_flag_flip_stops_before_model(client, monkeypatch, external, boundary):
    case = await prepare_photo_policy_case(client, external=external)
    commit = AsyncSession.commit
    request_session = None
    commits = 0
    flipping = False
    before = None
    suffix_baseline = None
    with no_photo_policy_effects(monkeypatch) as effects:

        async def after_commit(session):
            nonlocal request_session, commits, flipping, before, suffix_baseline
            await commit(session)
            if flipping:
                return
            if request_session is None:
                request_session = session
            if session is not request_session:
                return
            commits += 1
            if commits == (1 if boundary == "decrypt_commit" else 2):
                flipping = True
                await case.set_photo_flag(False)
                suffix_baseline = await case.unwrap_rows()
                before = (effects.photo_reads, effects.effects.kms_unwraps)
                effects.photo_reads = effects.effects.boundary_opens = (
                    effects.effects.kms_unwraps
                ) = 0
                effects.effects.vendor_calls = effects.effects.email_sends = 0
                flipping = False

        monkeypatch.setattr(AsyncSession, "commit", after_commit)
        response = await case.post_estimate()
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "feature not available"
    assert before == (1, 1)
    effects.assert_zero()
    assert len(suffix_baseline - case.baseline) == 1
    assert await case.unwrap_rows() == suffix_baseline
