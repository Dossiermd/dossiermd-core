"""Data-safety regressions for review findings 1, 2, 3, 4 and 8."""

import datetime
import uuid

import pytest
from sqlalchemy import delete, select

from app import cli, db
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.erasure import ErasureRequest, ErasureSideEffect
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.family_key import FamilyKey
from app.models.user import User
from tests.erasure_helpers import _add_co_member, _auth, _ctx
from tests.quota_cases import legacy_create_unit

PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "erasure_ledger_dir", str(tmp_path / "ledger"))
    monkeypatch.setattr(get_settings(), "blob_backend", "db")


async def _shared(client, *, mail):
    owner, fid = await _ctx(client, "safety-owner@example.com")
    other = await _add_co_member(client, owner, fid, "safety-other@example.com", mail=mail)
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    other_id = uuid.UUID((await client.get("/me", headers=_auth(other))).json()["id"])
    return owner, other, uuid.UUID(fid), owner_id, other_id


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["self", "operator", "cli", "legacy"])
async def test_closure_preserves_family_with_suspended_co_member(
    client, monkeypatch, path, *, mail
):
    from app.audit.log import record_audit
    from tests.operator_cases import with_step_up
    from tests.test_erasure_admin import _operator

    owner, _other, fid, uid, other_id = await _shared(client, mail=mail)
    async with db.SessionLocal() as session:
        (await session.get(User, other_id)).is_active = False
        if path == "legacy":
            (await session.get(User, uid)).is_active = False
            await record_audit(
                session,
                actor_type=ActorType.user,
                actor_id=str(uid),
                action=AuditAction.account_close,
            )
        await session.commit()
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    if path == "self":
        response = await client.post(
            "/auth/close-account",
            headers=_auth(owner),
            json={
                "confirm": True,
                "password": "correct horse battery staple",
                "shared_families": [
                    {"family_id": str(fid), "stays": "everything", "accept_no_owner": True}
                ],
            },
        )
        assert response.status_code == 202, response.text
        assert response.json()["families_erased"] == 0
    elif path == "operator":
        _, headers = await _operator(client)
        response = await client.post(
            f"/admin/users/{uid}/erase",
            headers=await with_step_up(client, headers, "patient_erase", uid),
            json={"reason": "case-1"},
        )
        assert response.status_code == 202, response.text
    elif path == "cli":
        await cli._erase(
            cli.build_parser().parse_args(
                [
                    "erase",
                    "--scope",
                    "login",
                    "--email",
                    "safety-owner@example.com",
                    "--reason",
                    "case-1",
                ]
            )
        )
    else:
        await cli._erase_closed_accounts(cli.build_parser().parse_args(["erase-closed-accounts"]))
    async with db.SessionLocal() as session:
        family = await session.get(Family, fid)
        assert family is not None and family.erasure_requested_at is None
        assert await session.scalar(select(FamilyKey.id).where(FamilyKey.family_id == fid))
        survivor = await session.scalar(
            select(Membership).where(Membership.family_id == fid, Membership.user_id == other_id)
        )
        assert survivor is not None and survivor.role == Role.owner
        assert not await session.scalar(
            select(ErasureRequest.id).where(
                ErasureRequest.scope == "family", ErasureRequest.target_family_id == fid
            )
        )


@pytest.mark.asyncio
async def test_close_preview_counts_suspended_co_member_but_offers_no_inactive_successor(
    client, *, mail
):
    owner, _other, fid, _uid, other_id = await _shared(client, mail=mail)
    async with db.SessionLocal() as session:
        (await session.get(User, other_id)).is_active = False
        await session.commit()
    response = await client.get("/auth/close-account/preview", headers=_auth(owner))
    assert response.status_code == 200, response.text
    assert response.json()["erase"] == []
    assert response.json()["shared"] == [
        {
            "family_id": str(fid),
            "name": "safety-owner's unit",
            "is_last_owner": False,
            "left_without_owner": True,
            "candidates": [],
        }
    ]


@pytest.mark.asyncio
async def test_leave_counts_suspended_owner_as_another_login(client, *, mail):
    _owner, other, fid, uid, _other_id = await _shared(client, mail=mail)
    async with db.SessionLocal() as session:
        (await session.get(User, uid)).is_active = False
        await session.commit()
    response = await client.post(
        f"/families/{fid}/leave",
        headers=_auth(other),
        json={"stays": "everything", "password": PASSWORD},
    )
    assert response.status_code == 202, response.text


@pytest.mark.asyncio
async def test_pending_login_is_excluded_from_sole_family_classification_even_if_active(
    client, *, mail
):
    from app.services.family_erase import sole_owner_family_ids

    _owner, _other, fid, uid, other_id = await _shared(client, mail=mail)
    async with db.SessionLocal() as session:
        session.add(
            ErasureRequest(
                scope="login",
                target_user_id=other_id,
                requested_via="self",
                status="stuck",
                accepted_at=datetime.datetime.now(datetime.UTC),
                next_attempt_at=datetime.datetime.now(datetime.UTC),
            )
        )
        await session.commit()
        assert await sole_owner_family_ids(session, uid) == [fid]


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["inactive", "pending"])
async def test_cli_person_rejects_successor_unavailable_for_ownership(
    client, monkeypatch, state, *, mail
):
    owner, _other, fid, uid, other_id = await _shared(client, mail=mail)
    await _add_co_member(client, owner, str(fid), "safety-active@example.com", mail=mail)
    async with db.SessionLocal() as session:
        if state == "inactive":
            (await session.get(User, other_id)).is_active = False
        else:
            session.add(
                ErasureRequest(
                    scope="login",
                    target_user_id=other_id,
                    requested_via="self",
                    status="stuck",
                    accepted_at=datetime.datetime.now(datetime.UTC),
                    next_attempt_at=datetime.datetime.now(datetime.UTC),
                )
            )
        mid = await session.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == fid, FamilyMember.user_id == uid
            )
        )
        await session.commit()
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    with pytest.raises(SystemExit) as error:
        await cli._erase(
            cli.build_parser().parse_args(
                [
                    "erase",
                    "--scope",
                    "person",
                    "--member",
                    str(mid),
                    "--new-owner",
                    str(other_id),
                    "--reason",
                    "case-1",
                ]
            )
        )
    assert error.value.code == 2
    async with db.SessionLocal() as session:
        assert (await session.get(FamilyMember, mid)).user_id == uid
        assert not await session.scalar(
            select(ErasureRequest.id).where(ErasureRequest.scope == "person")
        )


@pytest.mark.asyncio
async def test_cli_person_counts_pending_co_member_as_absent(client, monkeypatch, capsys, *, mail):
    _owner, _other, fid, uid, other_id = await _shared(client, mail=mail)
    async with db.SessionLocal() as session:
        session.add(
            ErasureRequest(
                scope="login",
                target_user_id=other_id,
                requested_via="self",
                status="stuck",
                accepted_at=datetime.datetime.now(datetime.UTC),
                next_attempt_at=datetime.datetime.now(datetime.UTC),
            )
        )
        mid = await session.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == fid, FamilyMember.user_id == uid
            )
        )
        await session.commit()
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    with pytest.raises(SystemExit) as error:
        await cli._erase(
            cli.build_parser().parse_args(
                [
                    "erase",
                    "--scope",
                    "person",
                    "--member",
                    str(mid),
                    "--new-owner",
                    str(other_id),
                    "--reason",
                    "case-1",
                ]
            )
        )
    assert error.value.code == 2
    assert "sole login: use --scope family" in capsys.readouterr().err


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope,stays",
    [
        ("person", "placeholder"),
        ("person", "placeholder_hereditary"),
        ("person", "nothing"),
        ("family", None),
    ],
)
async def test_erasure_preserves_readable_measurement_mirrors_in_other_families(
    client, scope, stays
):
    from app.models.measurement import Measurement
    from app.services.erasure.sweep import sweep_family, sweep_person

    token, original = await _ctx(client, "mirror-safety@example.com")
    fid = uuid.UUID(original)
    second = await legacy_create_unit(
        client,
        "/units",
        headers=_auth(token),
        json={"name": "Other unit", "password": "correct horse battery staple"},
    )
    assert second.status_code == 201, second.text
    second_id = uuid.UUID(second.json()["id"])
    async with db.SessionLocal() as session:
        mid = await session.scalar(select(FamilyMember.id).where(FamilyMember.family_id == fid))
    reading = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(token),
        json={
            "member_id": str(mid),
            "metric_type": "weight",
            "value": 72.5,
            "unit": "kg",
            "measured_at": "2026-10-01T12:00:00Z",
        },
    )
    assert reading.status_code == 201, reading.text
    primary_id = uuid.UUID(reading.json()["id"])
    async with db.SessionLocal() as session:
        mirror_id = await session.scalar(
            select(Measurement.id).where(
                Measurement.family_id == second_id, Measurement.origin_id == primary_id
            )
        )
        assert mirror_id is not None
        if scope == "person":
            await sweep_person(session, fid, mid, stays=stays)
        else:
            await sweep_family(session, fid)
        await session.commit()
    async with db.SessionLocal() as session:
        assert await session.get(Measurement, primary_id) is None
        mirror = await session.get(Measurement, mirror_id)
        assert mirror is not None and mirror.origin_id is None
    # An explicit start: the list defaults to the last 90 days, which the fixed
    # `measured_at` above falls out of as the calendar moves on.
    response = await client.get(
        f"/families/{second_id}/measurements",
        params={"start": "1900-01-01T00:00:00Z"},
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    assert [(r["id"], r["value"], r["unit"]) for r in response.json()] == [
        (str(mirror_id), 72.5, "kg")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["leave", "self_move_out"])
async def test_copy_departure_records_original_login_and_replay_detaches_restored_membership(
    client, path, *, mail
):
    from app.services.erasure.ledger import read_mirror, reapply_erasures
    from tests.test_scaling_moveout import _claim_teen

    owner, original = await _ctx(client, "copy-ledger@example.com")
    subject, member_id, user_id = await _claim_teen(client, owner, original, mail=mail)
    fid, mid, uid = uuid.UUID(original), uuid.UUID(member_id), uuid.UUID(user_id)
    if path == "leave":
        response = await client.post(
            f"/families/{fid}/leave",
            headers=_auth(subject),
            json={"stays": "placeholder", "take_copy": True, "password": PASSWORD},
        )
        assert response.status_code == 202, response.text
        assert response.json()["copy_family_id"] and response.json()["recovery_code"]
    else:
        response = await client.post(
            f"/families/{fid}/members/{mid}/move-out",
            headers=_auth(subject),
            json={
                "retention": "placeholder",
                "create_connection": False,
                "password": "correct horse battery staple",
            },
        )
        assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        req = await session.scalar(
            select(ErasureRequest).where(
                ErasureRequest.scope == "person", ErasureRequest.target_member_id == mid
            )
        )
        assert req.target_user_id == uid
        request_id = req.id
        assert (await session.get(FamilyMember, mid)).user_id is None
    entry = next(e for e in await read_mirror() if e["request_id"] == str(request_id))
    assert entry["target_user_id"] == str(uid)
    # Restore the pre-departure access while keeping the independent erasure ledger.
    async with db.SessionLocal() as session:
        (await session.get(FamilyMember, mid)).user_id = uid
        session.add(Membership(family_id=fid, user_id=uid, role=Role.member))
        await session.execute(
            delete(ErasureSideEffect).where(ErasureSideEffect.request_id == request_id)
        )
        await session.execute(delete(ErasureRequest).where(ErasureRequest.id == request_id))
        await session.commit()
    assert (await reapply_erasures()).ownerless_families == []
    async with db.SessionLocal() as session:
        assert (await session.get(FamilyMember, mid)).user_id is None
        assert not await session.scalar(
            select(Membership.id).where(Membership.family_id == fid, Membership.user_id == uid)
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("survivor_active", [True, False])
async def test_person_replay_promotes_owner_before_detaching_restored_last_owner(
    client, survivor_active, *, mail
):
    from app.services.erasure.ledger import reapply_erasures

    owner, _other, fid, uid, other_id = await _shared(client, mail=mail)
    async with db.SessionLocal() as session:
        mid = await session.scalar(
            select(FamilyMember.id).where(
                FamilyMember.family_id == fid, FamilyMember.user_id == uid
            )
        )
    response = await client.post(
        f"/families/{fid}/leave",
        headers=_auth(owner),
        json={
            "stays": "placeholder",
            "new_owner_user_id": str(other_id),
            "password": PASSWORD,
        },
    )
    assert response.status_code == 202, response.text
    # Restore the old owner and the successor's pre-leave role.
    async with db.SessionLocal() as session:
        (await session.get(FamilyMember, mid)).user_id = uid
        session.add(Membership(family_id=fid, user_id=uid, role=Role.owner))
        survivor = await session.scalar(
            select(Membership).where(Membership.family_id == fid, Membership.user_id == other_id)
        )
        survivor.role = Role.member
        (await session.get(User, other_id)).is_active = survivor_active
        await session.execute(
            delete(ErasureSideEffect).where(
                ErasureSideEffect.request_id == uuid.UUID(response.json()["request_id"])
            )
        )
        await session.execute(
            delete(ErasureRequest).where(
                ErasureRequest.id == uuid.UUID(response.json()["request_id"])
            )
        )
        await session.commit()
    assert (await reapply_erasures()).ownerless_families == []
    async with db.SessionLocal() as session:
        assert (await session.get(FamilyMember, mid)).user_id is None
        owners = list(
            await session.scalars(
                select(Membership.user_id).where(
                    Membership.family_id == fid, Membership.role == Role.owner
                )
            )
        )
        assert owners == [other_id]
        audit = await session.scalar(
            select(AuditLog).where(
                AuditLog.family_id == fid,
                AuditLog.action == AuditAction.membership_role_change,
                AuditLog.actor_id == "reapply",
            )
        )
        assert audit.resource == str(other_id)
        assert audit.reason == "auto-promoted on owner erasure replay"


@pytest.mark.asyncio
@pytest.mark.parametrize("successor", ["absent", "pending"])
async def test_person_replay_reports_ownerless_family_and_completes_recorded_erasure(
    client, caplog, capsys, successor, *, mail
):
    import json
    import logging

    from app.models.measurement import Measurement
    from app.services.erasure.ledger import reapply_erasures, startup_guard

    owner, _other, fid, uid, other_id = await _shared(client, mail=mail)
    async with db.SessionLocal() as session:
        member = await session.scalar(
            select(FamilyMember).where(FamilyMember.family_id == fid, FamilyMember.user_id == uid)
        )
        mid = member.id
        member.birth_date = datetime.date(1980, 1, 1)
        member.birth_year = 1980
        member.blood_type = "O+"
        await session.commit()
    reading = await client.post(
        f"/families/{fid}/measurements",
        headers=_auth(owner),
        json={
            "member_id": str(mid),
            "metric_type": "weight",
            "value": 72.5,
            "unit": "kg",
            "measured_at": "2026-10-01T12:00:00Z",
        },
    )
    assert reading.status_code == 201, reading.text
    reading_id = uuid.UUID(reading.json()["id"])
    async with db.SessionLocal() as session:
        measurement = await session.get(Measurement, reading_id)
        snapshot = {c.name: getattr(measurement, c.name) for c in Measurement.__table__.columns}
    response = await client.post(
        f"/families/{fid}/leave",
        headers=_auth(owner),
        json={
            "stays": "placeholder",
            "new_owner_user_id": str(other_id),
            "password": PASSWORD,
        },
    )
    assert response.status_code == 202, response.text
    request_id = uuid.UUID(response.json()["request_id"])
    # Restore U's data/access and an older membership view with no eligible successor.
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, mid)
        member.user_id = uid
        member.erasure_requested_at = None
        member.birth_date = datetime.date(1980, 1, 1)
        member.blood_type = "O+"
        session.add(Measurement(**snapshot))
        session.add(Membership(family_id=fid, user_id=uid, role=Role.owner))
        survivor = await session.scalar(
            select(Membership).where(Membership.family_id == fid, Membership.user_id == other_id)
        )
        assert survivor.role == Role.owner
        if successor == "absent":
            await session.delete(survivor)
        else:
            survivor.role = Role.member
            session.add(
                ErasureRequest(
                    scope="login",
                    target_user_id=other_id,
                    requested_via="self",
                    status="stuck",
                    accepted_at=datetime.datetime.now(datetime.UTC),
                    next_attempt_at=datetime.datetime.now(datetime.UTC)
                    + datetime.timedelta(hours=1),
                )
            )
        await session.execute(
            delete(ErasureSideEffect).where(ErasureSideEffect.request_id == request_id)
        )
        await session.execute(delete(ErasureRequest).where(ErasureRequest.id == request_id))
        await session.commit()
    with caplog.at_level(logging.WARNING, logger="dossiermd.erasure.ledger"):
        summary = await reapply_erasures()
    assert summary.ownerless_families == [fid]
    assert (summary.inserted, summary.persons) == (1, 1)
    warnings = [
        r
        for r in caplog.records
        if r.name == "dossiermd.erasure.ledger" and r.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert str(fid) in warnings[0].getMessage()
    assert "@" not in warnings[0].getMessage() and "72.5" not in warnings[0].getMessage()
    async with db.SessionLocal() as session:
        member = await session.get(FamilyMember, mid)
        assert member.user_id is None and member.birth_date is None and member.blood_type is None
        assert not await session.scalar(
            select(Membership.id).where(Membership.family_id == fid, Membership.user_id == uid)
        )
        assert member.birth_year == 1980
        assert await session.get(Measurement, reading_id) is None
        assert await session.get(Family, fid) is not None
        assert await session.scalar(select(FamilyKey.id).where(FamilyKey.family_id == fid))
        assert not await session.scalar(
            select(Membership.id).where(Membership.family_id == fid, Membership.role == Role.owner)
        )
        requests = list(
            await session.scalars(
                select(ErasureRequest).where(ErasureRequest.target_member_id == mid)
            )
        )
        assert len(requests) == 2
        assert all(
            req.status == "completed" and req.options == {"stays": "placeholder"}
            for req in requests
        )
    await startup_guard(production=True)
    # Reruns still report unresolved ownership, with UUIDs serialised for CLI consumers.
    capsys.readouterr()
    await cli._reapply_erasures(cli.build_parser().parse_args(["reapply-erasures"]))
    captured = capsys.readouterr()
    assert json.loads(captured.out)["ownerless_families"] == [str(fid)]
    assert str(fid) in captured.err
    assert (
        "python -m app.cli assign-owner --family" in captured.err
        and "python -m app.cli archive --family" in captured.err
        and "python -m app.cli erase --scope family" in captured.err
    )
    assert "re-invite" not in captured.err.lower()


async def _legacy_owner_person_cut(family_id, member_id, owner_id):
    """Accepted pre-upgrade owner requests must still complete through the shared engine."""
    from app.security.locks import acquire_family_crypto_lock
    from app.services.erasure.cut import cut_person

    async with db.SessionLocal() as session:
        await acquire_family_crypto_lock(session, family_id, blocking=True)
        request = await cut_person(
            session,
            family_id,
            member_id=member_id,
            stays="nothing",
            new_owner_user_id=None,
            via="owner",
            actor_id=str(owner_id),
            detach=False,
        )
        request_id = request.id
        await session.commit()
        return request_id


@pytest.mark.asyncio
async def test_subject_can_poll_reused_owner_erasure_before_and_after_completion(client, *, mail):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.deps import get_dispatcher
    from app.main import app
    from app.services.erasure.engine import run_due_erasures
    from app.tasks import ArqDispatcher
    from tests.test_scaling_moveout import _claim_teen

    owner, original = await _ctx(client, "status-owner@example.com")
    subject, member_id, user_id = await _claim_teen(client, owner, original, mail=mail)
    unrelated, _ = await _ctx(client, "status-unrelated@example.com")
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(
        SimpleNamespace(enqueue_job=AsyncMock())
    )
    legacy_id = await _legacy_owner_person_cut(uuid.UUID(original), uuid.UUID(member_id), owner_id)
    left = await client.post(
        f"/families/{original}/leave",
        headers=_auth(subject),
        json={"password": PASSWORD, "stays": "placeholder"},
    )
    assert left.status_code == 202, left.text
    assert left.json()["request_id"] == str(legacy_id)
    request_id = left.json()["request_id"]
    for expected_status in ("accepted", "completed"):
        for token in (owner, subject):
            polled = await client.get(f"/erasure-requests/{request_id}", headers=_auth(token))
            assert polled.status_code == 200, polled.text
            assert polled.json()["status"] == expected_status
        hidden = await client.get(f"/erasure-requests/{request_id}", headers=_auth(unrelated))
        assert hidden.status_code == 404 and hidden.json() == {
            "detail": "erasure request not found"
        }
        async with db.SessionLocal() as session:
            req = await session.get(ErasureRequest, uuid.UUID(request_id))
            assert req.requested_by == owner_id and req.target_user_id == uuid.UUID(user_id)
            assert req.requested_via == "owner" and req.options == {"stays": "nothing"}
        if expected_status == "accepted":
            await run_due_erasures()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,stays,take_copy",
    [
        ("close", "placeholder", False),
        ("leave", "placeholder", False),
        ("leave", "placeholder", True),
        ("leave", "everything", False),
        ("leave", "everything", True),
    ],
)
@pytest.mark.parametrize("request_status", ["accepted", "retrying", "stuck"])
async def test_pending_person_erasure_does_not_block_login_departure(
    client, path, stays, take_copy, request_status, *, mail
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.deps import get_dispatcher
    from app.main import app
    from app.services.erasure.login import execute_login
    from app.tasks import ArqDispatcher
    from tests.test_scaling_moveout import _claim_teen

    owner, original = await _ctx(client, "pending-departure@example.com")
    subject, member_id, user_id = await _claim_teen(client, owner, original, mail=mail)
    fid, mid, uid = uuid.UUID(original), uuid.UUID(member_id), uuid.UUID(user_id)
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(
        SimpleNamespace(enqueue_job=AsyncMock())
    )
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    existing_id = await _legacy_owner_person_cut(fid, mid, owner_id)
    async with db.SessionLocal() as session:
        existing = await session.get(ErasureRequest, existing_id)
        existing.status = request_status
        existing.next_attempt_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
        assert (await session.get(FamilyMember, mid)).user_id == uid
        await session.commit()
    if path == "close":
        response = await client.post(
            "/auth/close-account",
            headers=_auth(subject),
            json={
                "confirm": True,
                "password": PASSWORD,
                "shared_families": [{"family_id": str(fid), "stays": "placeholder"}],
            },
        )
    else:
        response = await client.post(
            f"/families/{fid}/leave",
            headers=_auth(subject),
            json={
                "password": PASSWORD,
                "stays": stays,
                "take_copy": take_copy,
            },
        )
    assert response.status_code == 202, response.text
    async with db.SessionLocal() as session:
        assert not await session.scalar(
            select(Membership.id).where(Membership.family_id == fid, Membership.user_id == uid)
        )
        assert (await session.get(FamilyMember, mid)).user_id is None
        persons = list(
            await session.scalars(
                select(ErasureRequest).where(
                    ErasureRequest.scope == "person", ErasureRequest.target_member_id == mid
                )
            )
        )
        assert [req.id for req in persons] == [existing_id]
        assert persons[0].options == {"stays": "nothing"}
        assert persons[0].status == request_status
        if path == "leave":
            assert response.json()["request_id"] == str(existing_id)
            if take_copy:
                assert response.json()["copy_family_id"] and response.json()["recovery_code"]
            assert (await session.get(User, uid)).is_active
            assert await session.scalar(
                select(Membership.id).where(
                    Membership.user_id == uid, Membership.role == Role.owner
                )
            )
        else:
            parent = await session.get(ErasureRequest, uuid.UUID(response.json()["request_id"]))
            assert persons[0].parent_id == parent.id
            assert not await execute_login(session, parent)
            assert not (await session.get(User, uid)).is_active


@pytest.mark.asyncio
async def test_transport_copy_refuses_a_pending_person_unless_the_leave_allows_it(client, *, mail):
    """The move-out transport still refuses a person whose erasure is pending; only a login's
    own leave (`allow_pending_person`) may copy them, and never out of a
    family that is itself being erased."""
    from app.services.feature_flags import (
        PolicyAction,
        PolicyActor,
        evaluate_target_policy,
    )
    from tests.test_scaling_moveout import _claim_teen

    owner, original = await _ctx(client, "transport-pending@example.com")
    _subject, member_id, _user = await _claim_teen(client, owner, original, mail=mail)
    fid, mid = uuid.UUID(original), uuid.UUID(member_id)
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    action = PolicyAction("export", "archive")

    def actor(*, allow):
        return PolicyActor(
            None,
            export_mode="transport",
            member_ids=frozenset({mid}),
            allow_pending_person=allow,
        )

    async def allowed(*, allow):
        async with db.SessionLocal() as session:
            return (
                await evaluate_target_policy(session, actor(allow=allow), fid, None, action)
            ).allowed

    assert await allowed(allow=False) and await allowed(allow=True)
    await _legacy_owner_person_cut(fid, mid, owner_id)
    assert not await allowed(allow=False)
    assert await allowed(allow=True)
    async with db.SessionLocal() as session:
        (await session.get(Family, fid)).erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    assert not await allowed(allow=True)
