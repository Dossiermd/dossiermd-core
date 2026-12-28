"""A family that holds its own keys seals its people's names. Every page that shows or searches a
name must open them with the key the request carries, or the person reads as blank."""

from __future__ import annotations

import datetime
import time
import uuid

import pytest
from sqlalchemy import func, select

from app import db
from app.models.audit import AuditAction, AuditLog
from app.models.family import FamilyMember
from app.models.integration import Integration
from app.security.boundary import open_public_family_cipher
from app.security.grant_context import EPOCH_STORE
from app.security.vault_grant import seal_vault_grant
from tests.report_review_cases import enforced_mode  # noqa: F401
from tests.test_tno_opaque_auth import _opaque_login_helper, _opaque_register_helper
from tests.test_tno_outward_reports import PASSWORD, Keyed, _bundle, _member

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


async def _first_visit(client, prefix: str) -> tuple[Keyed, str]:
    """A new login before any request has opened the family's key."""
    email = f"{prefix}-{uuid.uuid4().hex[:6]}@example.com"
    reg = await _opaque_register_helper(client, email=email, password=PASSWORD)
    code, out, _ = await _opaque_login_helper(client, email=email, password=PASSWORD)
    assert code == 200, out
    keyed = Keyed(client, reg, out["access_token"])
    async with db.SessionLocal() as session:
        own = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == uuid.UUID(str(keyed.fid)))
        )
    return keyed, str(own)


def _usual_headers(keyed: Keyed, method: str, path: str) -> dict[str, str]:
    """What a device sends until the server asks for more: no key for names sealed one way."""
    bundle = _bundle(keyed.reg)
    bundle.priv_vault_seed = bundle.priv_vault_private_seed = None
    grant = seal_vault_grant(
        epoch=EPOCH_STORE.current_epoch(),
        bundle=bundle,
        bearer_token=keyed.access,
        method=method,
        path=path,
        timestamp=int(time.time()),
    )
    return {"Authorization": f"Bearer {keyed.access}", "X-Vault-Grant": grant}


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


async def _connected_service(keyed: Keyed, member_id: str) -> None:
    async with db.SessionLocal() as session:
        session.add(
            Integration(
                family_id=keyed.fid,
                member_id=uuid.UUID(member_id),
                provider="oura",
                region="eu",
                status="connected",
                credentials_ciphertext=b"unread",
            )
        )
        await session.commit()


async def _damage_name(member_id: str) -> None:
    async with db.SessionLocal() as session:
        member = await session.get_one(FamilyMember, uuid.UUID(member_id))
        sealed = member.display_name_ciphertext
        member.display_name_ciphertext = sealed[:-1] + bytes([sealed[-1] ^ 1])
        await session.commit()


async def test_integrations_name_the_person(client):
    keyed, _ = await _member(client, "names-integrations")
    robin = await _robin(keyed)
    await _connected_service(keyed, robin)
    [listed] = (await keyed.get(f"/families/{keyed.fid}/integrations")).json()
    assert listed["member_name"] == "Robin Marsh"


async def test_a_name_that_cannot_be_opened_costs_only_that_name(client):
    keyed, own = await _member(client, "names-damaged")
    robin = await _robin(keyed)
    await _connected_service(keyed, robin)
    await _connected_service(keyed, own)
    await _damage_name(robin)
    listed = await keyed.get(f"/families/{keyed.fid}/integrations")
    assert listed.status_code == 200, listed.text
    assert {i["member_id"]: i["member_name"] for i in listed.json()} == {
        robin: None,
        own: "Alice Patient",
    }


async def test_a_name_from_sign_up_asks_the_device_for_the_key_that_opens_it(client):
    """The first name is sealed one way at sign-up. A usual request carries no key for that, and
    the refusal is what makes the device send it."""
    keyed, own = await _first_visit(client, "names-first")
    await _connected_service(keyed, own)
    path = f"/families/{keyed.fid}/integrations"
    asked = await client.get(path, headers=_usual_headers(keyed, "GET", path))
    assert (asked.status_code, asked.json()["detail"]["code"]) == (428, "vault_pending_batches")
    [listed] = (await keyed.get(path)).json()
    assert listed["member_name"] == "Alice Patient"


async def test_the_overview_keeps_a_name_that_its_own_read_seals_again(client):
    """Reading the lab results folds the sign-up name under the family's key, which empties the
    stored column."""
    keyed, own = await _member(client, "names-fold")
    panel = await client.post(
        f"/families/{keyed.fid}/lab-panels",
        json={
            "member_id": own,
            "panel_type": "lipids",
            "panel_name": "Lipids",
            "collected_on": datetime.date.today().isoformat(),
            "results": [{"analyte": "ldl", "value": 2.1, "unit": "mmol/L"}],
        },
        headers=keyed.headers("POST", f"/families/{keyed.fid}/lab-panels"),
    )
    assert panel.status_code == 201, panel.text
    async with db.SessionLocal() as session:
        member = await session.get_one(FamilyMember, uuid.UUID(own))
        async with open_public_family_cipher(session, member.family_id, member_id=member.id) as c:
            member.display_name_ciphertext = c.encrypt_str(
                "Alice Patient", context=member.aad_context("display_name_ciphertext")
            )
        await session.commit()
    [person] = (await keyed.get(f"/families/{keyed.fid}/caregiver/overview")).json()["members"]
    assert (person["member_name"], person["labs_recent"]) == ("Alice Patient", 1)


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

    [seen] = (
        await bob.get(f"/connections/{connection}/break-glass-grants?family_id={bob.fid}")
    ).json()
    assert seen["member_name"] is None  # not "", which the apps would show as a blank

    # A device that is still locked must see the list, and a request waiting for a decision.
    bare = await client.get(grants, headers={"Authorization": f"Bearer {amy.access}"})
    assert bare.status_code == 200 and bare.json()[0]["member_name"] is None


async def test_an_empty_list_of_requests_opens_no_key(client):
    """The page asks for it every 30 seconds, and each open is a line in the family's activity."""
    keyed, _ = await _member(client, "names-poll")

    async def opened() -> int:
        async with db.SessionLocal() as session:
            return await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.family_id == uuid.UUID(str(keyed.fid)),
                    AuditLog.action == AuditAction.key_unwrap,
                )
            )

    before = await opened()
    for path in ("break-glass-requests", "break-glass-grants", "integrations"):
        assert (await keyed.get(f"/families/{keyed.fid}/{path}")).json() == []
    assert await opened() == before
