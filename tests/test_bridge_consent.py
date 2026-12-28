"""A connection or link carries records only while the other family's own consent proves it."""

from __future__ import annotations

import datetime
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import db
from app.models.audit import ActorType, AuditAction, AuditLog
from app.models.connection import ConnectionStatus, UnitConnection
from app.models.family import Family, Membership, Role
from app.models.member_link import LinkStatus, MemberLink
from app.models.record import MedicalRecord
from app.models.schedule import Notification
from app.models.share import SharedRecord
from app.security.principal import Principal
from app.services.connection_authority import (
    request_bridge,
    unproved_connections,
    unproved_links,
)
from app.services.sharing import _recipient_refreshable, share_record
from tests.bridge_helpers import linked_pair
from tests.test_links import _auth, _connect, _ctx


async def unproved(connection_id, link_id):
    async with db.SessionLocal() as session:
        connections = await session.scalars(
            select(UnitConnection.id).where(
                UnitConnection.id == connection_id, unproved_connections()
            )
        )
        links = await session.scalars(
            select(MemberLink.id).where(MemberLink.id == link_id, unproved_links())
        )
        return bool(connections.all()), bool(links.all())


async def test_same_admin_needs_two_real_endpoint_events(client):
    a, af, am = await _ctx(client, "same-admin-a@example.com")
    _b, bf, bm = await _ctx(client, "same-admin-b@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(a))).json()["id"])
    async with db.SessionLocal() as session:
        session.add(Membership(user_id=uid, family_id=uuid.UUID(bf), role=Role.owner))
        await session.commit()
    cid = await _connect(client, a, af, a, bf)
    proposal = await client.post(
        f"/families/{af}/connections/{cid}/links", headers=_auth(a), json={"member_id": am}
    )
    assert proposal.status_code == 201, proposal.text
    lid = proposal.json()["id"]
    result = await client.post(
        f"/families/{bf}/links/{lid}/confirm", headers=_auth(a), json={"member_id": bm}
    )
    assert result.status_code == 200, result.text
    assert await unproved(uuid.UUID(cid), uuid.UUID(lid)) == (False, False)


@pytest.mark.parametrize(
    "fault",
    ["missing", "null-actor", "wrong-actor", "wrong-family", "worker", "predates", "contradiction"],
)
@pytest.mark.parametrize("kind", ["connection", "link"])
async def test_consent_evidence_must_match_the_actual_endpoint_action(client, kind, fault):
    pair = await linked_pair(client)
    assert await unproved(pair.connection_id, pair.link_id) == (False, False)
    model, target, action, actor = (
        (UnitConnection, pair.connection_id, AuditAction.connection_respond, "responded_by_user_id")
        if kind == "connection"
        else (MemberLink, pair.link_id, AuditAction.link_confirm, "confirmed_by_user_id")
    )
    async with db.SessionLocal() as session:
        row = await session.get(model, target)
        evidence = await session.scalar(
            select(AuditLog).where(AuditLog.resource == str(target), AuditLog.action == action)
        )
        if fault == "missing":
            await session.delete(evidence)
        elif fault == "null-actor":
            setattr(row, actor, None)
        elif fault == "wrong-actor":
            evidence.actor_id = str(uuid.uuid4())
        elif fault == "wrong-family":
            evidence.family_id = pair.af
        elif fault == "worker":
            evidence.actor_type = ActorType.worker
        elif fault == "predates":
            evidence.created_at = row.created_at - datetime.timedelta(seconds=1)
        else:
            session.add(
                AuditLog(
                    actor_type=ActorType.user,
                    actor_id=evidence.actor_id,
                    action=action,
                    family_id=pair.bf,
                    resource=str(target),
                    reason="move-out: accepted",
                )
            )
        await session.commit()
    assert await unproved(pair.connection_id, pair.link_id) == (
        kind == "connection",
        kind == "link",
    )
    if kind == "connection":
        # Both live readers of the rule refuse: no new share and no refresh of the old one.
        async with db.SessionLocal() as session:
            shared = await session.get(SharedRecord, pair.share_id)
            assert not await _recipient_refreshable(session, pair.connection_id, pair.bf)
            with pytest.raises(HTTPException) as refused:
                await share_record(
                    session,
                    record=await session.get(MedicalRecord, shared.source_record_id),
                    recipient_family_id=pair.bf,
                    principal=Principal.worker("bridge-fixture"),
                    shared_by_user_id=shared.shared_by_user_id,
                )
            assert refused.value.detail == "connection not available"


async def test_rejecting_pending_bridge_removes_suggestions_and_notifications(client):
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
            proposer_member_name="Ada",
        )
        await session.commit()
    rejected = await client.post(f"/connections/{conn.id}/reject", headers=_auth(b))
    assert rejected.status_code == 200, rejected.text
    async with db.SessionLocal() as session:
        assert (await session.get(MemberLink, link.id)).status == LinkStatus.removed
        assert not list(
            await session.scalars(
                select(Notification.id).where(Notification.source_record_id == link.id)
            )
        )
    assert (
        await client.post(
            f"/families/{bf}/links/{link.id}/confirm", headers=_auth(b), json={"member_id": bm}
        )
    ).status_code == 409


@pytest.mark.parametrize("action", ["accept", "confirm"])
async def test_erasing_proposer_family_cannot_gain_bridge_authority(
    client, frozen_app_clock, action
):
    pair = await linked_pair(client)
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
            f"/families/{pair.bf}/links/{pair.link_id}/confirm",
            headers=_auth(pair.b),
            json={"member_id": str(member)},
        )
    assert response.status_code == 404, response.text
