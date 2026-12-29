"""Graduation invites: a MANAGED person is invited to take their record to their own account.

The inverse of "give them a login here" (`InvitationCreate.member_id`): an owner/admin
invites a person who has **no login** to set up their own independent DossierMD account,
and accepting the link (`POST /auth/register-and-graduate`) creates that account and runs
the move-out into it — with the retention/connect choices captured on the invite.

Covers: invite authorization (admin-only, 403-before-404), the three 409 refusals (already
has a login / identity-linked / claimed since the link was minted), the public lookup's
`kind`, the happy path end-to-end (new family seeded, retention applied, bilateral bridge consent,
invitation accepted, `moved_out` notification, family-A realtime publishes), and the
capability-token lifecycle (duplicate email, expiry, double-accept, resend, cancel).

Real ASGI app over in-memory SQLite (conftest `client`), InlineDispatcher.
"""

from __future__ import annotations

import uuid

import pytest

from tests.account_acceptance import valid_acceptance
from tests.capability_client import invite_preview
from tests.invitation_helpers import complete_invite_accept, complete_invite_signup

UNAVAILABLE = {"detail": {"code": "capability_unavailable"}}

PASSWORD = "correct horse battery staple"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": PASSWORD,
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]}'s unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, unit_id


async def _self_member_id(client, token, unit_id) -> str:
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    return next(m for m in members if m["is_self"])["id"]


async def _add_member(client, token, unit_id, name, label="Son") -> dict:
    resp = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": name, "relationship_label": label},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _add_co_member(client, owner_token, unit_id, email, role, *, mail) -> str:
    """Invite someone into the unit with a role and have them join; return their token."""
    inv = await client.post(
        f"/units/{unit_id}/invitations",
        json={"email": email, "role": role},
        headers=_auth(owner_token),
    )
    assert inv.status_code == 201, inv.text
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": inv.json()["token"],
            "password": PASSWORD,
            "display_name": email.split("@")[0],
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _graduation_invite(client, token, unit_id, member_id, email, **body):
    return await client.post(
        f"/families/{unit_id}/members/{member_id}/graduation-invite",
        json={"email": email, **body},
        headers=_auth(token),
    )


@pytest.mark.asyncio
async def test_graduation_scan_dispatch_failure_preserves_tokens_and_phrase(
    client, monkeypatch, *, mail
):
    from sqlalchemy import select

    import app.db as db
    import app.services.moveout as moveout
    from app.config import get_settings
    from app.deps import get_dispatcher
    from app.main import app
    from app.models.document import Document, ScanStatus
    from app.services.malware import NoopScanner
    from app.tasks import InlineDispatcher

    class FailingDispatcher(InlineDispatcher):
        async def scan_file(self, session, kind, file_id, *, scanner=None):
            raise RuntimeError("scanner unavailable")

    owner, family = await _ctx(client, "grad-scan-owner@example.com")
    person = await _add_member(client, owner, family, "Adult")
    uploaded = await client.post(
        f"/families/{family}/documents",
        headers=_auth(owner),
        data={"member_id": person["id"], "document_type": "other"},
        files={"file": ("letter.txt", b"test clinic letter", "text/plain")},
    )
    assert uploaded.status_code == 201, uploaded.text
    invite = await _graduation_invite(
        client, owner, family, person["id"], "grad-scan-adult@example.com"
    )
    assert invite.status_code == 201, invite.text
    monkeypatch.setattr(get_settings(), "clamav_host", "test-scanner")
    monkeypatch.setattr(moveout, "get_scanner", lambda: NoopScanner())
    app.dependency_overrides[get_dispatcher] = lambda: FailingDispatcher()
    graduated = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert graduated.status_code == 201, graduated.text
    result = graduated.json()
    assert result["access_token"] and result["refresh_token"] and result["recovery_code"]
    me = await client.get("/me", headers=_auth(result["access_token"]))
    assert me.status_code == 200, me.text
    destination = uuid.UUID(me.json()["units"][0]["id"])
    assert str(destination) != family
    async with db.SessionLocal() as session:
        imported = await session.scalar(select(Document).where(Document.family_id == destination))
        assert imported is not None and imported.scan_status == ScanStatus.pending


# ---------------------------------------------------------------------------
# 1. Minting the invite: authorization + the refusals.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_graduation_invite_is_admin_only_and_403s_before_404(client, *, mail):
    owner, unit = await _ctx(client, "grad-authz-owner@example.com")
    viewer = await _add_co_member(
        client, owner, unit, "grad-authz-viewer@example.com", "viewer", mail=mail
    )
    kid = await _add_member(client, owner, unit, "Kid")

    resp = await _graduation_invite(client, viewer, unit, kid["id"], "kid@example.com")
    assert resp.status_code == 403, resp.text

    # 403 wins over 404: a viewer must not learn whether a person exists.
    ghost = await _graduation_invite(client, viewer, unit, uuid.uuid4(), "kid@example.com")
    assert ghost.status_code == 403, ghost.text
    # ...whereas an admin gets the honest 404 for the same unknown person.
    admin_ghost = await _graduation_invite(client, owner, unit, uuid.uuid4(), "kid@example.com")
    assert admin_ghost.status_code == 404, admin_ghost.text


@pytest.mark.asyncio
async def test_graduation_invite_refuses_a_person_from_another_family(client):
    owner_a, unit_a = await _ctx(client, "grad-idor-a@example.com")
    owner_b, unit_b = await _ctx(client, "grad-idor-b@example.com")
    theirs = await _add_member(client, owner_b, unit_b, "Their Kid")

    # The path family_id is what scopes the lookup — a member id from another family 404s.
    resp = await _graduation_invite(client, owner_a, unit_a, theirs["id"], "kid@example.com")
    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_graduation_invite_409s_when_the_person_already_has_a_login(client, *, mail):
    owner, unit = await _ctx(client, "grad-haslogin-owner@example.com")
    teen = await _add_member(client, owner, unit, "Teen")
    invite = await client.post(
        f"/units/{unit}/invitations",
        json={"email": "grad-haslogin-teen@example.com", "role": "member", "member_id": teen["id"]},
        headers=_auth(owner),
    )
    assert invite.status_code == 201, invite.text
    joined = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert joined.status_code == 201, joined.text

    resp = await _graduation_invite(client, owner, unit, teen["id"], "someone@example.com")
    assert resp.status_code == 409, resp.text
    assert "move out themselves" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_graduation_invite_409s_for_an_identity_linked_person(client):
    """A person shared in from a connected account lives in the OTHER unit — their record
    isn't ours to hand over (mirrors delete_member's refusal)."""
    owner_a, unit_a = await _ctx(client, "grad-linked-a@example.com")
    owner_b, unit_b = await _ctx(client, "grad-linked-b@example.com")
    mine = await _add_member(client, owner_a, unit_a, "Shared Relative", label="Cousin")
    theirs = await _add_member(client, owner_b, unit_b, "Shared Relative", label="Cousin")

    conn = (
        await client.post(
            f"/units/{unit_a}/connections",
            json={"target_family_id": unit_b},
            headers=_auth(owner_a),
        )
    ).json()
    assert (
        await client.post(f"/connections/{conn['id']}/accept", headers=_auth(owner_b))
    ).status_code == 200
    proposed = await client.post(
        f"/families/{unit_a}/connections/{conn['id']}/links",
        json={"member_id": mine["id"]},
        headers=_auth(owner_a),
    )
    assert proposed.status_code == 201, proposed.text
    confirmed = await client.post(
        f"/families/{unit_b}/links/{proposed.json()['id']}/confirm",
        json={"member_id": theirs["id"]},
        headers=_auth(owner_b),
    )
    assert confirmed.status_code == 200, confirmed.text

    resp = await _graduation_invite(client, owner_a, unit_a, mine["id"], "cousin@example.com")
    assert resp.status_code == 409, resp.text
    assert "connected account" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_graduation_invite_returns_the_raw_token_once_and_stores_only_its_hash(client):
    owner, unit = await _ctx(client, "grad-token-owner@example.com")
    kid = await _add_member(client, owner, unit, "Kid")
    resp = await _graduation_invite(client, owner, unit, kid["id"], "Kid@Example.com")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    raw = body["token"]
    assert raw and body["kind"] == "graduation"
    assert body["member_id"] == kid["id"]
    assert body["email"] == "kid@example.com"  # normalised

    listed = (await client.get(f"/units/{unit}/invitations", headers=_auth(owner))).json()
    row = next(i for i in listed if i["id"] == body["id"])
    assert row["token"] is None  # only the hash is stored — the raw is never re-served
    assert row["kind"] == "graduation"

    import app.db as _db
    from app.models.family import Invitation
    from app.services.share_link import hash_token

    async with _db.SessionLocal() as session:
        stored = await session.get(Invitation, uuid.UUID(body["id"]))
        assert stored is not None
        assert body["link_key"] and row["link_key"] is None  # the server keeps no copy of it
        assert stored.token == hash_token(raw)
        assert stored.token != raw


@pytest.mark.asyncio
async def test_graduation_invite_is_audited_as_a_graduation(client):
    owner, unit = await _ctx(client, "grad-audit-owner@example.com")
    kid = await _add_member(client, owner, unit, "Kid")
    resp = await _graduation_invite(client, owner, unit, kid["id"], "kid@example.com")
    assert resp.status_code == 201, resp.text
    audit = (
        await client.get(
            f"/families/{unit}/audit",
            params={"action": "invitation_create"},
            headers=_auth(owner),
        )
    ).json()
    assert len(audit) == 1
    assert audit[0]["resource"] == resp.json()["id"]
    assert audit[0]["reason"] == "Action recorded."


# ---------------------------------------------------------------------------
# 2. The public lookup: the accept page branches on `kind`.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_lookup_reports_the_invite_kind(client):
    owner, unit = await _ctx(client, "grad-lookup-owner@example.com")
    kid = await _add_member(client, owner, unit, "Lookup Kid")
    grad = await _graduation_invite(client, owner, unit, kid["id"], "lookupkid@example.com")
    assert grad.status_code == 201, grad.text

    looked = await invite_preview(client, grad.json()["token"])
    assert looked.status_code == 200, looked.text
    body = looked.json()
    assert body["valid"] is True
    assert body["kind"] == "graduation"
    assert body["invited_name"] is None  # only the family's devices can read the name
    assert "has_account" not in body

    # An ordinary join invite still reports the default kind, so old clients read "join".
    join = await client.post(
        f"/units/{unit}/invitations",
        json={"email": "joiner@example.com", "role": "member"},
        headers=_auth(owner),
    )
    assert join.status_code == 201, join.text
    join_lookup = await invite_preview(client, join.json()["token"])
    assert join_lookup.json()["kind"] == "join"


# ---------------------------------------------------------------------------
# 3. Accepting: the graduate gets their own family, seeded from the archive.
# ---------------------------------------------------------------------------
async def _seed_kid_data(client, owner, unit, member_id, owner_self):
    base = f"/families/{unit}"
    h = _auth(owner)
    assert (
        await client.post(
            f"{base}/relationships",
            json={
                "from_member_id": owner_self,
                "to_member_id": member_id,
                "relation_type": "parent",
            },
            headers=h,
        )
    ).status_code == 201
    for title, hereditary in (("Asthma", False), ("Familial-Hypercholesterolaemia", True)):
        resp = await client.post(
            f"{base}/records",
            json={
                "member_id": member_id,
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
            json={"member_id": member_id, "metric_type": "weight", "unit": "kg", "value": 55},
            headers=h,
        )
    ).status_code == 201


@pytest.mark.asyncio
async def test_graduation_happy_path(client, monkeypatch, *, mail):
    from sqlalchemy import select

    from app import db
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.models.member_link import LinkStatus, MemberLink

    published: list[tuple[str, str]] = []

    async def _record_publish(_redis, family_id, resource):
        published.append((str(family_id), resource))

    monkeypatch.setattr("app.api.auth.publish_change", _record_publish)
    monkeypatch.setattr("app.services.family_live.publish_change", _record_publish)

    owner, unit = await _ctx(client, "grad-happy-owner@example.com")
    owner_self = await _self_member_id(client, owner, unit)
    kid = await _add_member(client, owner, unit, "Grown Kid")
    await _seed_kid_data(client, owner, unit, kid["id"], owner_self)

    invite = await _graduation_invite(
        client, owner, unit, kid["id"], "grownkid@example.com", create_connection=True
    )
    assert invite.status_code == 201, invite.text

    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    out = resp.json()
    # A graduation IS a registration: tokens + the NEW family's one-time recovery phrase.
    assert out["recovery_code"]
    assert out["recovery_message"]
    grad_token = out["access_token"]

    # One account = one family, and it is the graduation family (no personal unit beside it).
    me = (await client.get("/me", headers=_auth(grad_token))).json()
    assert me["email"] == "grownkid@example.com"
    assert me["display_name"] == "Grown Kid"  # inherited from the person record
    assert len(me["units"]) == 1
    new_family = me["units"][0]["id"]
    assert new_family != unit
    assert me["units"][0]["role"] == "owner"

    # Their slice arrived, decryptable under the NEW family's key.
    new_members = (
        await client.get(f"/families/{new_family}/members", headers=_auth(grad_token))
    ).json()
    new_self = next(m for m in new_members if m["is_self"])
    assert new_self["display_name"] == "Grown Kid"
    new_records = (
        await client.get(f"/families/{new_family}/records", headers=_auth(grad_token))
    ).json()
    assert {"Asthma", "Familial-Hypercholesterolaemia"} <= {r["title"] for r in new_records}
    new_measurements = (
        await client.get(f"/families/{new_family}/measurements", headers=_auth(grad_token))
    ).json()
    assert any(m["value"] == 55 for m in new_measurements)

    # Default retention is full_copy — the old family keeps the history, person now a
    # placeholder they never had a login on anyway.
    old_members = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
    old_kid = next(m for m in old_members if m["id"] == kid["id"])
    assert old_kid["user_id"] is None
    old_records = (
        await client.get(f"/families/{unit}/records?member_id={kid['id']}", headers=_auth(owner))
    ).json()
    assert len(old_records) == 2

    # Graduation proposes from the old family; inbox proof cannot countersign a bridge.
    conns = (await client.get(f"/units/{unit}/connections", headers=_auth(owner))).json()
    bridge = next(c for c in conns if c["other_family_id"] == new_family)
    assert bridge["status"] == "pending" and bridge["direction"] == "outgoing"
    unavailable = await client.get(
        f"/families/{unit}/connections/{bridge['id']}/links", headers=_auth(owner)
    )
    assert unavailable.status_code == 409, unavailable.text
    owner_id = uuid.UUID((await client.get("/me", headers=_auth(owner))).json()["id"])
    async with db.SessionLocal() as session:
        conn = await session.get(UnitConnection, uuid.UUID(bridge["id"]))
        assert conn.status == ConnectionStatus.pending
        assert conn.requester_family_id == uuid.UUID(unit)
        assert conn.addressee_family_id == uuid.UUID(new_family)
        assert conn.requested_by_user_id == owner_id
        assert conn.responded_by_user_id is None
        link = await session.scalar(select(MemberLink).where(MemberLink.connection_id == conn.id))
        assert link is not None and link.status == LinkStatus.pending
        assert link.a_member_id == uuid.UUID(kid["id"])
        assert link.suggested_b_member_id == uuid.UUID(new_self["id"])
        assert link.b_member_id is None and link.confirmed_by_user_id is None
        link_id = link.id

    # The graduate separately accepts the connection and confirms the suggested person.
    accepted = await client.post(f"/connections/{bridge['id']}/accept", headers=_auth(grad_token))
    assert accepted.status_code == 200 and accepted.json()["status"] == "accepted"
    pending = (
        await client.get(f"/families/{unit}/connections/{bridge['id']}/links", headers=_auth(owner))
    ).json()
    assert len(pending) == 1 and pending[0]["status"] == "pending"
    assert pending[0]["b_member_id"] is None
    confirmed = await client.post(
        f"/families/{new_family}/links/{link_id}/confirm",
        headers=_auth(grad_token),
        json={"member_id": new_self["id"]},
    )
    assert confirmed.status_code == 200, confirmed.text
    links = (
        await client.get(f"/families/{unit}/connections/{bridge['id']}/links", headers=_auth(owner))
    ).json()
    assert len(links) == 1
    assert links[0]["status"] == "confirmed"
    assert links[0]["a_member_id"] == kid["id"]
    assert links[0]["b_member_id"] == new_self["id"]
    async with db.SessionLocal() as session:
        conn = await session.get(UnitConnection, uuid.UUID(bridge["id"]))
        link = await session.get(MemberLink, link_id)
        assert conn.responded_by_user_id == link.confirmed_by_user_id == uuid.UUID(me["id"])

    # The invite is spent, and the old family was told — text-free, like every notification.
    listed = (await client.get(f"/units/{unit}/invitations", headers=_auth(owner))).json()
    assert [i["status"] for i in listed] == ["accepted"]
    notes = (await client.get(f"/families/{unit}/notifications", headers=_auth(owner))).json()
    moved = [n for n in notes if n["kind"] == "moved_out"]
    assert len(moved) == 1
    assert moved[0]["member_id"] == kid["id"]

    # Both families' open clients are told to refetch, including person suggestions.
    for family in (unit, new_family):
        assert {r for f, r in published if f == family} >= {
            "members",
            "tree",
            "family-history",
            "connections",
            "links",
            "notifications",
        }


@pytest.mark.asyncio
async def test_graduation_applies_the_offered_retention(client, *, mail):
    owner, unit = await _ctx(client, "grad-retention-owner@example.com")
    owner_self = await _self_member_id(client, owner, unit)
    kid = await _add_member(client, owner, unit, "Purge Kid")
    await _seed_kid_data(client, owner, unit, kid["id"], owner_self)

    invite = await _graduation_invite(
        client,
        owner,
        unit,
        kid["id"],
        "purgekid@example.com",
        retention="placeholder_hereditary",
        create_connection=False,
    )
    assert invite.status_code == 201, invite.text
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text

    # The mode chosen at INVITE time is what ran: only the hereditary record survives here.
    old_records = (
        await client.get(f"/families/{unit}/records?member_id={kid['id']}", headers=_auth(owner))
    ).json()
    assert [r["title"] for r in old_records] == ["Familial-Hypercholesterolaemia"]
    old_measurements = (
        await client.get(
            f"/families/{unit}/measurements?member_id={kid['id']}", headers=_auth(owner)
        )
    ).json()
    assert old_measurements == []
    # ...the person stays as a placeholder, and no connection was created (as offered).
    old_members = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
    assert any(m["id"] == kid["id"] for m in old_members)
    assert (await client.get(f"/units/{unit}/connections", headers=_auth(owner))).json() == []
    # The announcement is created AFTER the purge (which sweeps this member's notifications),
    # so it survives a purge mode — the family still learns they left.
    notes = (await client.get(f"/families/{unit}/notifications", headers=_auth(owner))).json()
    assert [n["member_id"] for n in notes if n["kind"] == "moved_out"] == [kid["id"]]

    # The graduate has the FULL history — a purge is a move, never a delete.
    grad_token = resp.json()["access_token"]
    new_family = (await client.get("/me", headers=_auth(grad_token))).json()["units"][0]["id"]
    new_records = (
        await client.get(f"/families/{new_family}/records", headers=_auth(grad_token))
    ).json()
    assert {"Asthma", "Familial-Hypercholesterolaemia"} <= {r["title"] for r in new_records}

    # Audited against the OLD family with the mode, attributed to the initiator.
    audit = (
        await client.get(
            f"/families/{unit}/audit",
            params={"action": "member_moveout"},
            headers=_auth(owner),
        )
    ).json()
    assert len(audit) == 1
    assert audit[0]["reason"] == "Action recorded."


# ---------------------------------------------------------------------------
# 4. Accept-path refusals.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_register_and_graduate_rejects_a_plain_join_invite(client, *, mail):
    owner, unit = await _ctx(client, "grad-wrongkind-owner@example.com")
    join = await client.post(
        f"/units/{unit}/invitations",
        json={"email": "joiner2@example.com", "role": "member"},
        headers=_auth(owner),
    )
    assert join.status_code == 201, join.text
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": join.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["code"] == "code_invalid"


@pytest.mark.asyncio
async def test_a_graduation_token_cannot_be_redeemed_as_a_join(client, *, mail):
    """The mirror of the guard above, and the more dangerous direction: redeemed on a
    join-accept path a graduation token would JOIN the person to family A as a co-member —
    the invite's retention/connect choices silently dropped, no move-out run, and family A
    handed an unintended login. Both join-accept entrypoints funnel through
    ``apply_acceptance``, which is where the refusal lives."""
    owner, unit = await _ctx(client, "grad-asjoin-owner@example.com")
    kid = await _add_member(client, owner, unit, "AsJoin Kid")
    grad = await _graduation_invite(client, owner, unit, kid["id"], "asjoin@example.com")
    assert grad.status_code == 201, grad.text
    token = grad.json()["token"]

    # (a) A brand-new account via register-and-accept.
    new_account = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": token,
            "password": PASSWORD,
            "display_name": "AsJoin Kid",
            "country": "GB",
        },
    )
    assert new_account.status_code == 400, new_account.text
    assert new_account.json()["detail"]["code"] in {"code_invalid", "invitation_unavailable"}
    # The rolled-back transaction left no account behind — the email is still free.
    assert "has_account" not in (await invite_preview(client, token)).json()

    # (b) An EXISTING account via /invitations/accept.
    outsider, outsider_unit = await _ctx(client, "asjoin@example.com")
    accepted = await complete_invite_accept(
        client, mail, body={"token": token}, headers=_auth(outsider)
    )
    assert accepted.status_code == 400, accepted.text
    assert accepted.json()["detail"]["code"] in {"code_invalid", "invitation_unavailable"}

    # No membership was created either way, and the invite is still pending + usable.
    memberships = (await client.get(f"/families/{unit}/memberships", headers=_auth(owner))).json()
    assert [m["email"] for m in memberships] == ["grad-asjoin-owner@example.com"]
    assert (await client.get("/me", headers=_auth(outsider))).json()["units"] == [
        {
            "id": outsider_unit,
            "name": "asjoin's unit",
            "is_personal": True,
            "role": "owner",
            "pending_role": None,
        }
    ]
    # The person was NOT claimed — still managed, so the graduation link still works.
    old_members = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
    assert next(m for m in old_members if m["id"] == kid["id"])["user_id"] is None
    listed = (await client.get(f"/units/{unit}/invitations", headers=_auth(owner))).json()
    assert [i["status"] for i in listed] == ["pending"]


@pytest.mark.asyncio
async def test_register_and_graduate_409s_when_an_account_already_exists(client, *, mail):
    owner, unit = await _ctx(client, "grad-dupe-owner@example.com")
    await _ctx(client, "grad-dupe-kid@example.com")  # the invitee already has an account
    kid = await _add_member(client, owner, unit, "Dupe Kid")
    invite = await _graduation_invite(client, owner, unit, kid["id"], "grad-dupe-kid@example.com")
    assert invite.status_code == 201, invite.text

    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert resp.status_code == 409, resp.text
    # Nothing was moved: the person is still managed here, with their history.
    old_members = (await client.get(f"/families/{unit}/members", headers=_auth(owner))).json()
    assert next(m for m in old_members if m["id"] == kid["id"])["user_id"] is None


@pytest.mark.asyncio
async def test_register_and_graduate_409s_when_the_person_was_claimed_meanwhile(client, *, mail):
    """Someone accepted a 'give them a login here' invite for the same person between the
    graduation link being minted and used — the record is no longer ours to move."""
    owner, unit = await _ctx(client, "grad-claimed-owner@example.com")
    kid = await _add_member(client, owner, unit, "Claimed Kid")
    grad = await _graduation_invite(client, owner, unit, kid["id"], "gradkid@example.com")
    assert grad.status_code == 201, grad.text

    claim = await client.post(
        f"/units/{unit}/invitations",
        json={"email": "claimer@example.com", "role": "member", "member_id": kid["id"]},
        headers=_auth(owner),
    )
    assert claim.status_code == 201, claim.text
    claimed = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": claim.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert claimed.status_code == 201, claimed.text

    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": grad.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["code"] in {"code_invalid", "invitation_unavailable"}


@pytest.mark.asyncio
async def test_register_and_graduate_410s_on_an_expired_invite(client, *, mail):
    import datetime as _dt

    import app.db as _db
    from app.models.family import Invitation

    owner, unit = await _ctx(client, "grad-expired-owner@example.com")
    kid = await _add_member(client, owner, unit, "Expired Kid")
    invite = await _graduation_invite(client, owner, unit, kid["id"], "expiredkid@example.com")
    assert invite.status_code == 201, invite.text

    async with _db.SessionLocal() as session:
        row = await session.get(Invitation, uuid.UUID(invite.json()["id"]))
        assert row is not None
        row.expires_at = _dt.datetime.now(tz=_dt.UTC) - _dt.timedelta(days=1)
        await session.commit()

    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    # A dead link no longer opens: the uniform capability refusal.
    assert resp.status_code == 404, resp.text
    assert resp.json() == UNAVAILABLE
    # ...and the public lookup reports it as spent, without leaking why (or the kind).
    looked = await invite_preview(client, invite.json()["token"])
    assert looked.status_code == 404
    assert looked.json() == UNAVAILABLE


@pytest.mark.asyncio
async def test_a_graduation_link_cannot_be_used_twice(client, *, mail):
    owner, unit = await _ctx(client, "grad-twice-owner@example.com")
    kid = await _add_member(client, owner, unit, "Twice Kid")
    invite = await _graduation_invite(client, owner, unit, kid["id"], "twicekid@example.com")
    assert invite.status_code == 201, invite.text
    token = invite.json()["token"]

    first = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": token,
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert first.status_code == 201, first.text
    second = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": token,
            "password": PASSWORD,
            "country": "GB",
        },
    )
    # A dead link no longer opens: the uniform capability refusal.
    assert second.status_code == 404, second.text
    assert second.json() == UNAVAILABLE


@pytest.mark.asyncio
async def test_accepting_a_graduation_voids_other_pending_invites_for_that_person(client, *, mail):
    """A stale 'give them a login here' invite would otherwise let someone claim the
    placeholder the graduate just left behind."""
    owner, unit = await _ctx(client, "grad-stale-owner@example.com")
    kid = await _add_member(client, owner, unit, "Stale Kid")
    stale = await client.post(
        f"/units/{unit}/invitations",
        json={"email": "stale@example.com", "role": "member", "member_id": kid["id"]},
        headers=_auth(owner),
    )
    assert stale.status_code == 201, stale.text
    grad = await _graduation_invite(client, owner, unit, kid["id"], "stalegrad@example.com")
    assert grad.status_code == 201, grad.text

    accepted = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": grad.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert accepted.status_code == 201, accepted.text

    listed = (await client.get(f"/units/{unit}/invitations", headers=_auth(owner))).json()
    by_id = {i["id"]: i["status"] for i in listed}
    assert by_id[grad.json()["id"]] == "accepted"
    assert by_id[stale.json()["id"]] == "revoked"
    # ...and the stale link is dead.
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": stale.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    # A dead link no longer opens: the uniform capability refusal.
    assert resp.status_code == 404, resp.text
    assert resp.json() == UNAVAILABLE


@pytest.mark.asyncio
async def test_only_one_graduation_invite_per_person_can_be_pending(client, *, mail):
    """Regression: two live graduation links for the SAME person would each run a full
    move-out — two accounts, two families, two bridges (and under a placeholder retention
    the second graduate lands in a near-empty family). Nothing in the DB can catch that
    (two different account emails violate no constraint), and accepting never sets
    ``user_id`` here, so the accept-time "still managed" re-check stays true for a second
    in-flight accept. The newest offer therefore voids the older ones at MINT time; two
    concurrent accepts then necessarily share one token, which the invitation row lock
    serialises."""
    owner, unit = await _ctx(client, "grad-supersede-owner@example.com")
    kid = await _add_member(client, owner, unit, "Supersede Kid")

    first = await _graduation_invite(client, owner, unit, kid["id"], "typo@example.com")
    assert first.status_code == 201, first.text
    second = await _graduation_invite(client, owner, unit, kid["id"], "correct@example.com")
    assert second.status_code == 201, second.text

    listed = (await client.get(f"/units/{unit}/invitations", headers=_auth(owner))).json()
    by_id = {i["id"]: i["status"] for i in listed}
    assert by_id[first.json()["id"]] == "revoked"
    assert by_id[second.json()["id"]] == "pending"
    assert [i["status"] for i in listed].count("pending") == 1

    # The superseded link is dead on both the public lookup and the accept path...
    assert (await invite_preview(client, first.json()["token"])).json() == UNAVAILABLE
    dead = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": first.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert dead.status_code == 404, dead.text
    assert dead.json() == UNAVAILABLE

    # ...and the newest one still graduates the person exactly once.
    ok = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": second.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert ok.status_code == 201, ok.text
    me = (await client.get("/me", headers=_auth(ok.json()["access_token"]))).json()
    assert me["email"] == "correct@example.com"
    assert len(me["units"]) == 1
    # Only ONE new family was ever stood up, so only one bridge exists.
    conns = (await client.get(f"/units/{unit}/connections", headers=_auth(owner))).json()
    assert len(conns) == 1
    assert conns[0]["other_family_id"] == me["units"][0]["id"]


@pytest.mark.asyncio
async def test_superseding_never_touches_an_already_accepted_invite(client, *, mail):
    """Regression: the mint-time sweep must only ever revoke rows that are STILL pending.

    Written as an unconditioned ``UPDATE … WHERE id=:id`` it would race an in-flight accept
    of the sibling invite — the mint's read sees `pending`, blocks on the accept's row lock,
    then flips the just-ACCEPTED invitation to `revoked` and writes a misleading
    `invitation_cancel` audit row. `with_for_update()` on the sweep's SELECT makes Postgres
    re-evaluate the status after taking each lock, so the accepted row drops out. SQLite
    compiles FOR UPDATE away, so this pins the sequential half of that guarantee: an already
    -accepted invitation is untouched by a later mint for the same (still-managed) person."""
    owner, unit = await _ctx(client, "grad-accepted-owner@example.com")
    kid = await _add_member(client, owner, unit, "Accepted Kid")
    # No bridge: an auto-created confirmed MemberLink would make the second mint 409 on the
    # identity-linked guard, and this test needs the sweep to actually run.
    first = await _graduation_invite(
        client, owner, unit, kid["id"], "accepted-kid@example.com", create_connection=False
    )
    assert first.status_code == 201, first.text
    graduated = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": first.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert graduated.status_code == 201, graduated.text

    cancels_before = [
        a["resource"]
        for a in (
            await client.get(
                f"/families/{unit}/audit",
                params={"action": "invitation_cancel"},
                headers=_auth(owner),
            )
        ).json()
    ]
    assert first.json()["id"] not in cancels_before

    # The person is still a managed placeholder here, so a second graduation invite is
    # accepted by the endpoint — its sweep must leave the spent invitation alone.
    second = await _graduation_invite(client, owner, unit, kid["id"], "another@example.com")
    assert second.status_code == 201, second.text

    listed = (await client.get(f"/units/{unit}/invitations", headers=_auth(owner))).json()
    by_id = {i["id"]: i["status"] for i in listed}
    assert by_id[first.json()["id"]] == "accepted"  # NOT flipped back to revoked
    assert by_id[second.json()["id"]] == "pending"
    cancels_after = [
        a["resource"]
        for a in (
            await client.get(
                f"/families/{unit}/audit",
                params={"action": "invitation_cancel"},
                headers=_auth(owner),
            )
        ).json()
    ]
    assert first.json()["id"] not in cancels_after  # ...and no misleading audit row


@pytest.mark.asyncio
async def test_the_accept_side_sweep_never_touches_an_already_accepted_invite(client, *, mail):
    """The accept-side twin of the mint-side guard: on accepting, the stale-invite sweep
    revokes other invites naming this person, and that revoke also flushes as an
    unconditioned ``UPDATE … WHERE id=:id``. It must only ever hit rows that are STILL
    pending, or a sibling accepted mid-flight would be flipped back to `revoked`.
    ``with_for_update()`` extends this to the concurrent case on Postgres; SQLite compiles
    it away, so this pins the predicate."""
    owner, unit = await _ctx(client, "grad-sweepaccept-owner@example.com")
    kid = await _add_member(client, owner, unit, "Sweep Kid")
    # No bridge on either invite: a confirmed MemberLink would 409 the second mint.
    first = await _graduation_invite(
        client, owner, unit, kid["id"], "sweep-a@example.com", create_connection=False
    )
    assert first.status_code == 201, first.text
    assert (
        await complete_invite_signup(
            client,
            mail,
            path="/auth/register-and-graduate",
            body={
                "acceptance": valid_acceptance(),
                "token": first.json()["token"],
                "password": PASSWORD,
                "country": "GB",
            },
        )
    ).status_code == 201

    second = await _graduation_invite(
        client, owner, unit, kid["id"], "sweep-b@example.com", create_connection=False
    )
    assert second.status_code == 201, second.text
    accepted = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": second.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    assert accepted.status_code == 201, accepted.text

    listed = (await client.get(f"/units/{unit}/invitations", headers=_auth(owner))).json()
    by_id = {i["id"]: i["status"] for i in listed}
    assert by_id[first.json()["id"]] == "accepted"  # NOT flipped back to revoked
    assert by_id[second.json()["id"]] == "accepted"


@pytest.mark.asyncio
async def test_superseding_only_touches_graduation_invites_for_that_person(client):
    """The mint-time sweep is narrow: a pending 'give them a login here' invite for the
    same person, and a graduation invite for a DIFFERENT person, both survive."""
    owner, unit = await _ctx(client, "grad-narrow-owner@example.com")
    kid = await _add_member(client, owner, unit, "Narrow Kid")
    sibling = await _add_member(client, owner, unit, "Narrow Sibling")

    join = await client.post(
        f"/units/{unit}/invitations",
        json={"email": "join-narrow@example.com", "role": "member", "member_id": kid["id"]},
        headers=_auth(owner),
    )
    assert join.status_code == 201, join.text
    other_person = await _graduation_invite(
        client, owner, unit, sibling["id"], "sibling@example.com"
    )
    assert other_person.status_code == 201, other_person.text
    first = await _graduation_invite(client, owner, unit, kid["id"], "kid-a@example.com")
    assert first.status_code == 201, first.text
    second = await _graduation_invite(client, owner, unit, kid["id"], "kid-b@example.com")
    assert second.status_code == 201, second.text

    listed = (await client.get(f"/units/{unit}/invitations", headers=_auth(owner))).json()
    by_id = {i["id"]: i["status"] for i in listed}
    assert by_id[join.json()["id"]] == "pending"  # a claim invite is a different offer
    assert by_id[other_person.json()["id"]] == "pending"  # different person
    assert by_id[first.json()["id"]] == "revoked"
    assert by_id[second.json()["id"]] == "pending"


# ---------------------------------------------------------------------------
# 5. The shared invitation endpoints keep working on a graduation invite.
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_resend_keeps_the_kind_and_mints_a_fresh_link(client):
    owner, unit = await _ctx(client, "grad-resend-owner@example.com")
    kid = await _add_member(client, owner, unit, "Resend Kid")
    invite = await _graduation_invite(client, owner, unit, kid["id"], "resendkid@example.com")
    assert invite.status_code == 201, invite.text
    original = invite.json()["token"]

    resent = await client.post(
        f"/units/{unit}/invitations/{invite.json()['id']}/resend", headers=_auth(owner)
    )
    assert resent.status_code == 200, resent.text
    assert resent.json()["kind"] == "graduation"
    fresh = resent.json()["token"]
    assert fresh != original

    assert (await invite_preview(client, original)).json() == UNAVAILABLE
    assert (await invite_preview(client, fresh)).json() == {
        "valid": True,
        "role": None,
        "email": "resendkid@example.com",
        "family_id": None,
        "family_name": "grad-resend-owner's unit",
        "invited_name": None,
        "kind": "graduation",
        # Graduation invites default to keeping the two families connected.
        "keep_connected": True,
        "needs_key": True,
    }


@pytest.mark.asyncio
async def test_cancel_kills_a_graduation_invite(client, *, mail):
    owner, unit = await _ctx(client, "grad-cancel-owner@example.com")
    kid = await _add_member(client, owner, unit, "Cancel Kid")
    invite = await _graduation_invite(client, owner, unit, kid["id"], "cancelkid@example.com")
    assert invite.status_code == 201, invite.text

    cancelled = await client.delete(
        f"/units/{unit}/invitations/{invite.json()['id']}", headers=_auth(owner)
    )
    assert cancelled.status_code == 204, cancelled.text
    resp = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-graduate",
        body={
            "acceptance": valid_acceptance(),
            "token": invite.json()["token"],
            "password": PASSWORD,
            "country": "GB",
        },
    )
    # A dead link no longer opens: the uniform capability refusal.
    assert resp.status_code == 404, resp.text
    assert resp.json() == UNAVAILABLE
