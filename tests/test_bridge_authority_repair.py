"""Legacy consent is evidence, not a populated actor column."""

from __future__ import annotations

import datetime
import json
import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy import delete, select

from app import db
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.instance_setting import InstanceSetting
from app.models.member_link import LinkStatus, MemberLink
from app.models.record import MedicalRecord
from app.models.report import ProfileShareLink
from app.models.share import SharedRecord, ShareStatus
from app.security.principal import Principal
from app.services.authority_repair import repair_authority, repair_authority_batch
from tests.test_links import _auth, _connect, _ctx

KEY = "authority_repair_bridges_v1"
PENDING = dict(state="pending", stage="connections", cursor=None, scanned=0, invalidated=0)


async def legacy_pair(client, kind, now):
    a, af, am = await _ctx(client, f"{kind}-a-{uuid.uuid4().hex}@example.com")
    b, bf, bm = await _ctx(client, f"{kind}-b-{uuid.uuid4().hex}@example.com")
    cid = await _connect(client, a, af, b, bf)
    proposed = await client.post(
        f"/connections/{cid}/links",
        headers=_auth(a),
        json={"member_id": am, "suggested_member_id": bm},
    )
    assert proposed.status_code == 201, proposed.text
    lid = proposed.json()["id"]
    confirmed = await client.post(f"/links/{lid}/confirm", headers=_auth(b), json={"member_id": bm})
    assert confirmed.status_code == 200, confirmed.text
    rec = await client.post(
        f"/families/{af}/records",
        headers=_auth(a),
        json={"member_id": am, "record_type": "condition", "title": "Synthetic condition"},
    )
    assert rec.status_code == 201, rec.text
    from app.services.sharing import share_record

    async with db.SessionLocal() as session:
        record = await session.get(MedicalRecord, uuid.UUID(rec.json()["id"]))
        shared = await share_record(
            session,
            record=record,
            recipient_family_id=uuid.UUID(bf),
            principal=Principal.worker("bridge-fixture"),
            shared_by_user_id=(
                await session.get(UnitConnection, uuid.UUID(cid))
            ).requested_by_user_id,
        )
        await session.flush()
        grant = BreakGlassGrant(
            family_id=uuid.UUID(af), member_id=uuid.UUID(am), connection_id=uuid.UUID(cid)
        )
        report = ProfileShareLink(
            family_id=uuid.UUID(af),
            member_id=uuid.UUID(am),
            token=uuid.uuid4().hex,
            expires_at=now + datetime.timedelta(days=7),
        )
        session.add_all([grant, report])
        await session.flush()
        pending = BreakGlassRequest(grant_id=grant.id, family_id=uuid.UUID(af), veto_deadline=now)
        released = BreakGlassRequest(
            grant_id=grant.id,
            family_id=uuid.UUID(af),
            veto_deadline=now,
            status="released",
            released_link_id=report.id,
        )
        session.add_all([pending, released])
        if kind != "independent":
            actions = (
                [AuditAction.link_confirm]
                if kind == "link-only"
                else [AuditAction.connection_respond, AuditAction.link_confirm]
            )
            await session.execute(
                delete(AuditLog).where(
                    AuditLog.resource.in_([cid, lid]), AuditLog.action.in_(actions)
                )
            )
        if kind == "fabricated":
            conn = await session.get(UnitConnection, uuid.UUID(cid))
            for action, resource, reason in [
                (AuditAction.connection_respond, cid, "move-out: accepted"),
                (AuditAction.link_confirm, lid, "move-out: linked identity"),
            ]:
                session.add(
                    AuditLog(
                        actor_type=ActorType.user,
                        actor_id=str(conn.requested_by_user_id),
                        family_id=uuid.UUID(bf),
                        action=action,
                        resource=resource,
                        reason=reason,
                    )
                )
        await session.commit()
        return SimpleNamespace(
            connection_id=uuid.UUID(cid),
            link_id=uuid.UUID(lid),
            share_id=shared.id,
            grant_id=grant.id,
            report_id=report.id,
            request_id=pending.id,
            a=a,
            b=b,
            af=uuid.UUID(af),
            bf=uuid.UUID(bf),
        )


async def seed_pending():
    async with db.SessionLocal() as session:
        marker = await session.get(InstanceSetting, KEY)
        if marker is None:
            session.add(InstanceSetting(key=KEY, value=dict(PENDING)))
        else:
            marker.value = dict(PENDING)
        await session.commit()


async def connection_status(cid):
    async with db.SessionLocal() as session:
        return (await session.get(UnitConnection, cid)).status


async def link_status(lid):
    async with db.SessionLocal() as session:
        return (await session.get(MemberLink, lid)).status


async def readable_recipient_wraps(cid):
    async with db.SessionLocal() as session:
        return len(
            list(
                await session.scalars(
                    select(SharedRecord.id)
                    .join(
                        UnitConnection,
                        sa.and_(
                            SharedRecord.owner_family_id == UnitConnection.requester_family_id,
                            SharedRecord.recipient_family_id == UnitConnection.addressee_family_id,
                        ),
                    )
                    .where(
                        UnitConnection.id == cid,
                        SharedRecord.status == ShareStatus.active,
                        SharedRecord.cek_wrapped_recipient.is_not(None),
                    )
                )
            )
        )


@pytest.mark.asyncio
async def test_only_independently_proved_legacy_bridges_survive(client, frozen_app_clock):
    pairs = [
        await legacy_pair(client, kind, frozen_app_clock)
        for kind in ("fabricated", "independent", "ambiguous")
    ]
    await seed_pending()
    first = await repair_authority(phase="bridges", batch_size=1)
    assert first["invalidated"] == 2
    for pair in (pairs[0], pairs[2]):
        assert await connection_status(pair.connection_id) == ConnectionStatus.revoked
        assert await link_status(pair.link_id) == LinkStatus.removed
        assert await readable_recipient_wraps(pair.connection_id) == 0
        async with db.SessionLocal() as session:
            assert (await session.get(SharedRecord, pair.share_id)).cek_wrapped_recipient is None
            assert (await session.get(BreakGlassGrant, pair.grant_id)).active is False
            assert (await session.get(ProfileShareLink, pair.report_id)).revoked_at is not None
            assert (await session.get(BreakGlassRequest, pair.request_id)).status == "cancelled"
    independent = pairs[1]
    assert await connection_status(independent.connection_id) == ConnectionStatus.accepted
    assert await link_status(independent.link_id) == LinkStatus.confirmed
    assert await readable_recipient_wraps(independent.connection_id) == 1
    async with db.SessionLocal() as session:
        audits = list(await session.scalars(select(AuditLog.id)))
    assert await repair_authority(phase="bridges", batch_size=1) == first
    assert first["state"] == "complete"
    async with db.SessionLocal() as session:
        assert list(await session.scalars(select(AuditLog.id))) == audits


@pytest.mark.asyncio
async def test_link_only_ambiguity_removes_dependent_authority(client, frozen_app_clock):
    pair = await legacy_pair(client, "link-only", frozen_app_clock)
    await seed_pending()
    result = await repair_authority(phase="bridges", batch_size=1)
    assert result["invalidated"] == 1
    assert await connection_status(pair.connection_id) == ConnectionStatus.accepted
    assert await link_status(pair.link_id) == LinkStatus.removed
    assert await readable_recipient_wraps(pair.connection_id) == 0
    async with db.SessionLocal() as session:
        assert not (await session.get(BreakGlassGrant, pair.grant_id)).active
        assert (await session.get(ProfileShareLink, pair.report_id)).revoked_at is not None


@pytest.mark.asyncio
async def test_bridge_batch_crash_rolls_back_effect_and_checkpoint(
    client, monkeypatch, frozen_app_clock
):
    pairs = [
        await legacy_pair(client, kind, frozen_app_clock) for kind in ("fabricated", "ambiguous")
    ]
    await seed_pending()
    first = await repair_authority_batch(phase="bridges", batch_size=1)
    assert first["invalidated"] == 1 and first["state"] == "pending"
    from app.services import connection_authority as authority

    original = authority.invalidate_connection

    async def crash(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError("repair crash probe")

    monkeypatch.setattr(authority, "invalidate_connection", crash)
    with pytest.raises(RuntimeError, match="repair crash probe"):
        await repair_authority_batch(phase="bridges", batch_size=1)
    async with db.SessionLocal() as session:
        assert (await session.get(InstanceSetting, KEY)).value == {
            k: v for k, v in first.items() if k != "busy"
        }
    statuses = [await connection_status(p.connection_id) for p in pairs]
    assert statuses.count(ConnectionStatus.revoked) == 1
    monkeypatch.setattr(authority, "invalidate_connection", original)
    assert (await repair_authority(phase="bridges", batch_size=1))["invalidated"] == 2


@pytest.mark.parametrize("state", ["missing", "pending"])
@pytest.mark.asyncio
async def test_bridge_marker_closes_api_and_ordinary_worker(client, monkeypatch, state):
    # Same real startup paths, with actor marker complete and bridge marker unavailable.
    async with db.SessionLocal() as session:
        marker = await session.get(InstanceSetting, KEY)
        if marker is not None:
            await session.delete(marker)
        if state == "pending":
            session.add(InstanceSetting(key=KEY, value=dict(PENDING)))
        await session.commit()
    from fastapi import FastAPI

    from app import main
    from app.worker import main as worker

    settings = main.get_settings().model_copy(update={"auto_create_schema": False})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    with pytest.raises(RuntimeError, match="Authority repair"):
        await worker.on_startup({})
    with pytest.raises(RuntimeError, match="Authority repair"):
        async with main.lifespan(FastAPI()):
            pytest.fail("served without bridge repair")
    await worker.on_authority_repair_startup({})


def test_bridge_cli_bounds():
    from app.cli import build_parser

    assert (
        build_parser()
        .parse_args(["repair-authority", "--phase", "bridges", "--batch-size", "1"])
        .phase
        == "bridges"
    )
    for size in ("0", "501"):
        with pytest.raises(SystemExit):
            build_parser().parse_args(
                ["repair-authority", "--phase", "bridges", "--batch-size", size]
            )


@pytest.mark.asyncio
async def test_same_admin_needs_two_real_endpoint_events(client, frozen_app_clock):
    from app.models.family import Membership, Role

    a, af, am = await _ctx(client, "same-admin-a@example.com")
    b, bf, bm = await _ctx(client, "same-admin-b@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(a))).json()["id"])
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=uid, family_id=uuid.UUID(bf), role=Role.owner))
        await session.commit()
    cid = await _connect(client, a, af, a, bf)
    proposal = await client.post(
        f"/connections/{cid}/links", headers=_auth(a), json={"member_id": am}
    )
    assert proposal.status_code == 201, proposal.text
    lid = proposal.json()["id"]
    result = await client.post(f"/links/{lid}/confirm", headers=_auth(a), json={"member_id": bm})
    assert result.status_code == 200, result.text
    await seed_pending()
    repaired = await repair_authority(phase="bridges", batch_size=1)
    assert repaired["invalidated"] == 0
    assert await connection_status(uuid.UUID(cid)) == ConnectionStatus.accepted
    assert await link_status(uuid.UUID(lid)) == LinkStatus.confirmed


@pytest.mark.parametrize(
    "fault",
    ["null-actor", "wrong-actor", "wrong-family", "worker", "predates", "fabricated-contradiction"],
)
@pytest.mark.asyncio
async def test_consent_evidence_must_match_the_actual_endpoint_action(
    client, frozen_app_clock, fault
):
    pair = await legacy_pair(client, "independent", frozen_app_clock)
    async with db.SessionLocal() as session:
        conn = await session.get(UnitConnection, pair.connection_id)
        evidence = await session.scalar(
            select(AuditLog).where(
                AuditLog.resource == str(conn.id), AuditLog.action == AuditAction.connection_respond
            )
        )
        if fault == "null-actor":
            conn.responded_by_user_id = None
        elif fault == "wrong-actor":
            evidence.actor_id = str(uuid.uuid4())
        elif fault == "wrong-family":
            evidence.family_id = pair.af
        elif fault == "worker":
            evidence.actor_type = ActorType.worker
        elif fault == "predates":
            evidence.created_at = conn.created_at - datetime.timedelta(seconds=1)
        else:
            session.add(
                AuditLog(
                    actor_type=ActorType.user,
                    actor_id=evidence.actor_id,
                    action=AuditAction.connection_respond,
                    family_id=pair.bf,
                    resource=str(conn.id),
                    reason="move-out: accepted",
                )
            )
        await session.commit()
    await seed_pending()
    assert (await repair_authority(phase="bridges", batch_size=1))["invalidated"] == 1
    assert await connection_status(pair.connection_id) == ConnectionStatus.revoked
    assert await readable_recipient_wraps(pair.connection_id) == 0


@pytest.mark.asyncio
async def test_bridge_final_scan_finds_an_earlier_uuid(client, frozen_app_clock):
    from app.models.family import Family

    for kind in ("fabricated", "ambiguous"):
        await legacy_pair(client, kind, frozen_app_clock)
    await seed_pending()
    first = await repair_authority_batch(phase="bridges", batch_size=1)
    assert first["invalidated"] == 1 and first["state"] == "pending"
    async with db.SessionLocal() as session:
        a, b = Family(name="Synthetic late A"), Family(name="Synthetic late B")
        session.add_all([a, b])
        await session.flush()
        session.add(
            UnitConnection(
                id=uuid.UUID(int=1),
                requester_family_id=a.id,
                addressee_family_id=b.id,
                status=ConnectionStatus.accepted,
            )
        )
        await session.commit()
    final = await repair_authority(phase="bridges", batch_size=1)
    assert final["state"] == "complete" and final["invalidated"] == 3
    assert await connection_status(uuid.UUID(int=1)) == ConnectionStatus.revoked


@pytest.mark.asyncio
async def test_bridge_cli_reports_only_counts_and_state(client, capsys, caplog, frozen_app_clock):
    from app.cli import _repair_authority

    pair = await legacy_pair(client, "fabricated", frozen_app_clock)
    await seed_pending()
    await _repair_authority(SimpleNamespace(phase="bridges", batch_size=1))
    output = capsys.readouterr().out
    assert json.loads(output) == dict(
        state="complete", stage="complete", scanned=1, invalidated=1, busy=False
    )
    assert str(pair.connection_id) not in output
    assert "@" not in output and "Synthetic condition" not in caplog.text


@pytest.mark.asyncio
async def test_rejecting_pending_bridge_removes_suggestions_and_notifications(client):
    from app.models.schedule import Notification
    from app.services.connection_authority import request_bridge

    a, af, am = await _ctx(client, "rejected-pending-a@example.com")
    b, bf, bm = await _ctx(client, "rejected-pending-b@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(a))).json()["id"])
    async with db.SessionLocal() as session:
        conn, link = await request_bridge(
            session,
            requester_family_id=uuid.UUID(af),
            addressee_family_id=uuid.UUID(bf),
            proposer_user_id=uid,
            proposer_member_id=uuid.UUID(am),
            suggested_member_id=uuid.UUID(bm),
        )
        await session.commit()
    rejected = await client.post(f"/connections/{conn.id}/reject", headers=_auth(b))
    assert rejected.status_code == 200, rejected.text
    assert await link_status(link.id) == LinkStatus.removed
    async with db.SessionLocal() as session:
        assert not list(
            await session.scalars(
                select(Notification.id).where(Notification.source_record_id == link.id)
            )
        )
    assert (
        await client.post(f"/links/{link.id}/confirm", headers=_auth(b), json={"member_id": bm})
    ).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["accept", "confirm"])
async def test_erasing_proposer_family_cannot_gain_bridge_authority(
    client, frozen_app_clock, action
):
    from app.models.family import Family

    pair = await legacy_pair(client, "independent", frozen_app_clock)
    async with db.SessionLocal() as session:
        conn = await session.get(UnitConnection, pair.connection_id)
        link = await session.get(MemberLink, pair.link_id)
        member = link.b_member_id
        if action == "accept":
            conn.status = ConnectionStatus.pending
        else:
            link.status = LinkStatus.pending
        (await session.get(Family, pair.af)).erasure_requested_at = frozen_app_clock
        await session.commit()
    if action == "accept":
        response = await client.post(
            f"/connections/{pair.connection_id}/accept", headers=_auth(pair.b)
        )
    else:
        response = await client.post(
            f"/links/{pair.link_id}/confirm", headers=_auth(pair.b), json={"member_id": str(member)}
        )
    assert response.status_code == 404, response.text
