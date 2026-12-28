"""Generational move-out + per-member archive scope.

Covers the two deferred scaling pieces:
  (a) a per-member portable archive contains ONLY the requested person's slice —
      no other member's decrypted Tier-1 data leaks into the zip;
  (b) an adult/claimed member can move out into their own new family, taking their
      data (re-encrypted under the new key), leaving the old family with their
      person as a managed record and (optionally) an accepted connection + link;
  (c) the retention modes for what the OLD family keeps — full_copy (default),
      placeholder, placeholder_hereditary — including the mechanical purge sweep,
      its drift guard, and post-commit external-blob cleanup.

Real ASGI app over in-memory SQLite (conftest `client`), InlineDispatcher.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from tests.account_acceptance import valid_acceptance
from tests.invitation_helpers import complete_invite_signup
from tests.recent_auth_cases import proof_headers


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _ctx(client, email: str):
    token = (await _register(client, email))["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit_id


async def _add_member(client, token, unit_id, name, label="Relative") -> dict:
    return (
        await client.post(
            f"/families/{unit_id}/members",
            json={"display_name": name, "relationship_label": label},
            headers=_auth(token),
        )
    ).json()


async def _add_record(client, token, unit_id, member_id, title, rtype="condition") -> None:
    resp = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": member_id, "record_type": rtype, "title": title},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text


# ---------------------------------------------------------------------------
# (a) Per-member archive scope: only the requested person's data is exported.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_per_member_archive_excludes_other_members(client):
    owner_token, unit_id = await _ctx(client, "scope-owner@example.com")
    alice = await _add_member(client, owner_token, unit_id, "Alice")
    bob = await _add_member(client, owner_token, unit_id, "Bob")
    await _add_record(client, owner_token, unit_id, alice["id"], "Alice-Only-Condition")
    await _add_record(client, owner_token, unit_id, bob["id"], "Bob-Secret-Condition")

    resp = await client.get(
        f"/families/{unit_id}/archive",
        params={"member_id": [alice["id"]]},
        headers=await proof_headers(client, _auth(owner_token), unit_id),
    )
    assert resp.status_code == 200, resp.text
    z = zipfile.ZipFile(io.BytesIO(resp.content))

    members = json.loads(z.read("data/members.json"))
    member_ids = {m["id"] for m in members}
    assert alice["id"] in member_ids
    assert bob["id"] not in member_ids  # Bob (and his self/owner) are not in the slice

    records = json.loads(z.read("data/records.json"))
    titles = {r["title"] for r in records}
    assert "Alice-Only-Condition" in titles
    # Bob's Tier-1 record title must NOT appear anywhere in the archive.
    assert "Bob-Secret-Condition" not in titles
    assert b"Bob-Secret-Condition" not in resp.content

    # Sanity: a whole-family archive DOES contain both.
    full = await client.get(
        f"/families/{unit_id}/archive",
        headers=await proof_headers(client, _auth(owner_token), unit_id),
    )
    full_records = json.loads(zipfile.ZipFile(io.BytesIO(full.content)).read("data/records.json"))
    assert {"Alice-Only-Condition", "Bob-Secret-Condition"} <= {r["title"] for r in full_records}


# ---------------------------------------------------------------------------
# (b) Adult move-out: claimed teen leaves with their data into a new family.
# ---------------------------------------------------------------------------
async def _claim_teen(client, owner_token, unit_id, *, mail):
    """Add a managed teen, give them a login by claiming through an invite; return
    (teen_token, teen_member_id, teen_user_id)."""
    teen = await _add_member(client, owner_token, unit_id, "Teen", label="Son")
    invite = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "teen@example.com", "role": "member", "member_id": teen["id"]},
        headers=_auth(owner_token),
    )
    assert invite.status_code == 201, invite.text
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": "correct horse battery staple",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    teen_token = resp.json()["access_token"]
    me = (await client.get("/me", headers=_auth(teen_token))).json()
    return teen_token, teen["id"], me["id"]


@pytest.mark.asyncio
async def test_member_moves_out_with_their_data_and_a_connection(client, *, mail):
    owner_token, unit_id = await _ctx(client, "family-owner@example.com")
    teen_token, teen_member_id, teen_user_id = await _claim_teen(
        client, owner_token, unit_id, mail=mail
    )

    # Record + measurement for the teen while still in the parents' family.
    await _add_record(client, owner_token, unit_id, teen_member_id, "Asthma")
    m = await client.post(
        f"/families/{unit_id}/measurements",
        json={"member_id": teen_member_id, "metric_type": "weight", "unit": "kg", "value": 60},
        headers=_auth(owner_token),
    )
    assert m.status_code == 201, m.text

    # A synced workout the teen deleted: reconnecting in the new family must not bring it back.
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.integration import ConnectorDeletion

    async with db.SessionLocal() as session:
        session.add(
            ConnectorDeletion(
                family_id=uuid.UUID(unit_id),
                member_id=uuid.UUID(teen_member_id),
                provider="oura",
                item_key="oura:1",
            )
        )
        await session.commit()

    # The teen performs their own departure.
    resp = await client.post(
        f"/families/{unit_id}/members/{teen_member_id}/move-out",
        json={"create_connection": True, "password": "correct horse battery staple"},
        headers=_auth(teen_token),
    )
    assert resp.status_code == 200, resp.text
    out = resp.json()
    new_family_id = out["new_family_id"]
    assert out["recovery_phrase"]
    assert out["connection_id"] is not None
    assert out["imported_counts"]["records"] == 1
    assert out["imported_counts"]["measurements"] == 1
    assert out["imported_counts"]["members"] == 1

    # The teen is NO LONGER a login of the old family.
    memberships = (
        await client.get(f"/families/{unit_id}/memberships", headers=_auth(owner_token))
    ).json()
    assert teen_user_id not in [str(mm["user_id"]) for mm in memberships]

    # Their old person stays, now managed (user_id cleared) with history intact.
    old_members = (
        await client.get(f"/families/{unit_id}/members", headers=_auth(owner_token))
    ).json()
    old_teen = next(mm for mm in old_members if mm["id"] == teen_member_id)
    assert old_teen["user_id"] is None
    old_records = (
        await client.get(
            f"/families/{unit_id}/records?member_id={teen_member_id}", headers=_auth(owner_token)
        )
    ).json()
    assert any(r["title"] == "Asthma" for r in old_records)

    # The teen now owns a fresh family, and their data decrypts there correctly.
    me = (await client.get("/me", headers=_auth(teen_token))).json()
    my_units = [u["id"] for u in me["units"]]
    assert my_units == [new_family_id]  # exactly one family, the new one

    new_members = (
        await client.get(f"/families/{new_family_id}/members", headers=_auth(teen_token))
    ).json()
    new_self = next(mm for mm in new_members if mm["is_self"])
    assert new_self["user_id"] == teen_user_id
    new_records = (
        await client.get(
            f"/families/{new_family_id}/records?member_id={new_self['id']}",
            headers=_auth(teen_token),
        )
    ).json()
    assert any(r["title"] == "Asthma" for r in new_records)
    new_measurements = (
        await client.get(
            f"/families/{new_family_id}/measurements?member_id={new_self['id']}",
            headers=_auth(teen_token),
        )
    ).json()
    assert any(x["value"] == 60 for x in new_measurements)

    async with db.SessionLocal() as session:
        moved = await session.scalar(
            select(ConnectorDeletion).where(ConnectorDeletion.family_id == uuid.UUID(new_family_id))
        )
    assert moved is not None and str(moved.member_id) == new_self["id"]
    assert (moved.provider, moved.item_key) == ("oura", "oura:1")

    # Departure proposes from the family the departing login actually administers.
    conns = (await client.get(f"/units/{unit_id}/connections", headers=_auth(owner_token))).json()
    bridge = next(c for c in conns if c["other_family_id"] == new_family_id)
    assert bridge["status"] == "pending"
    assert bridge["direction"] == "incoming"
    from app.models.audit import AuditAction, AuditLog
    from app.models.connection import UnitConnection
    from app.models.member_link import LinkStatus, MemberLink

    async with db.SessionLocal() as session:
        conn = await session.get(UnitConnection, uuid.UUID(bridge["id"]))
        link = await session.scalar(select(MemberLink).where(MemberLink.connection_id == conn.id))
        assert str(conn.requester_family_id) == new_family_id
        assert str(conn.requested_by_user_id) == teen_user_id
        assert conn.responded_by_user_id is None
        assert str(link.a_member_id) == new_self["id"]
        assert str(link.suggested_b_member_id) == teen_member_id
        assert link.b_member_id is None and link.confirmed_by_user_id is None
        assert link.status == LinkStatus.pending
        assert not list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.resource.in_([str(conn.id), str(link.id)]),
                    AuditLog.action.in_([AuditAction.connection_respond, AuditAction.link_confirm]),
                )
            )
        )
    unavailable = await client.get(
        f"/families/{unit_id}/connections/{bridge['id']}/links", headers=_auth(owner_token)
    )
    assert unavailable.status_code == 409
    accepted = await client.post(f"/connections/{bridge['id']}/accept", headers=_auth(owner_token))
    assert accepted.status_code == 200, accepted.text
    confirmed = await client.post(
        f"/families/{unit_id}/links/{link.id}/confirm",
        headers=_auth(owner_token),
        json={"member_id": teen_member_id},
    )
    assert confirmed.status_code == 200, confirmed.text
    owner_id = (await client.get("/me", headers=_auth(owner_token))).json()["id"]
    async with db.SessionLocal() as session:
        conn = await session.get(UnitConnection, conn.id)
        saved = await session.get(MemberLink, link.id)
        assert str(conn.responded_by_user_id) == str(saved.confirmed_by_user_id) == owner_id


@pytest.mark.asyncio
async def test_move_out_without_connection(client, *, mail):
    owner_token, unit_id = await _ctx(client, "noconn-owner@example.com")
    teen_token, teen_member_id, _teen_user_id = await _claim_teen(
        client, owner_token, unit_id, mail=mail
    )

    resp = await client.post(
        f"/families/{unit_id}/members/{teen_member_id}/move-out",
        json={"create_connection": False, "password": "correct horse battery staple"},
        headers=_auth(teen_token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["connection_id"] is None
    conns = (await client.get(f"/units/{unit_id}/connections", headers=_auth(owner_token))).json()
    assert conns == []


@pytest.mark.asyncio
async def test_move_out_detaches_through_shared_membership_sweep(client, monkeypatch, *, mail):
    from sqlalchemy import select

    import app.db as db
    from app.models.audit import AuditAction, AuditLog
    from app.services.erasure import sweep

    owner, unit = await _ctx(client, "shared-detach-owner@example.com")
    teen, member_id, user_id = await _claim_teen(client, owner, unit, mail=mail)
    membership_deletes = []
    delete_where = sweep.delete_where

    async def observe_delete(session, table, predicate, counts, **kwargs):
        result = await delete_where(session, table, predicate, counts, **kwargs)
        if table.name == "memberships":
            membership_deletes.append(counts["memberships"])
        return result

    monkeypatch.setattr(sweep, "delete_where", observe_delete)
    response = await client.post(
        f"/families/{unit}/members/{member_id}/move-out",
        json={"create_connection": False, "password": "correct horse battery staple"},
        headers=_auth(teen),
    )
    assert response.status_code == 200, response.text
    assert membership_deletes == [1]
    assert (await client.get(f"/families/{unit}/records", headers=_auth(teen))).status_code == 403
    roster = (await client.get(f"/families/{unit}/memberships", headers=_auth(owner))).json()
    assert all(m["user_id"] != user_id for m in roster)
    async with db.SessionLocal() as session:
        audit = (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.membership_revoke, AuditLog.resource == user_id
                )
            )
        ).scalar_one()
        assert audit.actor_id == user_id
        assert audit.reason == "Action recorded."


@pytest.mark.asyncio
async def test_move_out_requires_a_login_member(client, monkeypatch):
    from unittest.mock import Mock

    from app.api import units

    prepare = Mock(side_effect=AssertionError("managed target must refuse before staging"))
    monkeypatch.setattr(units, "prepare_move_out", prepare)
    owner_token, unit_id = await _ctx(client, "nologin-owner@example.com")
    managed = await _add_member(client, owner_token, unit_id, "Grandpa")
    resp = await client.post(
        f"/families/{unit_id}/members/{managed['id']}/move-out",
        json={"password": "correct horse battery staple"},
        headers=_auth(owner_token),
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == "member has no login to move out to"
    prepare.assert_not_called()


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_move_out_forbidden_for_unrelated_viewer(client, *, mail):
    owner_token, unit_id = await _ctx(client, "acl-owner@example.com")
    teen_token, teen_member_id, _ = await _claim_teen(client, owner_token, unit_id, mail=mail)

    # A local refusal must not end the unrelated account's session.
    other_token, _other_unit = await _ctx(client, "outsider@example.com")
    resp = await client.post(
        f"/families/{unit_id}/members/{teen_member_id}/move-out",
        json={"password": "correct horse battery staple"},
        headers=_auth(other_token),
    )
    assert resp.status_code == 404, resp.text

    assert (await client.get("/me", headers=_auth(other_token))).status_code == 200


@pytest.mark.asyncio
async def test_member_can_move_themselves_out(client, *, mail):
    owner_token, unit_id = await _ctx(client, "self-owner@example.com")
    teen_token, teen_member_id, teen_user_id = await _claim_teen(
        client, owner_token, unit_id, mail=mail
    )

    # The claimed member (a plain 'member' role, not admin) may move themselves out.
    resp = await client.post(
        f"/families/{unit_id}/members/{teen_member_id}/move-out",
        json={"create_connection": False, "password": "correct horse battery staple"},
        headers=_auth(teen_token),
    )
    assert resp.status_code == 200, resp.text
    me = (await client.get("/me", headers=_auth(teen_token))).json()
    assert me["units"][0]["id"] == resp.json()["new_family_id"]


# ---------------------------------------------------------------------------
# (c) Retention modes: what the OLD family keeps after the move-out.
# ---------------------------------------------------------------------------
PNG_1x1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6360000002000154a24f6f0000000049454e44ae426082"
)


async def _seed_teen_data(client, owner_token, unit_id, teen_member_id, owner_self_id):
    """Give the teen a broad slice of member-scoped data + demographics + a photo +
    a relationship, so a purge has something to sweep in many domains at once."""
    h = _auth(owner_token)
    base = f"/families/{unit_id}"
    assert (
        await client.patch(
            f"{base}/members/{teen_member_id}",
            json={"sex": "male", "birth_year": 2006, "blood_type": "O+"},
            headers=h,
        )
    ).status_code == 200
    assert (
        await client.put(
            f"{base}/members/{teen_member_id}/photo",
            files={"file": ("face.png", PNG_1x1, "image/png")},
            headers=h,
        )
    ).status_code == 200
    assert (
        await client.post(
            f"{base}/relationships",
            json={
                "from_member_id": owner_self_id,
                "to_member_id": teen_member_id,
                "relation_type": "parent",
            },
            headers=h,
        )
    ).status_code == 201
    for title, hereditary in (("Asthma", False), ("Familial-Hypercholesterolaemia", True)):
        resp = await client.post(
            f"{base}/records",
            json={
                "member_id": teen_member_id,
                "record_type": "condition",
                "title": title,
                "is_hereditary": hereditary,
            },
            headers=h,
        )
        assert resp.status_code == 201, resp.text
    assert (
        await client.post(
            f"{base}/measurements",
            json={
                "member_id": teen_member_id,
                "metric_type": "weight",
                "unit": "kg",
                "value": 60,
            },
            headers=h,
        )
    ).status_code == 201
    up = await client.post(
        f"{base}/documents",
        data={"member_id": teen_member_id, "document_type": "other"},
        files={"file": ("letter.txt", b"clinic letter for the teen", "text/plain")},
        headers=h,
    )
    assert up.status_code == 201, up.text
    supp = await client.post(
        f"{base}/supplements",
        json={"member_id": teen_member_id, "name": "Vitamin D", "frequency": "daily"},
        headers=h,
    )
    assert supp.status_code == 201, supp.text
    assert (
        await client.post(f"{base}/supplements/{supp.json()['id']}/log", json={}, headers=h)
    ).status_code in (200, 201)
    # The seeded catalog rides a migration, so create the exercise this unit needs.
    cat = await client.post(
        f"{base}/exercise-catalog",
        json={"name": "Back Squat", "measurement_type": "weight_reps"},
        headers=h,
    )
    assert cat.status_code == 201, cat.text
    session_body = {
        "member_id": teen_member_id,
        "performed_on": "2026-07-01",
        "title": "Leg day",
        "exercises": [
            {
                "catalog_item_id": cat.json()["id"],
                "name": "Back Squat",
                "measurement_type": "weight_reps",
                "position": 0,
                "sets": [{"position": 0, "weight": 60, "reps": 5, "completed": True}],
            }
        ],
    }
    ws = await client.post(f"{base}/workout-sessions", json=session_body, headers=h)
    assert ws.status_code == 201, ws.text
    ev = await client.post(
        f"{base}/events",
        json={
            "member_id": teen_member_id,
            "event_type": "appointment",
            "scheduled_for": "2026-08-01",
            "title": "Check-up",
        },
        headers=h,
    )
    assert ev.status_code == 201, ev.text


async def _self_member_id(client, token, unit_id):
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    return next(m for m in members if m["is_self"])["id"]


async def _count_member_rows(family_id, member_id):
    """Rows still owned by ``member_id`` in ``family_id``, per swept table — the mechanical
    assertion that no domain silently survives a purge.

    The move-out announcement is discounted: the sweep deliberately retains this
    text-free departure notice so co-members learn someone left. Every other
    notification kind still counts."""
    import uuid as _uuid

    from sqlalchemy import func, select

    import app.db as _db
    from app.services.erasure.sweep import purge_tables

    fid, mid = _uuid.UUID(str(family_id)), _uuid.UUID(str(member_id))
    left: dict[str, int] = {}
    async with _db.SessionLocal() as session:
        for table in purge_tables():
            stmt = (
                select(func.count())
                .select_from(table)
                .where(table.c.family_id == fid, table.c.member_id == mid)
            )
            if table.name == "notifications":
                stmt = stmt.where(table.c.kind != "moved_out")
            n = (await session.execute(stmt)).scalar_one()
            if n:
                left[table.name] = n
    return left


async def _count_table(table_name, family_id):
    """Rows of a family-scoped table (record_chunks, document_chunks, …) left in a family."""
    import uuid as _uuid

    from sqlalchemy import func, select

    import app.db as _db
    from app.models import Base

    table = Base.metadata.tables[table_name]
    async with _db.SessionLocal() as session:
        return (
            await session.execute(
                select(func.count())
                .select_from(table)
                .where(table.c.family_id == _uuid.UUID(str(family_id)))
            )
        ).scalar_one()


async def _person_erasure_counts(family_id, member_id):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.erasure import ErasureRequest

    async with db.SessionLocal() as session:
        request = (
            await session.execute(
                select(ErasureRequest).where(
                    ErasureRequest.target_family_id == uuid.UUID(family_id),
                    ErasureRequest.target_member_id == uuid.UUID(member_id),
                )
            )
        ).scalar_one()
        assert request.status == "completed", request.last_error
        return request.counts


async def _count_workout_children(family_id):
    """workout_exercises/sets carry no family_id — reach them through their session, so the
    new family's imported copy isn't mistaken for a leftover."""
    import uuid as _uuid

    from sqlalchemy import func, select

    import app.db as _db
    from app.models import Base

    sessions = Base.metadata.tables["workout_sessions"]
    exercises = Base.metadata.tables["workout_exercises"]
    sets_ = Base.metadata.tables["workout_sets"]
    fid = _uuid.UUID(str(family_id))
    async with _db.SessionLocal() as session:
        session_ids = select(sessions.c.id).where(sessions.c.family_id == fid)
        exercise_ids = select(exercises.c.id).where(exercises.c.session_id.in_(session_ids))
        n_ex = (
            await session.execute(
                select(func.count()).select_from(exercises).where(exercises.c.id.in_(exercise_ids))
            )
        ).scalar_one()
        n_sets = (
            await session.execute(
                select(func.count()).select_from(sets_).where(sets_.c.exercise_id.in_(exercise_ids))
            )
        ).scalar_one()
    return n_ex, n_sets


@pytest.mark.asyncio
async def test_move_out_defaults_to_full_copy(client, *, mail):
    """An old client body (no `retention` key) behaves exactly as before: the old family
    keeps everything and nothing is reported as purged."""
    owner_token, unit_id = await _ctx(client, "retain-default@example.com")
    owner_self = await _self_member_id(client, owner_token, unit_id)
    teen_token, teen_member_id, _ = await _claim_teen(client, owner_token, unit_id, mail=mail)
    await _seed_teen_data(client, owner_token, unit_id, teen_member_id, owner_self)

    resp = await client.post(
        f"/families/{unit_id}/members/{teen_member_id}/move-out",
        # deliberately no `retention` key
        json={"create_connection": False, "password": "correct horse battery staple"},
        headers=_auth(teen_token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["purged_counts"] == {}

    old_records = (
        await client.get(
            f"/families/{unit_id}/records?member_id={teen_member_id}", headers=_auth(owner_token)
        )
    ).json()
    assert {"Asthma", "Familial-Hypercholesterolaemia"} <= {r["title"] for r in old_records}
    docs = (
        await client.get(
            f"/families/{unit_id}/documents?member_id={teen_member_id}",
            headers=_auth(owner_token),
        )
    ).json()
    assert len(docs) == 1
    # Nothing was swept — the mechanical check still finds their rows.
    assert await _count_member_rows(unit_id, teen_member_id)


@pytest.mark.asyncio
async def test_move_out_placeholder_purges_every_member_scoped_domain(client, *, mail):
    owner_token, unit_id = await _ctx(client, "retain-placeholder@example.com")
    owner_self = await _self_member_id(client, owner_token, unit_id)
    teen_token, teen_member_id, _ = await _claim_teen(client, owner_token, unit_id, mail=mail)
    await _seed_teen_data(client, owner_token, unit_id, teen_member_id, owner_self)

    resp = await client.post(
        f"/families/{unit_id}/members/{teen_member_id}/move-out",
        json={
            "create_connection": True,
            "retention": "placeholder",
            "password": "correct horse battery staple",
        },
        headers=_auth(teen_token),
    )
    assert resp.status_code == 200, resp.text
    out = resp.json()
    new_family_id = out["new_family_id"]
    assert out["purged_counts"] == {}  # The purge now runs asynchronously.
    purged = await _person_erasure_counts(unit_id, teen_member_id)
    assert purged["medical_records"] == 2
    assert purged["measurements"] == 1
    assert purged["documents"] == 1
    assert purged["workout_sessions"] == 1

    # The PERSON survives as a placeholder: demographics, photo and relationships intact.
    old_members = (
        await client.get(f"/families/{unit_id}/members", headers=_auth(owner_token))
    ).json()
    placeholder = next(m for m in old_members if m["id"] == teen_member_id)
    assert placeholder["user_id"] is None
    assert placeholder["display_name"] == "Teen"
    assert placeholder["sex"] == "male"
    assert placeholder["birth_year"] == 2006
    assert placeholder["has_photo"] is True
    assert (
        await client.get(
            f"/families/{unit_id}/members/{teen_member_id}/photo", headers=_auth(owner_token)
        )
    ).status_code == 200
    rels = (
        await client.get(f"/families/{unit_id}/relationships", headers=_auth(owner_token))
    ).json()
    assert any(
        r["from_member_id"] == owner_self and r["to_member_id"] == teen_member_id for r in rels
    )

    # ...but NOTHING they owned is left behind, in ANY member-scoped domain.
    assert await _count_member_rows(unit_id, teen_member_id) == {}
    # Children that carry no member_id of their own go too (chunks, sets, links).
    assert await _count_workout_children(unit_id) == (0, 0)
    assert await _count_table("record_chunks", unit_id) == 0
    assert await _count_table("document_chunks", unit_id) == 0
    assert await _count_table("record_document_links", unit_id) == 0
    # ...while the new family's imported copy of those children is untouched.
    assert await _count_workout_children(new_family_id) == (1, 1)

    # Their copy is intact in the NEW family — a purge is a move, never a delete.
    new_records = (
        await client.get(f"/families/{new_family_id}/records", headers=_auth(teen_token))
    ).json()
    assert {"Asthma", "Familial-Hypercholesterolaemia"} <= {r["title"] for r in new_records}
    new_docs = (
        await client.get(f"/families/{new_family_id}/documents", headers=_auth(teen_token))
    ).json()
    assert len(new_docs) == 1

    # Co-members are told, via a text-free family notification.
    notes = (
        await client.get(f"/families/{unit_id}/notifications", headers=_auth(owner_token))
    ).json()
    moved = [n for n in notes if n["kind"] == "moved_out"]
    assert len(moved) == 1
    assert moved[0]["member_id"] == teen_member_id
    assert moved[0]["member_name"] == "Teen"

    # The handoff retains action and member identity without storing contextual text.
    audit = (
        await client.get(
            f"/families/{unit_id}/audit",
            params={"action": "member_moveout"},
            headers=_auth(owner_token),
        )
    ).json()
    assert len(audit) == 1
    assert audit[0]["resource"] == teen_member_id
    assert audit[0]["reason"] == "Action recorded."


@pytest.mark.asyncio
async def test_move_out_placeholder_hereditary_keeps_the_genetic_history(client, *, mail):
    owner_token, unit_id = await _ctx(client, "retain-hereditary@example.com")
    owner_self = await _self_member_id(client, owner_token, unit_id)
    teen_token, teen_member_id, _ = await _claim_teen(client, owner_token, unit_id, mail=mail)
    await _seed_teen_data(client, owner_token, unit_id, teen_member_id, owner_self)

    resp = await client.post(
        f"/families/{unit_id}/members/{teen_member_id}/move-out",
        json={
            "create_connection": False,
            "retention": "placeholder_hereditary",
            "password": "correct horse battery staple",
        },
        headers=_auth(teen_token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["purged_counts"] == {}
    assert (await _person_erasure_counts(unit_id, teen_member_id))["medical_records"] == 1

    old_records = (
        await client.get(
            f"/families/{unit_id}/records?member_id={teen_member_id}", headers=_auth(owner_token)
        )
    ).json()
    assert [r["title"] for r in old_records] == ["Familial-Hypercholesterolaemia"]
    assert all(r["is_hereditary"] for r in old_records)
    # Everything else still went.
    assert set(await _count_member_rows(unit_id, teen_member_id)) == {"medical_records"}

    # The point of the mode: the parent's hereditary-risk view still names the condition.
    risk = await client.get(
        f"/families/{unit_id}/members/{owner_self}/hereditary-risk", headers=_auth(owner_token)
    )
    assert risk.status_code == 200, risk.text
    assert any("Hypercholesterolaemia" in item["title"] for item in risk.json())


@pytest.mark.asyncio
async def test_move_out_placeholder_deletes_offloaded_blob_files(
    client, tmp_path, monkeypatch, *, mail
):
    """With DM_BLOB_BACKEND=fs the ciphertext lives on disk, not in the DB row — deleting
    the row alone would leave the file behind forever. The durable outbox deletes files
    after the cut commits."""
    from app.services.blobstore import FsBlobStore

    blob_root = tmp_path / "blobs"
    store = FsBlobStore(str(blob_root))
    monkeypatch.setattr("app.services.documents.get_blob_store", lambda: store)
    monkeypatch.setattr("app.services.documents.blob_store_for", lambda backend: store)
    monkeypatch.setattr("app.services.file_snapshot.blob_store_for", lambda backend: store)
    monkeypatch.setattr("app.services.erasure.outbox.blob_store_for", lambda backend: store)

    owner_token, unit_id = await _ctx(client, "retain-blobs@example.com")
    teen_token, teen_member_id, _ = await _claim_teen(client, owner_token, unit_id, mail=mail)
    up = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": teen_member_id, "document_type": "other"},
        files={"file": ("scan.txt", b"offloaded ciphertext source", "text/plain")},
        headers=_auth(owner_token),
    )
    assert up.status_code == 201, up.text
    files_before = [p for p in blob_root.rglob("*") if p.is_file()]
    assert files_before, "the document blob should have been offloaded to the fs store"

    resp = await client.post(
        f"/families/{unit_id}/members/{teen_member_id}/move-out",
        json={
            "create_connection": False,
            "retention": "placeholder",
            "password": "correct horse battery staple",
        },
        headers=_auth(teen_token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["purged_counts"] == {}
    assert (await _person_erasure_counts(unit_id, teen_member_id))["documents"] == 1
    assert [p for p in blob_root.rglob("*") if p.is_file()] == []


async def test_move_out_preserves_legacy_unknown_size_photo(client, monkeypatch, *, mail):
    from uuid import UUID

    from sqlalchemy import update

    import app.db as db
    from app.models.document import ScanStatus
    from app.models.family import FamilyMember
    from tests.file_safety_helpers import CORPUS, FIXTURE_NOW, fixed_file_environment

    with fixed_file_environment(monkeypatch):
        owner_token, unit_id = await _ctx(client, "legacy-photo-move@example.com")
        teen_token, teen_member_id, _ = await _claim_teen(client, owner_token, unit_id, mail=mail)
        raw = (CORPUS / "control.png").read_bytes()
        uploaded = await client.put(
            f"/families/{unit_id}/members/{teen_member_id}/photo",
            files={"file": ("photo.png", raw, "image/png")},
            headers=_auth(owner_token),
        )
        assert uploaded.status_code == 200, uploaded.text
        async with db.SessionLocal() as session:
            await session.execute(
                update(FamilyMember)
                .where(FamilyMember.id == UUID(teen_member_id))
                .values(
                    photo_size_bytes=0, photo_scan_status=ScanStatus.clean, updated_at=FIXTURE_NOW
                )
            )
            await session.commit()
        moved = await client.post(
            f"/families/{unit_id}/members/{teen_member_id}/move-out",
            json={
                "create_connection": False,
                "retention": "placeholder",
                "password": "correct horse battery staple",
            },
            headers=_auth(teen_token),
        )
        assert moved.status_code == 200, moved.text
        target = moved.json()["new_family_id"]
        members = (
            await client.get(f"/families/{target}/members", headers=_auth(teen_token))
        ).json()
        person = next(member for member in members if member["is_self"])
        assert person["has_photo"] is True
        downloaded = await client.get(
            f"/families/{target}/members/{person['id']}/photo", headers=_auth(teen_token)
        )
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == raw


@pytest.mark.asyncio
async def test_move_out_self_mover_keeps_is_self_on_the_placeholder(client, *, mail):
    """The founder — whose person IS the unit's stored ``is_self`` root — moves themselves
    out under a purge mode. A second owner is invited first so the last-owner guard doesn't
    fire. Their placeholder must keep ``is_self`` set: the flag is the family's tree root,
    not a claim on the login, and the purge must not disturb it."""
    import uuid as _uuid

    import app.db as _db
    from app.models.family import FamilyMember

    founder_token, unit_id = await _ctx(client, "retain-selfflag@example.com")
    founder_member_id = await _self_member_id(client, founder_token, unit_id)
    async with _db.SessionLocal() as session:
        before = await session.get(FamilyMember, _uuid.UUID(founder_member_id))
        assert before is not None and before.is_self is True  # precondition, not the assertion

    invite = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": "coowner@example.com", "role": "owner", "name": "Co Owner"},
        headers=_auth(founder_token),
    )
    assert invite.status_code == 201, invite.text
    accepted = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": "correct horse battery staple",
            "country": "GB",
        },
    )
    assert accepted.status_code == 201, accepted.text
    co_token = accepted.json()["access_token"]
    co_uid = (await client.get("/me", headers=_auth(co_token))).json()["id"]
    confirmed = await client.post(
        f"/families/{unit_id}/memberships/{co_uid}/confirm-role", headers=_auth(founder_token)
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["role"] == "owner"
    assert confirmed.json()["pending_role"] is None

    resp = await client.post(
        f"/families/{unit_id}/members/{founder_member_id}/move-out",
        json={
            "create_connection": False,
            "retention": "placeholder",
            "password": "correct horse battery staple",
        },
        headers=_auth(founder_token),
    )
    assert resp.status_code == 200, resp.text
    async with _db.SessionLocal() as session:
        placeholder = await session.get(FamilyMember, _uuid.UUID(founder_member_id))
        assert placeholder is not None
        assert placeholder.is_self is True  # the stored root survives the purge
        assert placeholder.user_id is None  # ...but the login is detached


@pytest.mark.asyncio
async def test_move_out_last_owner_still_blocked_under_a_purge_mode(client):
    owner_token, unit_id = await _ctx(client, "retain-lastowner@example.com")
    owner_self = await _self_member_id(client, owner_token, unit_id)
    resp = await client.post(
        f"/families/{unit_id}/members/{owner_self}/move-out",
        json={"retention": "placeholder", "password": "correct horse battery staple"},
        headers=_auth(owner_token),
    )
    assert resp.status_code == 409, resp.text
    assert "owner" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_move_out_rejects_an_unknown_retention_mode(client, *, mail):
    owner_token, unit_id = await _ctx(client, "retain-badmode@example.com")
    teen_token, teen_member_id, _ = await _claim_teen(client, owner_token, unit_id, mail=mail)
    resp = await client.post(
        f"/families/{unit_id}/members/{teen_member_id}/move-out",
        json={"retention": "delete_everything", "password": "correct horse battery staple"},
        headers=_auth(teen_token),
    )
    assert resp.status_code == 422, resp.text


# Tables owning rows by `member_id` but carrying NO `family_id`, each with the reason the
# purge can't (and needn't) reach them. Empty today — every member-scoped table is also
# family-scoped. Adding an entry is a deliberate act: without a family_id the purge has no
# safe scope, so those rows outlive a placeholder move-out and someone must argue why that
# is acceptable. (member_links / member_relationships / shared_records don't appear here —
# they key on a_/b_/from_/to_/source_member_id, not `member_id`, and are kept on purpose.)
_MEMBER_TABLES_WITHOUT_FAMILY_ID: dict[str, str] = {}


def test_purge_sweeps_or_excludes_every_member_scoped_model():
    """Drift guard, the inverse of the archive's: a new domain that owns rows by
    ``member_id`` must be swept by the purge or explicitly excluded. Left unhandled it
    would silently survive a move-out, leaving the departed member's data in the family
    they left — a privacy leak, not just an incomplete zip."""
    from app.models import Base
    from app.services.erasure.sweep import PURGE_EXCLUDED_MEMBER_TABLES, purge_tables

    swept = {t.name for t in purge_tables()}
    unhandled = []
    for mapper in Base.registry.mappers:
        table = mapper.local_table
        if table is None or "member_id" not in table.c:
            continue
        if not any(
            fk.column.table.name == "family_members" for fk in table.c["member_id"].foreign_keys
        ):
            continue
        if "family_id" not in table.c:
            # NOT a free pass: the purge keys on family_id + member_id, so a member-scoped
            # table without one is unreachable and would silently survive a placeholder
            # move-out. It has to be justified here, not skipped.
            if table.name not in _MEMBER_TABLES_WITHOUT_FAMILY_ID:
                unhandled.append(table.name)
            continue
        if table.name in swept or table.name in PURGE_EXCLUDED_MEMBER_TABLES:
            continue
        unhandled.append(table.name)
    assert not unhandled, (
        "member-scoped tables neither swept by purge_tables nor justified in "
        "PURGE_EXCLUDED_MEMBER_TABLES / _MEMBER_TABLES_WITHOUT_FAMILY_ID: "
        f"{sorted(unhandled)}"
    )
    # The exclusions must stay real tables, so a rename can't silently disable the guard.
    assert set(PURGE_EXCLUDED_MEMBER_TABLES) <= set(Base.metadata.tables)


@pytest.mark.parametrize("retention", ["full_copy", "placeholder", "placeholder_hereditary"])
@pytest.mark.asyncio
async def test_moveout_stops_old_connectors_in_every_retention_mode(client, retention, *, mail):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.integration import Integration

    owner, old_family = await _ctx(client, f"connector-owner-{retention}@example.com")
    departing, member_id, _ = await _claim_teen(client, owner, old_family, mail=mail)
    other = await _add_member(client, owner, old_family, "Staying person")
    other_token, other_family = await _ctx(client, f"connector-other-{retention}@example.com")
    other_family_members = (
        await client.get(
            f"/families/{other_family}/members",
            headers=_auth(other_token),
        )
    ).json()
    other_self = next(row["id"] for row in other_family_members if row["is_self"])
    async with db.SessionLocal() as session:
        departing_rows = [
            Integration(
                family_id=uuid.UUID(old_family),
                member_id=uuid.UUID(member_id),
                provider=provider,
                status=status,
                credentials_ciphertext=b"test-only",
            )
            for provider, status in [
                ("polar", "active"),
                ("withings", "error"),
                ("fitbit", "discontinued"),
                ("oura", "active"),
                ("dexcom", "disabled"),
                ("strava", "error"),
                ("libreview", "active"),
            ]
        ]
        staying = Integration(
            family_id=uuid.UUID(old_family),
            member_id=uuid.UUID(other["id"]),
            provider="polar",
            credentials_ciphertext=b"test-only",
        )
        elsewhere = Integration(
            family_id=uuid.UUID(other_family),
            member_id=uuid.UUID(other_self),
            provider="withings",
            credentials_ciphertext=b"test-only",
        )
        session.add_all([*departing_rows, staying, elsewhere])
        await session.commit()
        removed_ids = {row.id for row in departing_rows}
        retained_ids = {staying.id, elsewhere.id}
    recorded = await client.post(
        f"/families/{old_family}/measurements",
        headers=_auth(owner),
        json={"member_id": member_id, "metric_type": "weight", "value": 60, "unit": "kg"},
    )
    assert recorded.status_code == 201, recorded.text
    moved = await client.post(
        f"/families/{old_family}/members/{member_id}/move-out",
        headers=_auth(departing),
        json={
            "create_connection": False,
            "retention": retention,
            "password": "correct horse battery staple",
        },
    )
    assert moved.status_code == 200, moved.text
    new_family = moved.json()["new_family_id"]
    async with db.SessionLocal() as session:
        rows = list((await session.execute(select(Integration))).scalars())
        assert removed_ids.isdisjoint({row.id for row in rows})
        assert retained_ids <= {row.id for row in rows}
        assert all(str(row.family_id) != new_family for row in rows)
    old_readings = (
        await client.get(
            f"/families/{old_family}/measurements",
            headers=_auth(owner),
            params={"member_id": member_id},
        )
    ).json()
    assert bool(old_readings) is (retention == "full_copy")
    new_readings = await client.get(
        f"/families/{new_family}/measurements",
        headers=_auth(departing),
    )
    assert new_readings.status_code == 200, new_readings.text
    assert any(row["value"] == 60 for row in new_readings.json())


@pytest.mark.asyncio
async def test_failed_moveout_rolls_back_connector_deletion(client, monkeypatch, *, mail):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.api import units
    from app.models.audit import AuditAction
    from app.models.family import Family, FamilyMember
    from app.models.integration import Integration

    owner, family = await _ctx(client, "connector-rollback-owner@example.com")
    departing, member_id, _ = await _claim_teen(client, owner, family, mail=mail)
    async with db.SessionLocal() as session:
        row = Integration(
            family_id=uuid.UUID(family),
            member_id=uuid.UUID(member_id),
            provider="withings",
            credentials_ciphertext=b"unchanged",
        )
        session.add(row)
        await session.commit()
        integration_id = row.id
        before_families = set((await session.execute(select(Family.id))).scalars())
        before_member = await session.get(FamilyMember, uuid.UUID(member_id))
        assert before_member is not None
        before_user = before_member.user_id
    original_audit = units.record_audit

    async def fail_after_deletion(session, **kwargs):
        if kwargs["action"] == AuditAction.member_moveout:
            assert await session.get(Integration, integration_id) is None
            raise RuntimeError("handoff rollback probe")
        return await original_audit(session, **kwargs)

    monkeypatch.setattr(units, "record_audit", fail_after_deletion)
    failed = await client.post(
        f"/families/{family}/members/{member_id}/move-out",
        headers=_auth(departing),
        json={
            "create_connection": False,
            "retention": "full_copy",
            "password": "correct horse battery staple",
        },
    )
    assert failed.status_code == 500
    assert failed.json() == {"detail": "Internal Server Error"}
    async with db.SessionLocal() as session:
        retained = await session.get(Integration, integration_id)
        assert retained is not None and retained.credentials_ciphertext == b"unchanged"
        assert set((await session.execute(select(Family.id))).scalars()) == before_families
        member = await session.get(FamilyMember, uuid.UUID(member_id))
        assert member is not None and member.user_id == before_user


def test_moveout_copy_sanitizes_legacy_row_preserving_identity():
    import datetime as dt
    import uuid

    from app.models.audit import ActorType, AuditAction, AuditLog
    from app.services.moveout import _copy_audit_row

    now = dt.datetime(2026, 10, 18, 12, tzinfo=dt.UTC)
    resource, related = uuid.UUID(int=2), uuid.UUID(int=3)
    original = AuditLog(
        id=uuid.UUID(int=1),
        family_id=uuid.UUID(int=4),
        actor_type=ActorType.user,
        actor_id=str(uuid.UUID(int=5)),
        action=AuditAction.document_read,
        created_at=now,
        updated_at=now,
        retention_class="routine",
        resource=f"PATIENT_RESOURCE_SENTINEL ({resource})",
        reason="PRIVATE_TEXT_SENTINEL",
        evidence_ids=[str(related)],
        format_version=0,
    )
    copied = _copy_audit_row(original)
    for key in (
        "id",
        "family_id",
        "actor_type",
        "actor_id",
        "action",
        "created_at",
        "updated_at",
        "retention_class",
    ):
        assert getattr(copied, key) == getattr(original, key)
    assert copied.resource is None and copied.reason == "Legacy audit detail removed."
    assert copied.evidence_ids == [str(resource), str(related)]
    assert copied.format_version == 1
    assert original.format_version == 0


@pytest.mark.parametrize(
    "evidence",
    [["INVALID_EVIDENCE_SENTINEL"], [None]],
)
def test_moveout_copy_rejects_invalid_evidence_without_echo(evidence):
    from app.models.audit import ActorType, AuditAction, AuditLog
    from app.services.moveout import _copy_audit_row

    row = AuditLog(
        actor_type=ActorType.worker,
        actor_id="worker",
        action=AuditAction.document_read,
        evidence_ids=evidence,
        format_version=0,
    )
    with pytest.raises(ValueError, match="^Invalid audit evidence IDs.$"):
        _copy_audit_row(row)


@pytest.mark.parametrize("existing", [19, 20])
def test_moveout_copy_drops_entire_over_cap_legacy_evidence(existing):
    import uuid

    from app.models.audit import ActorType, AuditAction, AuditLog
    from app.services.moveout import _copy_audit_row

    row = AuditLog(
        id=uuid.UUID(int=100),
        actor_type=ActorType.worker,
        actor_id="worker",
        action=AuditAction.document_read,
        resource=str(uuid.UUID(int=1)),
        reason="LEGACY_PRIVATE_SENTINEL",
        evidence_ids=[str(uuid.UUID(int=i)) for i in range(2, existing + 2)],
        format_version=0,
    )
    copied = _copy_audit_row(row)
    assert copied.id == row.id and copied.actor_id == row.actor_id
    assert copied.resource == "00000000-0000-0000-0000-000000000001"
    assert copied.reason == "Legacy audit detail removed."
    assert copied.evidence_ids == []
    assert copied.format_version == 1
    assert len(row.evidence_ids) == existing


@pytest.mark.security_foundation
@pytest.mark.asyncio
async def test_pending_bridge_has_no_tree_or_sharing_authority(client, frozen_app_clock):
    import uuid

    from sqlalchemy import select

    from app import db
    from app.models.breakglass import BreakGlassGrant
    from app.models.record import MedicalRecord
    from app.models.share import SharedRecord
    from app.security.locks import acquire_family_crypto_lock
    from app.security.principal import Principal
    from app.services.connection_authority import request_bridge
    from app.services.family_tree import assemble_connected_tree
    from app.services.propagation import propagate_record
    from tests.test_links import _ctx as link_ctx
    from tests.test_links import _member

    a, af, am = await link_ctx(client, "pending-bridge-a@example.com")
    b, bf, bm = await link_ctx(client, "pending-bridge-b@example.com")
    relative = await _member(client, a, af, "Synthetic sibling")
    await client.post(
        f"/families/{af}/relationships",
        headers=_auth(a),
        json={"from_member_id": am, "to_member_id": relative, "relation_type": "sibling"},
    )
    uid = uuid.UUID((await client.get("/me", headers=_auth(a))).json()["id"])
    async with db.SessionLocal() as session:
        for fid in sorted({uuid.UUID(af), uuid.UUID(bf)}):
            await acquire_family_crypto_lock(session, fid, blocking=True)
        conn, link = await request_bridge(
            session,
            requester_family_id=uuid.UUID(af),
            addressee_family_id=uuid.UUID(bf),
            proposer_user_id=uid,
            proposer_member_id=uuid.UUID(relative),
            suggested_member_id=uuid.UUID(bm),
            proposer_member_name="Synthetic sibling",
        )
        grant = BreakGlassGrant(
            family_id=uuid.UUID(af), member_id=uuid.UUID(am), connection_id=conn.id
        )
        session.add(grant)
        await session.commit()
    # Even a materialized standing grant is unusable over a pending connection.
    emergency = await client.post(
        f"/connections/{conn.id}/break-glass?family_id={bf}",
        headers=_auth(b),
        json={"member_id": am},
    )
    assert emergency.status_code == 400, emergency.text
    made = await client.post(
        f"/families/{af}/records",
        headers=_auth(a),
        json={
            "member_id": am,
            "record_type": "condition",
            "title": "Synthetic inherited condition",
            "is_hereditary": True,
        },
    )
    assert made.status_code == 201, made.text

    async def propagated():
        async with db.SessionLocal() as session:
            record = await session.get(MedicalRecord, uuid.UUID(made.json()["id"]))
            copies = await propagate_record(
                session, record, Principal.user(str(uid)), shared_by_user_id=uid
            )
            await session.commit()
            return len(copies)

    assert await propagated() == 0
    async with db.SessionLocal() as session:
        tree = await assemble_connected_tree(session, uuid.UUID(af), uuid.UUID(am))
        assert uuid.UUID(bf) not in {member.family_id for member in tree.members.values()}
        assert not list(await session.scalars(select(SharedRecord)))
    assert (
        await client.get(f"/families/{af}/connections/{conn.id}/links", headers=_auth(a))
    ).status_code == 409
    assert (
        await client.post(f"/connections/{conn.id}/accept", headers=_auth(b))
    ).status_code == 200
    assert await propagated() == 0
    assert (
        await client.post(
            f"/families/{bf}/links/{link.id}/confirm", headers=_auth(b), json={"member_id": bm}
        )
    ).status_code == 200
    assert await propagated() == 1


@pytest.mark.asyncio
async def test_self_move_prelocks_destination_before_import(client, monkeypatch, mail):
    from app.services import moveout

    owner, fid = await _ctx(client, "prelock-move@example.com")
    token, mid, _ = await _claim_teen(client, owner, fid, mail=mail)
    original = moveout.apply_portable_import

    async def checked(session, target_family_id, *args, **kwargs):
        locked = session.info["login_family_locks"]
        assert locked[0] is session.sync_session.get_transaction()
        assert target_family_id in locked[1]
        return await original(session, target_family_id, *args, **kwargs)

    monkeypatch.setattr(moveout, "apply_portable_import", checked)
    response = await client.post(
        f"/families/{fid}/members/{mid}/move-out",
        headers=_auth(token),
        json={"create_connection": True, "password": "correct horse battery staple"},
    )
    assert response.status_code == 200, response.text
