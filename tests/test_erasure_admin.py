from __future__ import annotations

import datetime
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

import app.db as db
from app.models.admin_user import AdminRole
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.erasure import ErasureRequest, ErasureSideEffect
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.user import User
from app.services.erasure.engine import run_due_erasures
from tests.erasure_helpers import _add_co_member, _add_member, _auth, _ctx
from tests.operator_cases import with_step_up
from tests.quota_cases import legacy_create_unit
from tests.test_admin_realm import _admin_login, _seed_admin


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))


async def _patient(client):
    token, family_id = await _ctx(client, "erase-private@example.com")
    user_id = (await client.get("/me", headers=_auth(token))).json()["id"]
    return token, family_id, user_id


async def _operator(client, role=AdminRole.super_admin):
    admin_id = await _seed_admin(role=role)
    return admin_id, _auth(await _admin_login(client))


async def _stuck(*, side_effect=False):
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        req = ErasureRequest(
            scope="family",
            target_family_id=uuid.uuid4(),
            requested_via="operator",
            requested_by=None,
            status="completed" if side_effect else "stuck",
            attempts=12,
            accepted_at=now - datetime.timedelta(days=1),
            next_attempt_at=now + datetime.timedelta(hours=1),
            completed_at=now if side_effect else None,
            last_error="RuntimeError: erasure step failed",
        )
        session.add(req)
        await session.flush()
        effect = None
        if side_effect:
            effect = ErasureSideEffect(
                request_id=req.id,
                kind="blob_delete",
                payload={"backend": "fs", "ref": "private-storage-reference"},
                attempts=12,
                next_attempt_at=now + datetime.timedelta(hours=1),
                last_error="OSError: side effect failed",
            )
            session.add(effect)
            await session.flush()
        await session.commit()
        return req.id, effect.id if effect else None


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [AdminRole.support, AdminRole.admin])
async def test_only_super_admin_can_erase(client, role):
    _, _, user_id = await _patient(client)
    _, headers = await _operator(client, role)
    # The role check refuses first: no receipt (support cannot even mint one) helps.
    response = await client.post(
        f"/admin/users/{user_id}/erase", headers=headers, json={"reason": "request-24"}
    )
    assert response.status_code == 403
    async with db.SessionLocal() as session:
        assert (await session.get(User, uuid.UUID(user_id))).is_active
        assert not list((await session.execute(select(ErasureRequest))).scalars())


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"reason": ""}, {"reason": "   "}])
async def test_erase_requires_nonblank_reason(client, body):
    _, _, user_id = await _patient(client)
    _, headers = await _operator(client)
    response = await client.post(
        f"/admin/users/{user_id}/erase",
        headers=await with_step_up(client, headers, "patient_erase", user_id),
        json=body,
    )
    assert response.status_code == 422
    async with db.SessionLocal() as session:
        assert (await session.get(User, uuid.UUID(user_id))).is_active


@pytest.mark.asyncio
async def test_operator_erase_is_accepted_audited_and_swept(client):
    token, family_id, user_id = await _patient(client)
    admin_id, headers = await _operator(client)
    response = await client.post(
        f"/admin/users/{user_id}/erase",
        headers=await with_step_up(client, headers, "patient_erase", user_id),
        json={"reason": "request-24"},
    )
    assert response.status_code == 202, response.text
    request_id = uuid.UUID(response.json()["request_id"])
    assert "erase-private" not in response.text
    assert (await client.get("/me", headers=_auth(token))).status_code == 401
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, request_id)
        assert req.requested_via == "operator"
        assert req.requested_by is None
        assert "request-24" not in json.dumps(req.options)
        audit = (
            await session.execute(select(AuditLog).where(AuditLog.action == "admin_erasure"))
        ).scalar_one()
        assert audit.actor_type == ActorType.admin
        assert audit.actor_id == str(admin_id)
        assert audit.reason == "Action recorded."
        assert audit.retention_class == "security"
    await run_due_erasures(now=datetime.datetime.now(datetime.UTC) + datetime.timedelta(minutes=2))
    async with db.SessionLocal() as session:
        assert await session.get(User, uuid.UUID(user_id)) is None
        assert await session.get(Family, uuid.UUID(family_id)) is None
        assert (await session.get(ErasureRequest, request_id)).status == "completed"


@pytest.mark.asyncio
async def test_stuck_list_includes_requests_and_side_effects_without_payloads(client):
    request_id, _ = await _stuck()
    parent_id, effect_id = await _stuck(side_effect=True)
    _, headers = await _operator(client, AdminRole.admin)
    response = await client.get("/admin/erasure-requests?status=stuck", headers=headers)
    assert response.status_code == 200, response.text
    rows = {row["id"]: row for row in response.json()}
    assert set(rows) == {str(request_id), str(effect_id)}
    assert rows[str(request_id)]["status"] == "stuck"
    assert rows[str(request_id)]["scope"] == "family"
    assert rows[str(request_id)]["attempts"] == 12
    assert rows[str(effect_id)]["status"] == "stuck"
    assert rows[str(effect_id)]["request_id"] == str(parent_id)
    assert rows[str(effect_id)]["kind"] == "blob_delete"
    assert rows[str(effect_id)]["accepted_at"]
    assert "payload" not in response.text
    assert "private-storage-reference" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("side_effect", [False, True])
async def test_retry_resets_clock_attempts_and_writes_security_audit(client, side_effect):
    request_id, effect_id = await _stuck(side_effect=side_effect)
    target_id = effect_id or request_id
    admin_id, headers = await _operator(client, AdminRole.admin)
    before = datetime.datetime.now(datetime.UTC)
    response = await client.post(
        f"/admin/erasure-requests/{target_id}/retry",
        headers=await with_step_up(client, headers, "destructive", target_id),
    )
    after = datetime.datetime.now(datetime.UTC)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "retrying"
    async with db.SessionLocal() as session:
        row = await session.get(ErasureSideEffect if side_effect else ErasureRequest, target_id)
        assert row.attempts == 0
        assert before <= row.next_attempt_at.replace(tzinfo=datetime.UTC) <= after
        assert row.last_error is None
        assert row.completed_at is None
        if not side_effect:
            assert row.status == "retrying"
            assert row.heartbeat_at is None
        else:
            assert (await session.get(ErasureRequest, request_id)).status == "completed"
        audit = (
            await session.execute(select(AuditLog).where(AuditLog.action == "admin_erasure_retry"))
        ).scalar_one()
        assert audit.actor_type == ActorType.admin
        assert audit.actor_id == str(admin_id)
        assert audit.retention_class == "security"
    stuck = await client.get("/admin/erasure-requests?status=stuck", headers=headers)
    assert stuck.json() == []
    retrying = await client.get("/admin/erasure-requests?status=retrying", headers=headers)
    assert target_id.hex in retrying.text.replace("-", "")


@pytest.mark.asyncio
async def test_support_cannot_list_or_retry_erasure_work(client):
    request_id, _ = await _stuck()
    _, headers = await _operator(client, AdminRole.support)
    assert (
        await client.get("/admin/erasure-requests?status=stuck", headers=headers)
    ).status_code == 403
    response = await client.post(f"/admin/erasure-requests/{request_id}/retry", headers=headers)
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_patient_realm_cannot_use_admin_erasure(client):
    token, _, user_id = await _patient(client)
    response = await client.post(
        f"/admin/users/{user_id}/erase", headers=_auth(token), json={"reason": "request-24"}
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_missing_and_completed_work_cannot_be_retried(client):
    request_id, effect_id = await _stuck(side_effect=True)
    _, headers = await _operator(client)
    unknown = uuid.uuid4()
    missing = await client.post(
        f"/admin/erasure-requests/{unknown}/retry",
        headers=await with_step_up(client, headers, "destructive", unknown),
    )
    assert missing.status_code == 404
    completed = await client.post(
        f"/admin/erasure-requests/{request_id}/retry",
        headers=await with_step_up(client, headers, "destructive", request_id),
    )
    assert completed.status_code == 409
    async with db.SessionLocal() as session:
        effect = await session.get(ErasureSideEffect, effect_id)
        effect.completed_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    completed_effect = await client.post(
        f"/admin/erasure-requests/{effect_id}/retry",
        headers=await with_step_up(client, headers, "destructive", effect_id),
    )
    assert completed_effect.status_code == 409
    assert (await client.get("/admin/erasure-requests?status=stuck", headers=headers)).json() == []


@pytest.mark.asyncio
async def test_admin_erase_missing_user_returns_404(client):
    _, headers = await _operator(client)
    response = await client.post(
        f"/admin/users/{uuid.uuid4()}/erase", headers=headers, json={"reason": "request-24"}
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_operator_erase_preserves_shared_family_and_promotes_owner(client, *, mail):
    token, family_id, user_id = await _patient(client)
    co_token = await _add_co_member(client, token, family_id, mail=mail)
    co_user_id = uuid.UUID((await client.get("/me", headers=_auth(co_token))).json()["id"])
    from tests.claim_helpers import authorize_claim

    person = await _add_member(client, token, family_id, "Operator claimed subject")
    promoted = await client.patch(
        f"/families/{family_id}/memberships/{co_user_id}",
        headers=_auth(token),
        json={"role": "admin"},
    )
    assert promoted.status_code == 200, promoted.text
    grant = await authorize_claim(
        client, mail, token, family_id, person["id"], issuer=co_token, adult_year=1990
    )
    claimed = await client.post(
        f"/families/{family_id}/members/{person['id']}/claim-self",
        headers=_auth(token),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    _, headers = await _operator(client)
    response = await client.post(
        f"/admin/users/{user_id}/erase",
        headers=await with_step_up(client, headers, "patient_erase", user_id),
        json={"reason": "request-24"},
    )
    assert response.status_code == 202, response.text
    async with db.SessionLocal() as session:
        assert await session.get(User, uuid.UUID(user_id)) is None
        assert await session.get(Family, uuid.UUID(family_id)) is not None
        membership = (
            await session.execute(
                select(Membership).where(
                    Membership.family_id == uuid.UUID(family_id),
                    Membership.user_id == co_user_id,
                )
            )
        ).scalar_one()
        retained = await session.get(FamilyMember, uuid.UUID(person["id"]))
        assert retained.user_id is None
        assert membership.role == Role.owner
    assert (await client.get("/me", headers=_auth(co_token))).status_code == 200


@pytest.mark.asyncio
async def test_retried_side_effect_runs_after_parent_completed(client):
    from app.services.erasure.outbox import run_due_side_effects

    request_id, effect_id = await _stuck(side_effect=True)
    async with db.SessionLocal() as session:
        effect = await session.get(ErasureSideEffect, effect_id)
        effect.kind, effect.payload = "ledger_mirror", {}
        await session.commit()
    _, headers = await _operator(client, AdminRole.admin)
    response = await client.post(
        f"/admin/erasure-requests/{effect_id}/retry",
        headers=await with_step_up(client, headers, "destructive", effect_id),
    )
    assert response.status_code == 200
    assert await run_due_side_effects() == 1
    async with db.SessionLocal() as session:
        assert (await session.get(ErasureSideEffect, effect_id)).completed_at is not None
        assert (await session.get(ErasureRequest, request_id)).status == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["family", "person", "login"])
async def test_cli_erase_drains_real_engine_and_prints_only_ids_counts(
    client, monkeypatch, capsys, scope
):
    from app import cli

    token, family_id, user_id = await _patient(client)
    member = await _add_member(client, token, family_id, "Private Person")
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    argv = ["erase", "--scope", scope, "--reason", "request-24"]
    if scope == "family":
        argv += ["--family", family_id]
    elif scope == "person":
        argv += ["--member", member["id"]]
    else:
        argv += ["--email", "erase-private@example.com"]
    args = cli.build_parser().parse_args(argv)
    await cli._erase(args)
    output = capsys.readouterr()
    assert "erase-private" not in output.out + output.err
    assert "Private Person" not in output.out + output.err
    assert "request-24" not in output.out + output.err
    result = json.loads(output.out)
    assert result["pending_requests"] == 0
    assert result["pending_side_effects"] == 0
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, uuid.UUID(result["request_id"]))
        assert req.status == "completed" and req.requested_via == "operator"
        assert req.requested_by is None
        audit = await session.scalar(
            select(AuditLog).where(
                AuditLog.resource == str(req.id),
                AuditLog.action == AuditAction.admin_erasure,
            )
        )
        assert audit.actor_id == "cli" and audit.reason == "Action recorded."
        if scope == "family":
            assert await session.get(Family, uuid.UUID(family_id)) is None
        elif scope == "person":
            assert await session.get(FamilyMember, uuid.UUID(member["id"])) is None
        else:
            assert await session.get(User, uuid.UUID(user_id)) is None
            assert await session.get(Family, uuid.UUID(family_id)) is None


def test_cli_erase_requires_reason(capsys):
    from app.cli import build_parser

    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["erase", "--scope", "login", "--email", "private@example.com"])
    assert exc.value.code == 2
    assert "--reason" in capsys.readouterr().err


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "argv",
    [
        ["--scope", "family"],
        ["--scope", "person", "--family", "invalid"],
        ["--scope", "login", "--email", "private@example.com", "--family", "invalid"],
        ["--scope", "login", "--email", "private@example.com", "--reason", "   "],
    ],
)
async def test_cli_invalid_targets_fail_without_printing_personal_data(capsys, argv):
    from app import cli

    args = cli.build_parser().parse_args(["erase", "--reason", "request-24", *argv])
    with pytest.raises(SystemExit) as exc:
        await cli._erase(args)
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert "private@example.com" not in output.err
    assert output.out == ""


@pytest.mark.asyncio
async def test_cli_failed_sweep_reports_pending_count_without_error_details(
    client, monkeypatch, capsys, caplog
):
    from app import cli
    from app.services.erasure import sweep

    async def fail_sweep(*args, **kwargs):
        raise RuntimeError("private@example.com has Private Condition")

    _, family_id, _ = await _patient(client)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(sweep, "sweep_family", fail_sweep)
    args = cli.build_parser().parse_args(
        [
            "erase",
            "--scope",
            "family",
            "--family",
            family_id,
            "--reason",
            "request-24",
        ]
    )
    with pytest.raises(SystemExit) as exc:
        await cli._erase(args)
    assert exc.value.code == 1
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["pending_requests"] == 1
    assert "private@example.com" not in output.out + output.err + caplog.text
    assert "Private Condition" not in output.out + output.err + caplog.text
    async with db.SessionLocal() as session:
        req = await session.get(ErasureRequest, uuid.UUID(result["request_id"]))
        assert req.status == "retrying"
        assert req.last_error == "RuntimeError: erasure step failed"


@pytest.mark.asyncio
async def test_cli_drains_more_than_two_side_effect_batches(client, monkeypatch, capsys):
    from app import cli

    _, family_id, _ = await _patient(client)
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        earlier = ErasureRequest(
            scope="family",
            target_family_id=uuid.uuid4(),
            requested_via="operator",
            status="completed",
            accepted_at=now,
            next_attempt_at=now,
            completed_at=now,
        )
        session.add(earlier)
        await session.flush()
        session.add_all(
            [
                ErasureSideEffect(
                    request_id=earlier.id,
                    kind="ledger_mirror",
                    payload={},
                    next_attempt_at=now - datetime.timedelta(minutes=1),
                )
                for _ in range(250)
            ]
        )
        await session.commit()
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    args = cli.build_parser().parse_args(
        [
            "erase",
            "--scope",
            "family",
            "--family",
            family_id,
            "--reason",
            "case-24",
        ]
    )
    await cli._erase(args)
    assert json.loads(capsys.readouterr().out)["pending_side_effects"] == 0
    async with db.SessionLocal() as session:
        assert not list(
            (
                await session.execute(
                    select(ErasureSideEffect).where(ErasureSideEffect.completed_at.is_(None))
                )
            ).scalars()
        )


@pytest.mark.asyncio
async def test_cli_drains_past_failed_request_batch_without_retrying_failures(
    client, monkeypatch, capsys
):
    from app import cli
    from app.services.erasure import engine

    _, family_id, _ = await _patient(client)
    earlier = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)
    async with db.SessionLocal() as session:
        failures = [
            ErasureRequest(
                scope="family",
                target_family_id=uuid.uuid4(),
                requested_via="operator",
                accepted_at=earlier,
                next_attempt_at=earlier,
            )
            for _ in range(20)
        ]
        session.add_all(failures)
        await session.commit()
        failure_ids = {req.id for req in failures}
    execute = engine.execute_request

    async def fail_earlier(session, req):
        if req.id in failure_ids:
            raise RuntimeError("injected failure")
        return await execute(session, req)

    monkeypatch.setattr(engine, "execute_request", fail_earlier)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    args = cli.build_parser().parse_args(
        [
            "erase",
            "--scope",
            "family",
            "--family",
            family_id,
            "--reason",
            "case-24",
        ]
    )
    await cli._erase(args)
    assert json.loads(capsys.readouterr().out)["pending_requests"] == 0
    async with db.SessionLocal() as session:
        failures = list(
            (
                await session.execute(
                    select(ErasureRequest).where(ErasureRequest.id.in_(failure_ids))
                )
            ).scalars()
        )
        assert len(failures) == 20
        assert all(req.status == "retrying" and req.attempts == 1 for req in failures)
        assert all(
            req.next_attempt_at > datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
            for req in failures
        )
        assert await session.get(Family, uuid.UUID(family_id)) is None


@pytest.mark.asyncio
async def test_cli_drain_cap_reports_due_work(client, monkeypatch, capsys):
    from app import cli
    from app.services.erasure import engine, outbox

    _, family_id, _ = await _patient(client)
    run_requests, run_effects = AsyncMock(return_value=0), AsyncMock(return_value=0)
    monkeypatch.setattr(engine, "run_due_erasures", run_requests)
    monkeypatch.setattr(outbox, "run_due_side_effects", run_effects)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(cli, "ERASURE_DRAIN_MAX_ITERATIONS", 2, raising=False)
    args = cli.build_parser().parse_args(
        [
            "erase",
            "--scope",
            "family",
            "--family",
            family_id,
            "--reason",
            "case-24",
        ]
    )
    with pytest.raises(SystemExit) as exc:
        await cli._erase(args)
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert "iteration limit" in output.err and "due work remains" in output.err
    assert run_requests.await_count == run_effects.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["missing", "self", "outsider", "valid"])
async def test_cli_person_last_owner_requires_valid_successor(
    client, monkeypatch, capsys, choice, *, mail
):
    from app import cli

    token, family_id, user_id = await _patient(client)
    co_token = await _add_co_member(client, token, family_id, mail=mail)
    co_id = (await client.get("/me", headers=_auth(co_token))).json()["id"]
    people = (await client.get(f"/families/{family_id}/members", headers=_auth(token))).json()
    subject = next(p for p in people if p["user_id"] == user_id)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    capsys.readouterr()  # Discard the invitation email emitted during fixture setup.
    argv = ["erase", "--scope", "person", "--member", subject["id"], "--reason", "case-24"]
    if choice != "missing":
        argv += [
            "--new-owner",
            {"self": user_id, "outsider": str(uuid.uuid4()), "valid": co_id}[choice],
        ]
    args = cli.build_parser().parse_args(argv)
    if choice == "valid":
        await cli._erase(args)
        assert json.loads(capsys.readouterr().out)["pending_requests"] == 0
    else:
        with pytest.raises(SystemExit) as exc:
            await cli._erase(args)
        assert exc.value.code == 2
        error = capsys.readouterr().err
        assert "--new-owner" in error
    async with db.SessionLocal() as session:
        owners = list(
            (
                await session.execute(
                    select(Membership).where(
                        Membership.family_id == uuid.UUID(family_id),
                        Membership.role == Role.owner,
                    )
                )
            ).scalars()
        )
        assert [str(m.user_id) for m in owners] == [co_id if choice == "valid" else user_id]
        person = await session.get(FamilyMember, uuid.UUID(subject["id"]))
        if choice == "valid":
            assert person is None
        else:
            assert person.erasure_requested_at is None
            assert not list((await session.execute(select(ErasureRequest))).scalars())


@pytest.mark.asyncio
async def test_cli_person_sole_login_requires_family_scope(client, monkeypatch, capsys):
    from app import cli

    token, family_id, user_id = await _patient(client)
    people = (await client.get(f"/families/{family_id}/members", headers=_auth(token))).json()
    subject = next(p for p in people if p["user_id"] == user_id)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    args = cli.build_parser().parse_args(
        [
            "erase",
            "--scope",
            "person",
            "--member",
            subject["id"],
            "--reason",
            "case-24",
        ]
    )
    with pytest.raises(SystemExit) as exc:
        await cli._erase(args)
    assert exc.value.code == 2
    assert "--scope family" in capsys.readouterr().err
    async with db.SessionLocal() as session:
        assert (
            await session.get(FamilyMember, uuid.UUID(subject["id"]))
        ).erasure_requested_at is None
        assert not list((await session.execute(select(ErasureRequest))).scalars())


@pytest.mark.asyncio
async def test_cli_person_requires_successor_when_other_owner_is_suspended(
    client, monkeypatch, capsys, *, mail
):
    from app import cli

    token, family_id, user_id = await _patient(client)
    other = await _add_co_member(
        client, token, family_id, "suspended-cli-owner@example.com", mail=mail
    )
    heir = await _add_co_member(
        client, token, family_id, "active-cli-member@example.com", mail=mail
    )
    other_id = uuid.UUID((await client.get("/me", headers=_auth(other))).json()["id"])
    heir_id = uuid.UUID((await client.get("/me", headers=_auth(heir))).json()["id"])
    people = (await client.get(f"/families/{family_id}/members", headers=_auth(token))).json()
    subject = next(p for p in people if p["user_id"] == user_id)
    async with db.SessionLocal() as session:
        membership = await session.scalar(select(Membership).where(Membership.user_id == other_id))
        membership.role = Role.owner
        (await session.get(User, other_id)).is_active = False
        await session.commit()
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    capsys.readouterr()
    args = cli.build_parser().parse_args(
        ["erase", "--scope", "person", "--member", subject["id"], "--reason", "case-24"]
    )
    with pytest.raises(SystemExit) as exc:
        await cli._erase(args)
    assert exc.value.code == 2
    assert "--new-owner" in capsys.readouterr().err
    async with db.SessionLocal() as session:
        assert (
            await session.get(FamilyMember, uuid.UUID(subject["id"]))
        ).erasure_requested_at is None
        assert (
            await session.scalar(select(Membership.role).where(Membership.user_id == heir_id))
            == Role.member
        )
        assert (await session.get(User, uuid.UUID(user_id))).is_active
        assert not await session.scalar(select(ErasureRequest.id))


@pytest.mark.asyncio
@pytest.mark.parametrize("pending_status", ["accepted", "retrying", "stuck"])
async def test_pending_login_erase_cannot_reactivate_or_authenticate(client, pending_status):
    from app.deps import get_dispatcher
    from app.main import app

    token, _, user_id = await _patient(client)
    _, headers = await _operator(client)
    app.dependency_overrides[get_dispatcher] = lambda: SimpleNamespace(wake_erasure=AsyncMock())
    erased = await client.post(
        f"/admin/users/{user_id}/erase",
        headers=await with_step_up(client, headers, "patient_erase", user_id),
        json={"reason": "case-24"},
    )
    assert erased.status_code == 202, erased.text
    async with db.SessionLocal() as session:
        parent = await session.get(ErasureRequest, uuid.UUID(erased.json()["request_id"]))
        parent.status = pending_status
        await session.commit()
    reactivate = await client.patch(
        f"/admin/users/{user_id}",
        headers=await with_step_up(client, headers, "destructive", user_id),
        json={"is_active": True},
    )
    assert reactivate.status_code == 409, reactivate.text
    assert reactivate.json()["detail"] == "erasure_pending"
    directory = (await client.get("/admin/users", headers=headers)).json()
    patient = next(u for u in directory if u["id"] == user_id)
    assert patient["erasure_pending"] is True and patient["is_active"] is False
    login = await client.post(
        "/auth/login",
        json={
            "email": "erase-private@example.com",
            "password": "correct horse battery staple",
        },
    )
    assert login.status_code == 401, login.text
    assert (await client.get("/me", headers=_auth(token))).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("pending_status", ["accepted", "retrying", "stuck"])
async def test_login_cut_rejects_access_refresh_and_sse(client, pending_status):
    from app.api.events import _current_scope
    from app.deps import get_dispatcher
    from app.main import app
    from app.security.tokens import create_token
    from app.services.sessions import SessionAuthority
    from app.services.sse_tickets import StreamGrant

    token, _, user_id = await _patient(client)
    refresh = create_token(user_id, "refresh", token_version=0)
    # Prepare access mints no stream ticket; any query credential is refused.
    assert (await client.post("/events/ticket", headers=_auth(token))).status_code == 503
    ticket = create_token(user_id, "sse", token_version=0)
    _, headers = await _operator(client)
    app.dependency_overrides[get_dispatcher] = lambda: SimpleNamespace(wake_erasure=AsyncMock())
    response = await client.post(
        f"/admin/users/{user_id}/erase",
        headers=await with_step_up(client, headers, "patient_erase", user_id),
        json={"reason": "case-24"},
    )
    assert response.status_code == 202, response.text
    async with db.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(user_id))
        assert not user.is_active and user.token_version == 1
        parent = await session.get(ErasureRequest, uuid.UUID(response.json()["request_id"]))
        parent.status = pending_status
        await session.commit()
    assert (await client.get("/me", headers=_auth(token))).status_code == 401
    assert (await client.post("/auth/refresh", json={"refresh_token": refresh})).status_code == 401
    assert (await client.get("/events", params={"token": ticket})).status_code == 401
    authority = SessionAuthority(
        session_id=uuid.uuid4(),
        user_id=uuid.UUID(user_id),
        device_id=uuid.uuid4(),
        device_epoch=0,
        token_version=0,
        realm="user",
        region="eu",
        issuer="https://app.eu.example.org",
        audience="dossiermd:eu:user",
        deployment_epoch=uuid.uuid4(),
        browser_context_id=None,
        browser_epoch=None,
    )
    assert await _current_scope(StreamGrant(authority, frozenset())) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["operator", "self"])
async def test_cut_login_requester_on_parent_and_children_matches_initiator(client, via, *, mail):
    from app.services.erasure.cut import cut_login

    token, family_id, user_id = await _patient(client)
    co_token = await _add_co_member(client, token, family_id, mail=mail)
    co_id = uuid.UUID((await client.get("/me", headers=_auth(co_token))).json()["id"])
    unit = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Sole family", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert unit.status_code == 201, unit.text
    async with db.SessionLocal() as session:
        user = await session.get(User, uuid.UUID(user_id))
        parent, _, _ = await cut_login(
            session,
            user,
            shared={uuid.UUID(family_id): ("nothing", co_id)},
            sole_family_ids={uuid.UUID(unit.json()["id"])},
            via=via,
            actor_id="cli:case-24" if via == "operator" else user_id,
        )
        children = list(
            (
                await session.execute(
                    select(ErasureRequest).where(ErasureRequest.parent_id == parent.id)
                )
            ).scalars()
        )
        assert {child.scope for child in children} == {"family", "person"}
        requester = None if via == "operator" else uuid.UUID(user_id)
        assert all(
            req.requested_via == via and req.requested_by == requester
            for req in [parent, *children]
        )


def test_cli_connection_failure_never_prints_exception_personal_data(monkeypatch, capsys):
    from app import cli

    def connection_failure():
        raise RuntimeError("connection details for private@example.com")

    monkeypatch.setattr(cli, "SessionLocal", connection_failure)
    with pytest.raises(SystemExit) as exc:
        cli.main(
            ["erase", "--scope", "login", "--email", "private@example.com", "--reason", "case-24"]
        )
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert "private@example.com" not in output.out + output.err
    assert "RuntimeError: erasure failed" in output.err


@pytest.mark.parametrize("surface", ["api", "cli", "legacy-cli"])
async def test_login_erasure_reports_pending_invitee_ownerless_family(
    client, monkeypatch, capsys, surface, *, mail
):
    from app import cli
    from app.audit.log import record_audit
    from tests.test_privileged_joins import _pending

    owner, family_id, _, me = await _pending(client, "admin", mail=mail)
    owner_id = (await client.get("/me", headers=_auth(owner))).json()["id"]
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    if surface == "api":
        _, headers = await _operator(client)
        response = await client.post(
            f"/admin/users/{owner_id}/erase",
            headers=await with_step_up(client, headers, "patient_erase", owner_id),
            json={"reason": "case-24"},
        )
        assert response.status_code == 202, response.text
        result = response.json()
    elif surface == "cli":
        capsys.readouterr()
        await cli._erase(
            cli.build_parser().parse_args(
                [
                    "erase",
                    "--scope",
                    "login",
                    "--email",
                    "pending-owner@example.com",
                    "--reason",
                    "case-24",
                ]
            )
        )
        result = json.loads(capsys.readouterr().out)
    else:
        async with db.SessionLocal() as session:
            user = await session.get(User, uuid.UUID(owner_id))
            user.is_active = False
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=owner_id,
                action=AuditAction.account_close,
            )
            await session.commit()
        capsys.readouterr()
        await cli._erase_closed_accounts(cli.build_parser().parse_args(["erase-closed-accounts"]))
        result = json.loads(capsys.readouterr().out)
    assert result["ownerless_families"] == [family_id]
    async with db.SessionLocal() as session:
        member = await session.scalar(
            select(Membership).where(Membership.user_id == uuid.UUID(me["id"]))
        )
        assert member.role == Role.viewer and member.pending_role == Role.admin
        audit = await session.scalar(
            select(AuditLog).where(AuditLog.action == AuditAction.admin_erasure)
        )
        assert family_id in audit.evidence_ids
        assert audit.reason == "Action recorded."
        assert not list(
            await session.scalars(
                select(AuditLog).where(AuditLog.action == AuditAction.membership_role_change)
            )
        )


@pytest.mark.asyncio
async def test_cli_person_erase_with_only_unverified_pending_invitee_reports_ownerless(
    client, monkeypatch, capsys, *, mail
):
    from app import cli
    from app.config import get_settings
    from app.models.family import Role
    from app.services.email import drain_spawned_emails
    from tests.test_privileged_joins import _pending

    owner, fid, invitee, me = await _pending(client, "admin", mail=mail)
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    async with db.SessionLocal() as session:
        member = await session.scalar(select(FamilyMember).where(FamilyMember.user_id == owner_id))
        member_id = str(member.id)
    monkeypatch.setattr(get_settings(), "email_verification", True)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    args = cli.build_parser().parse_args(
        ["erase", "--scope", "person", "--member", member_id, "--reason", "test-person-erase"]
    )
    await drain_spawned_emails(timeout=5)
    capsys.readouterr()
    await cli._erase(args)
    output = json.loads(capsys.readouterr().out)
    assert output["ownerless_families"] == [fid]
    assert output["pending_requests"] == 0
    async with db.SessionLocal() as session:
        assert await session.get(FamilyMember, uuid.UUID(member_id)) is None
        survivor = await session.scalar(
            select(Membership).where(Membership.user_id == uuid.UUID(me["id"]))
        )
        assert survivor.role == Role.viewer and survivor.pending_role == Role.admin
        audit = await session.scalar(
            select(AuditLog).where(AuditLog.action == AuditAction.admin_erasure)
        )
        assert fid in audit.evidence_ids
        assert audit.reason == "Action recorded."
    assert (await client.get("/me", headers=_auth(invitee))).status_code == 200


@pytest.mark.asyncio
async def test_cli_person_erase_keeps_the_api_inactive_successor_fallback(
    client, monkeypatch, capsys, *, mail
):
    from app import cli
    from app.models.family import Role
    from app.services.email import drain_spawned_emails
    from tests.test_privileged_joins import _pending

    owner, fid, _, me = await _pending(client, "member", mail=mail)
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    async with db.SessionLocal() as session:
        member = await session.scalar(select(FamilyMember).where(FamilyMember.user_id == owner_id))
        member_id = str(member.id)
        (await session.get(User, uuid.UUID(me["id"]))).is_active = False
        await session.commit()
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    args = cli.build_parser().parse_args(
        ["erase", "--scope", "person", "--member", member_id, "--reason", "test-inactive-successor"]
    )
    await drain_spawned_emails(timeout=5)
    capsys.readouterr()
    await cli._erase(args)
    assert json.loads(capsys.readouterr().out)["ownerless_families"] == []
    async with db.SessionLocal() as session:
        survivor = await session.scalar(
            select(Membership).where(Membership.user_id == uuid.UUID(me["id"]))
        )
        assert survivor.role == Role.owner and survivor.pending_role is None
