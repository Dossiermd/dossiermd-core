"""Family production audit (2026-09-23) — the contract foundation.

Every DTO field this remediation adds lands once, with a safe default, so no client or
constructor breaks while the feature tasks wire them. The keystone: a person's
journal belongs to the login that was first linked to them (``journal_author_user_id``), and
detaching that login must never hand the diary to caregivers — so the author is sticky, is
not a foreign key (account deletion can't SET NULL it) and never leaves the server; clients
see only ``journal_sealed``.
"""

from __future__ import annotations

import datetime
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import update

import app.db as db
from app.models.family import FamilyMember
from app.schemas import (
    CaregiverMemberRow,
    ConnectedTreeResponse,
    FamilyHistoryEntry,
    FamilyMemberCreate,
    HereditaryRiskItem,
    InvitationLookup,
    InvitationOut,
    NewMemberRelationship,
)
from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_journal_author_is_stamped_on_first_link_and_never_cleared():
    u1, u2, u3, u4 = uuid4(), uuid4(), uuid4(), uuid4()
    m = FamilyMember(family_id=uuid4(), display_name="x", user_id=u1)
    assert m.journal_author_user_id == u1
    assert m.journal_sealed is False

    # Detaching the login (removal, move-out, account deletion) keeps the author: sealed.
    m.user_id = None
    assert m.journal_author_user_id == u1
    assert m.journal_sealed is True

    # A different login linked later never becomes the author.
    m.user_id = u2
    assert m.journal_author_user_id == u1
    assert m.journal_sealed is True

    # The author coming back reopens it.
    m.user_id = u1
    assert m.journal_sealed is False

    never_claimed = FamilyMember(family_id=uuid4(), display_name="y")
    assert never_claimed.journal_author_user_id is None
    assert never_claimed.journal_sealed is False

    # An author set explicitly first (claim_journal_for) is never overwritten by the link.
    explicit = FamilyMember(family_id=uuid4(), display_name="z")
    explicit.journal_author_user_id = u3
    explicit.user_id = u4
    assert explicit.journal_author_user_id == u3


def test_journal_author_is_not_a_foreign_key():
    column = FamilyMember.__table__.c.journal_author_user_id
    assert not column.foreign_keys
    assert column.nullable is True


async def test_members_list_carries_journal_sealed_but_never_the_author(client):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": "sealed-contract@example.com",
            "password": "correct horse battery staple",
            "display_name": "Sealed",
            "family_name": "Sealed unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    assert members.status_code == 200, members.text
    rows = members.json()
    assert rows
    for row in rows:
        assert row["journal_sealed"] is False
        assert "journal_author_user_id" not in row
    assert "journal_author_user_id" not in members.text

    # A person whose journal author is no longer linked reads as sealed — derived from the
    # model, while the author's id itself still never leaves the server.
    added = await client.post(
        f"/families/{unit_id}/members", json={"display_name": "Departed"}, headers=_auth(token)
    )
    assert added.status_code == 201, added.text
    departed_author = uuid4()
    async with db.SessionLocal() as session:
        await session.execute(
            update(FamilyMember)
            .where(FamilyMember.id == UUID(added.json()["id"]))
            .values(journal_author_user_id=departed_author)
        )
        await session.commit()
    members = await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    sealed = {row["display_name"]: row["journal_sealed"] for row in members.json()}
    assert sealed["Departed"] is True
    assert sealed["Sealed"] is False
    assert "journal_author_user_id" not in members.text
    assert str(departed_author) not in members.text


def test_new_contract_fields_have_safe_defaults():
    rel = NewMemberRelationship(other_member_id=uuid4(), relation_type="parent")
    assert rel.new_is_parent is True
    assert rel.link_shared_parents is True
    assert rel.half is False
    assert rel.biological is True

    assert FamilyMemberCreate(display_name="x").relationship is None

    now = datetime.datetime.now(datetime.UTC)
    invitation = {
        "id": uuid4(),
        "family_id": uuid4(),
        "email": "invitee@example.com",
        "role": "member",
        "status": "pending",
        "member_id": None,
        "created_at": now,
        "expires_at": now,
    }
    assert InvitationOut(**invitation).email_delivery is None
    assert InvitationOut(**invitation, email_delivery="sent").email_delivery == "sent"
    with pytest.raises(ValidationError):
        InvitationOut(**invitation, email_delivery="delivered")

    assert InvitationLookup(valid=False).keep_connected is False

    row = CaregiverMemberRow(member_id=uuid4(), member_name="x")
    assert row.labs_recent == 0
    assert row.appointments_tracked == 0

    tree = ConnectedTreeResponse(root_logical_id=uuid4(), units=[], nodes=[], edges=[])
    assert tree.truncated is False

    entry = FamilyHistoryEntry(
        shared_id=uuid4(),
        owner_family_id=uuid4(),
        owner_family_name=None,
        source_member_id=uuid4(),
        source_member_name=None,
        degree=None,
        record_type="condition",
        title="x",
        body=None,
        occurred_on=None,
        inheritance_pattern=None,
        shared_at="2026-01-01",
    )
    assert entry.relatedness_known is False
    assert entry.occurred_on_approximate is False

    assert HereditaryRiskItem(title="x", relative_id=uuid4()).occurred_on_approximate is False
