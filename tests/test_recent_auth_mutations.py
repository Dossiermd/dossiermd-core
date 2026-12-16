# ruff: noqa: F811
"""Bulk-egress receipts cannot replace a mutation's local credential proof."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app import db
from app.models.claim_grant import ClaimGrant
from app.models.erasure import ErasureRequest
from app.models.user import User
from tests.recent_auth_cases import (  # noqa: F401
    clock,
    current_request,
    egress_actor,
    mint_receipt,
    receipt_store,
)


@pytest.mark.parametrize("mutation", ["closure", "claim-grant"])
async def test_bulk_receipt_does_not_authorize_mutation(
    client, egress_actor, receipt_store, mutation, monkeypatch
):
    headers = await mint_receipt(client, egress_actor)
    # The receipt is real, live, and valid for this session/family's downloads.
    from app.services.recent_auth import require_recent_auth

    async with db.SessionLocal() as session:
        current, request = await current_request(session, egress_actor)
        await require_recent_auth(
            receipt_store,
            current,
            request,
            UUID(egress_actor.family_id),
            token=headers["X-Step-Up-Token"],
        )
    if mutation == "closure":
        path, body = "/auth/close-account", {"confirm": True}
    else:
        path = f"/families/{egress_actor.family_id}/members/{egress_actor.self_id}/claim-grants"
        body = {"claimant_user_id": str(uuid4())}
    from app.services.cost_admission import _ANONYMOUS_ADMIT
    from tests.test_auth_step_up import MemoryRedis

    mutation_store = MemoryRedis()
    receipt_eval = receipt_store.eval

    async def evaluate(script, *args):
        if script == _ANONYMOUS_ADMIT:
            return await mutation_store.eval(script, *args)
        return await receipt_eval(script, *args)

    monkeypatch.setattr(receipt_store, "eval", evaluate)
    if mutation != "closure":
        # A claim grant is also a share: a download receipt is the wrong purpose for its sharing
        # proof, and with that proof satisfied the request's own password is still required.
        crossed = await client.post(path, headers=headers, json=body)
        assert crossed.status_code == 428, crossed.text
        assert crossed.json()["detail"]["purpose"] == "sharing"
        headers = egress_actor.headers
    response = await client.post(path, headers=headers, json=body)
    assert response.status_code == 400, response.text
    assert "password_required" in response.json()["detail"]
    async with db.SessionLocal() as session:
        assert (await session.get(User, egress_actor.user_id)).is_active
        assert list(await session.scalars(select(ClaimGrant.id))) == []
        assert list(await session.scalars(select(ErasureRequest.id))) == []
