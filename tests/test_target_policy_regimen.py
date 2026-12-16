"""PAT regimen requests authorize the selected/stored kind before plaintext or writes."""

import datetime
import uuid

import pytest
from fastapi import HTTPException, Request
from sqlalchemy import func, select

from app import db
from app.models.api_key import PersonalAccessToken
from app.models.feature_flag import FeatureFlag
from app.models.supplement import SupplementIntake
from tests.policy_assertions import no_policy_effects
from tests.test_api_v1 import _auth, _ctx, _mint


async def regimen_case(client):
    token, family_id, member_id = await _ctx(client, "pat-regimen-policy@example.com")
    rows = {}
    for kind, private in (("supplement", False), ("medication", False), ("medication", True)):
        response = await client.post(
            f"/families/{family_id}/supplements",
            headers=_auth(token),
            json={
                "member_id": member_id,
                "kind": kind,
                "name": f"Synthetic {kind} {'private' if private else 'visible'}",
                "exclude_from_processing": private,
                "frequency": "daily",
            },
        )
        assert response.status_code == 201, response.text
        rows["private" if private else kind] = response.json()["id"]
    pat = await _mint(client, token, ["supplements:read", "supplements:write"])
    return token, pat, rows


async def disable_kind(kind):
    async with db.SessionLocal() as session:
        session.add(FeatureFlag(key=f"{kind}s", default_enabled=False))
        await session.commit()


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["supplement", "medication"])
@pytest.mark.parametrize("operation", ["selected", "all", "log"])
async def test_disabled_pat_regimen_kind_never_decrypts_or_logs(
    client, monkeypatch, kind, operation
):
    token, pat, rows = await regimen_case(client)
    await disable_kind(kind)
    with no_policy_effects(monkeypatch) as effects:
        if operation == "log":
            response = await client.post(
                f"/api/v1/supplements/{rows[kind]}/log",
                headers=_auth(pat),
                json={"dose": "Synthetic dose"},
            )
        else:
            response = await client.get(
                "/api/v1/supplements",
                headers=_auth(pat),
                params={"kind": kind} if operation == "selected" else {},
            )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["message"] == "feature not available"
    effects.assert_zero()
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(SupplementIntake)
                .where(
                    SupplementIntake.supplement_id.in_(
                        [uuid.UUID(value) for value in rows.values()]
                    )
                )
            )
            == 0
        )
    assert (await client.get("/me", headers=_auth(token))).status_code == 200


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["supplement", "medication"])
async def test_selected_pat_regimen_kind_works_when_other_kind_is_off(client, monkeypatch, kind):
    _, pat, rows = await regimen_case(client)
    await disable_kind("supplement" if kind == "medication" else "medication")
    with no_policy_effects(monkeypatch) as effects:
        response = await client.get(
            "/api/v1/supplements", headers=_auth(pat), params={"kind": kind}
        )
        logged = await client.post(
            f"/api/v1/supplements/{rows[kind]}/log",
            headers=_auth(pat),
            json={"dose": "Synthetic dose"},
        )
    assert response.status_code == 200, response.text
    assert {row["id"] for row in response.json()} == {rows[kind]}
    assert logged.status_code == 201, logged.text
    assert logged.json()["supplement_id"] == rows[kind]
    assert effects.boundary_opens > 0
    assert effects.kms_unwraps > 0


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["read", "log"])
async def test_regimen_adapter_rechecks_bearer_after_transaction(client, monkeypatch, operation):
    from app.api.v1.supplements import list_supplements_v1, log_supplement_v1
    from app.deps import resolve_api_caller
    from app.schemas import SupplementIntakeCreate

    _, pat, rows = await regimen_case(client)
    authorization = f"Bearer {pat}"
    request = Request(
        {
            "type": "http",
            "method": "GET" if operation == "read" else "POST",
            "path": "/api/v1/supplements",
            "headers": [(b"authorization", authorization.encode())],
        }
    )
    async with db.SessionLocal() as session:
        caller = await resolve_api_caller(request, authorization, session)
        await session.commit()
        async with db.SessionLocal() as changed:
            row = await changed.get(PersonalAccessToken, caller.token_id)
            row.revoked_at = datetime.datetime.now(datetime.UTC)
            await changed.commit()
        with no_policy_effects(monkeypatch) as effects, pytest.raises(HTTPException) as error:
            if operation == "read":
                await list_supplements_v1(
                    request,
                    member_id=None,
                    include_inactive=False,
                    kind="medication",
                    caller=caller,
                    session=session,
                )
            else:
                await log_supplement_v1(
                    request,
                    uuid.UUID(rows["medication"]),
                    SupplementIntakeCreate(),
                    caller=caller,
                    session=session,
                )
        assert error.value.status_code == 401
        effects.assert_zero()
