"""Fictional session/private-regimen fixtures shared by functional and PG tests."""

import datetime
import uuid
from dataclasses import dataclass

from sqlalchemy import select, update

import app.db as db
from app.models.family import FamilyMember, Membership, Role
from app.models.supplement import Supplement
from tests.test_search import _auth, _ctx


@dataclass
class PrivateSearchCase:
    token: str
    other_token: str
    family: str
    member: str
    other_member: str
    public_id: str
    own_id: str
    other_id: str
    user_id: uuid.UUID

    async def search(self, client, *, token=None, include=False, q="Zinnia sentinel"):
        return await client.get(
            f"/families/{self.family}/search",
            headers=_auth(token or self.token),
            params={"q": q, "include_own_private_regimen": str(include).lower()},
        )


async def make_private_search_case(client, *, role="owner", self_link=True, kind="medication"):
    suffix = uuid.uuid4().hex
    token, family, member = await _ctx(client, f"s05-{suffix}@example.com")
    other_token, _, _ = await _ctx(client, f"s05-other-{suffix}@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    other_user = uuid.UUID((await client.get("/me", headers=_auth(other_token))).json()["id"])
    other_member = uuid.uuid4()
    async with db.SessionLocal() as session:
        session.add(Membership(family_id=uuid.UUID(family), user_id=other_user, role=Role.member))
        session.add(
            FamilyMember(
                id=other_member,
                family_id=uuid.UUID(family),
                user_id=other_user,
                display_name="Sam Rivera",
            )
        )
        await session.commit()
    ids = []
    for mid, name, private in [
        (member, "Zinnia sentinel public", False),
        (member, "Zinnia sentinel self", True),
        (str(other_member), "Zinnia sentinel other", True),
    ]:
        response = await client.post(
            f"/families/{family}/supplements",
            headers=_auth(token),
            json={
                "member_id": mid,
                "kind": kind,
                "name": name,
                "frequency": "daily",
                "started_on": "2026-09-07",
                "exclude_from_processing": private,
            },
        )
        assert response.status_code == 201, response.text
        ids.append(response.json()["id"])
    async with db.SessionLocal() as session:
        # Fixed instants also normalize SQLite's seconds-only server default for
        # keyset comparison against SQLAlchemy's fractional-second datetime binds.
        await session.execute(
            update(Supplement)
            .where(Supplement.id.in_([uuid.UUID(item_id) for item_id in ids]))
            .values(created_at=datetime.datetime(2026, 9, 7, tzinfo=datetime.UTC))
        )
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == uuid.UUID(family), Membership.user_id == user_id
            )
        )
        membership.role = Role(role)
        if not self_link:
            await session.execute(
                update(FamilyMember)
                .where(FamilyMember.id == uuid.UUID(member))
                .values(user_id=None)
            )
        await session.commit()
    return PrivateSearchCase(token, other_token, family, member, str(other_member), *ids, user_id)


async def add_search_reminder_controls(client, case):
    """A named public linked reminder and an unrelated event that must remain searchable."""
    response = await client.patch(
        f"/families/{case.family}/supplements/{case.public_id}",
        headers=_auth(case.token),
        json={"reminder_times": ["08:00"]},
    )
    assert response.status_code == 200, response.text
    response = await client.get(f"/families/{case.family}/events", headers=_auth(case.token))
    assert response.status_code == 200, response.text
    reminder = next(event for event in response.json() if event["supplement_id"] == case.public_id)
    assert reminder["title"] == "Take Zinnia sentinel public"
    response = await client.post(
        f"/families/{case.family}/events",
        headers=_auth(case.token),
        json={
            "member_id": case.member,
            "event_type": "appointment",
            "title": "Zinnia sentinel appointment",
            "scheduled_for": "2026-10-21",
        },
    )
    assert response.status_code == 201, response.text
    return reminder["id"], response.json()["id"]


# The dose must be a number no other field can contain: "7.5" matched timestamps such as
# "...:57.512" in report JSON and failed the privacy check about once in a hundred runs.
PRIVATE_SENTINELS = ("Zinnia private name", "7.4813", "Zinnia private reason")


async def make_egress_case(client, *, kind="medication", role="owner"):
    """Warm an authorized named self search before exercising an outward boundary."""
    case = await make_private_search_case(client, kind=kind, role=role)
    for item_id in (case.public_id, case.own_id):
        changes = {"reminder_times": ["08:00"]}
        if item_id == case.own_id:
            changes.update(
                name=PRIVATE_SENTINELS[0], dose=7.4813, dose_unit="mg", notes=PRIVATE_SENTINELS[2]
            )
        response = await client.patch(
            f"/families/{case.family}/supplements/{item_id}",
            headers=_auth(case.token),
            json=changes,
        )
        assert response.status_code == 200, response.text
    named = await case.search(client, include=True, q="Zinnia")
    assert named.status_code == 200, named.text
    assert PRIVATE_SENTINELS[0] in named.text
    return case


def assert_private_absent(text):
    for sentinel in PRIVATE_SENTINELS:
        assert sentinel.casefold() not in text.casefold()


def forbid_private_decrypt(monkeypatch, case):
    """Record attempts even if a builder catches a decrypt error and emits a fallback."""
    from app.security.envelope import FamilyCipher

    original = FamilyCipher.decrypt
    forbidden = {f"supplement:{item_id}".encode() for item_id in (case.own_id, case.other_id)}
    attempts = []

    def decrypt(self, blob, *, context=b"", **options):
        from tests.policy_assertions import row_of

        if row_of(context) in forbidden:
            attempts.append(context)
            raise AssertionError("private regimen reached outward decryption")
        return original(self, blob, context=context, **options)

    monkeypatch.setattr(FamilyCipher, "decrypt", decrypt)
    return attempts
