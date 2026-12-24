"""A family that holds its own keys seals its people's names. Every page that shows or searches a
name must open them with the key the request carries, or the person reads as blank."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app import db
from app.models.family import FamilyMember
from app.models.integration import Integration
from tests.report_review_cases import enforced_mode  # noqa: F401
from tests.test_tno_outward_reports import Keyed, _member

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode")]


async def _robin(keyed: Keyed) -> str:
    added = await keyed.post(f"/families/{keyed.fid}/members", {"display_name": "Robin Marsh"})
    assert added.status_code == 201, added.text
    async with db.SessionLocal() as session:
        stored = await session.scalar(
            select(FamilyMember.display_name).where(
                FamilyMember.id == uuid.UUID(added.json()["id"])
            )
        )
    assert stored == ""  # sealed at rest, or these tests would prove nothing
    return added.json()["id"]


async def _connected(client) -> tuple[Keyed, Keyed, str, str]:
    amy, _ = await _member(client, "names-amy")
    bob, bob_self = await _member(client, "names-bob")
    asked = await amy.post(f"/units/{amy.fid}/connections", {"target_family_id": str(bob.fid)})
    assert asked.status_code == 201, asked.text
    connection = asked.json()["id"]
    assert (await bob.post(f"/connections/{connection}/accept")).status_code == 200
    return amy, bob, bob_self, connection


async def test_caregiver_overview_and_search_name_the_person(client):
    keyed, _ = await _member(client, "names-overview")
    robin = await _robin(keyed)
    record = await keyed.post(
        f"/families/{keyed.fid}/records",
        {"member_id": robin, "record_type": "condition", "title": "Migraine"},
    )
    assert record.status_code == 201, record.text

    overview = await keyed.get(f"/families/{keyed.fid}/caregiver/overview")
    assert overview.status_code == 200, overview.text
    assert robin in {
        m["member_id"] for m in overview.json()["members"] if m["member_name"] == "Robin Marsh"
    }

    async def hits(q: str) -> list[dict]:
        found = await client.get(
            f"/families/{keyed.fid}/search",
            params={"q": q},
            headers=keyed.headers("GET", f"/families/{keyed.fid}/search"),
        )
        assert found.status_code == 200, found.text
        return found.json()["hits"]

    [person] = [h for h in await hits("robin") if h["kind"] == "member"]
    assert (person["id"], person["title"]) == (robin, "Robin Marsh")
    [condition] = [h for h in await hits("migraine") if h["kind"] == "record"]
    assert condition["subtitle"].endswith("Robin Marsh")


async def test_integrations_name_the_person(client):
    keyed, _ = await _member(client, "names-integrations")
    robin = await _robin(keyed)
    async with db.SessionLocal() as session:
        session.add(
            Integration(
                family_id=keyed.fid,
                member_id=uuid.UUID(robin),
                provider="oura",
                region="eu",
                status="connected",
                credentials_ciphertext=b"unread",
            )
        )
        await session.commit()
    [listed] = (await keyed.get(f"/families/{keyed.fid}/integrations")).json()
    assert listed["member_name"] == "Robin Marsh"


async def test_a_spoken_name_reaches_that_person(client):
    keyed, _ = await _member(client, "names-voice")
    robin = await _robin(keyed)
    heard = await keyed.post(
        f"/families/{keyed.fid}/voice-intent", {"text": "log Robin's temperature 38.2"}
    )
    assert heard.status_code == 200, heard.text
    assert (heard.json()["member_id"], heard.json()["member_name"]) == (robin, "Robin Marsh")


async def test_a_conversation_keeps_the_name_of_its_person(client):
    keyed, _ = await _member(client, "names-assistant")
    robin = await _robin(keyed)
    threads = f"/families/{keyed.fid}/assistant/threads"
    created = await keyed.post(threads, {"title": "Questions", "member_id": robin})
    assert created.status_code == 201, created.text
    one = f"{threads}/{created.json()['id']}"
    renamed = await client.patch(
        one, json={"title": "Renamed"}, headers=keyed.headers("PATCH", one)
    )
    [listed] = (await keyed.get(threads)).json()
    for answer in (created.json(), renamed.json(), listed, (await keyed.get(one)).json()):
        assert answer["member_name"] == "Robin Marsh"


async def test_emergency_access_names_the_person_to_their_own_family_only(client):
    amy, bob, _, connection = await _connected(client)
    robin = await _robin(amy)
    grants = f"/families/{amy.fid}/break-glass-grants"
    saved = await amy.post(
        grants, {"member_id": robin, "connection_id": connection, "delay_hours": 24}
    )
    assert saved.status_code == 201, saved.text
    [listed] = (await amy.get(grants)).json()
    assert saved.json()["member_name"] == listed["member_name"] == "Robin Marsh"

    [seen] = (await bob.get(f"/connections/{connection}/break-glass-grants")).json()
    assert seen["member_name"] is None  # not "", which the apps would show as a blank

    # Without the family's key the list still answers.
    bare = await client.get(grants, headers={"Authorization": f"Bearer {amy.access}"})
    assert bare.status_code == 200 and bare.json()[0]["member_name"] is None


async def test_a_link_shows_each_side_its_own_person(client):
    amy, bob, bob_self, connection = await _connected(client)
    robin = await _robin(amy)
    links = f"/connections/{connection}/links"
    proposed = await amy.post(links, {"member_id": robin})
    assert proposed.status_code == 201, proposed.text
    assert proposed.json()["a_member_name"] == "Robin Marsh"
    confirmed = await bob.post(f"/links/{proposed.json()['id']}/confirm", {"member_id": bob_self})
    assert confirmed.status_code == 200, confirmed.text

    [mine] = (await amy.get(links)).json()
    [theirs] = (await bob.get(links)).json()
    # The other family's name stays sealed to its own devices.
    assert (mine["a_member_name"], mine["b_member_name"]) == ("Robin Marsh", "")
    assert (theirs["a_member_name"], theirs["b_member_name"]) == ("", "Alice Patient")
