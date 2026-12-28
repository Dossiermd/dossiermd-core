"""Nothing new rests on a person or family whose deletion is waiting.

A deletion is accepted at once and carried out later by the worker. From the moment it is accepted,
someone who will be removed completely makes no family a recipient of a hereditary condition, and
no emergency access can be given to, or stays open for, a family that is going.
"""

from __future__ import annotations

import datetime
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update

import app.db as db
from app.models.breakglass import BreakGlassGrant
from app.models.erasure import ErasureRequest
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.report import ProfileShareLink
from app.models.schedule import Notification
from app.services.erasure.engine import run_due_erasures
from app.tasks import InlineDispatcher
from tests.record_share_helpers import incoming_shares
from tests.recording_bus import RecordingBus
from tests.test_breakglass import _setup
from tests.test_connected_tree_scope import _ask_to_delete, _auth, _member, _three_households
from tests.test_disconnect_consequences import (
    _grant,
    _grants,
    _released_url,
    _report_status,
    _request,
)
from tests.test_propagation import _history_alerts, _log_hereditary

PASSWORD = "correct horse battery staple"  # noqa: S105 — synthetic
KEEPS = [["placeholder"], ["placeholder_hereditary"], ["placeholder", "everything"]]


async def _delete_person(member_id: str, family_id: str, *stays: str | None) -> None:
    """The person's mark, with one open request per ``stays`` (None: a request without one)."""
    await _ask_to_delete(FamilyMember, member_id)
    async with db.SessionLocal() as session:
        for choice in stays:
            session.add(
                ErasureRequest(
                    scope="person",
                    requested_via="reapply",
                    status="accepted",
                    next_attempt_at=datetime.datetime.now(datetime.UTC),
                    accepted_at=datetime.datetime.now(datetime.UTC),
                    target_family_id=uuid.UUID(family_id),
                    target_member_id=uuid.UUID(member_id),
                    options={} if choice is None else {"stays": choice},
                )
            )
        await session.commit()


async def _reached(client, s) -> tuple[bool, bool]:
    """Whether a condition of Ann's father's daughter reaches Bob's family: shared, and nudged."""
    await _log_hereditary(client, s.a_token, s.a_unit, s.ann)
    return (
        bool(await incoming_shares(s.b_unit)),
        bool(await _history_alerts(client, s.b_token, s.b_unit)),
    )


@pytest.mark.parametrize("stays", [["nothing"], [], [None], ["placeholder", "nothing"]])
async def test_a_relative_who_will_be_removed_makes_no_family_a_recipient(client, stays):
    s = await _three_households(client, "gone")
    await _delete_person(s.bob, s.b_unit, *stays)
    assert await _reached(client, s) == (False, False)


@pytest.mark.parametrize("stays", KEEPS)
async def test_a_relative_whose_place_is_kept_still_does(client, stays):
    s = await _three_households(client, "kept")
    await _delete_person(s.bob, s.b_unit, *stays)
    assert (await _reached(client, s))[0] is True


async def test_a_person_of_ones_own_who_will_be_removed_leads_nowhere(client):
    """Ann's family is deleting its own record of her father, the only way to Bob's family."""
    s = await _three_households(client, "own")
    await _delete_person(s.dad, s.a_unit, "nothing")
    assert await _reached(client, s) == (False, False)


@pytest.mark.parametrize("stays", ["nothing", "placeholder"])
async def test_a_way_through_someone_who_will_be_removed_does_not_count(client, stays):
    """Bob reaches Carl's household only through his brother."""
    s = await _three_households(client, "through")
    policy = await client.put(
        f"/families/{s.b_unit}/sharing-policy", json={"max_degree": 4}, headers=_auth(s.b_token)
    )
    assert policy.status_code == 200, policy.text
    await _delete_person(s.brother, s.b_unit, stays)
    await _log_hereditary(client, s.b_token, s.b_unit, s.bob)
    assert bool(await incoming_shares(s.c_unit)) is (stays == "placeholder")
    assert await incoming_shares(s.a_unit)


async def _new_access(client, token, family_id, *, connection) -> list[int]:
    """The answers to every way of giving this connection emergency access."""
    member = (await client.get(f"/families/{family_id}/members", headers=_auth(token))).json()[0]
    created = await client.post(
        f"/families/{family_id}/break-glass-grants",
        json={"member_id": member["id"], "connection_id": connection, "delay_hours": 0},
        headers=_auth(token),
    )
    key = await client.get(
        f"/families/{family_id}/break-glass-contacts/{connection}/key", headers=_auth(token)
    )
    return [created.status_code, key.status_code]


@pytest.mark.usefixtures("patient_hsm")
async def test_a_family_being_deleted_gets_no_emergency_access(client):
    owner, family, person, _grantee, other, connection = await _setup(client, "going")
    grant = await _grant(client, owner, family, person, connection, delay_hours=24)
    url = f"/families/{family}/break-glass-grants/{grant}"
    assert len(await _grants(client, owner, family)) == 1
    await _ask_to_delete(Family, other)

    assert await _new_access(client, owner, family, connection=connection) == [404, 404]
    assert await _grants(client, owner, family) == []
    off = await client.patch(url, json={"active": False}, headers=_auth(owner))
    assert off.status_code == 200, off.text
    assert off.json()["other_family_name"] is None
    for change in ({"active": True}, {"delay_hours": 1}):
        refused = await client.patch(url, json=change, headers=_auth(owner))
        assert refused.status_code == 409, refused.text
    assert (await client.delete(url, headers=_auth(owner))).status_code == 204


@pytest.mark.usefixtures("patient_hsm")
async def test_access_to_a_person_being_deleted_can_only_be_switched_off(client):
    owner, family, person, _grantee, _other, connection = await _setup(client, "subject")
    grant = await _grant(client, owner, family, person, connection, delay_hours=24)
    url = f"/families/{family}/break-glass-grants/{grant}"
    await _ask_to_delete(FamilyMember, person)
    for change in ({"active": True}, {"link_expires_days": 30}):
        refused = await client.patch(url, json=change, headers=_auth(owner))
        assert refused.status_code == 404, refused.text
    off = await client.patch(url, json={"active": False}, headers=_auth(owner))
    assert off.status_code == 200, off.text


@pytest.mark.usefixtures("patient_hsm")
async def test_deleting_a_family_ends_the_emergency_access_it_was_given(client, monkeypatch):
    """The sweep takes the grant and its request, so it must end the released report first:
    without them it would open like an ordinary report link."""
    monkeypatch.setattr(InlineDispatcher, "wake_erasure", AsyncMock())
    owner, family, person, grantee, other, connection = await _setup(client, "ended")
    url = await _released_url(client, owner, family, person, connection, grantee)
    assert await _report_status(client, url) == 200
    child = await _member(client, owner, family, "Child")
    await _grant(client, owner, family, child, connection, delay_hours=24)
    pending = await _request(client, grantee, connection, child)
    history = f"/families/{family}/break-glass-requests"
    assert pending in (await client.get(history, headers=_auth(owner))).text

    erased = await client.post(
        f"/families/{other}/erase",
        json={"password": PASSWORD, "confirm": "DELETE"},
        headers=_auth(grantee),
    )
    assert erased.status_code == 202, erased.text
    assert await _grants(client, owner, family) == []
    assert (await client.get(history, headers=_auth(owner))).json() == []
    assert await _report_status(client, url) == 404

    bus = RecordingBus()
    assert await run_due_erasures(redis=bus) == 1
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(BreakGlassGrant.id))).all() == []
        assert None not in (await session.scalars(select(ProfileShareLink.revoked_at))).all()
        bells = select(Notification.id).where(Notification.kind == "break_glass")
        assert (await session.scalars(bells)).all() == []
    assert await _report_status(client, url) == 404
    assert {(family, "break-glass"), (family, "notifications")} <= set(bus.events)


@pytest.mark.usefixtures("patient_hsm")
@pytest.mark.parametrize("going", ["family", "person", "own family", "role"])
async def test_a_deletion_accepted_during_the_proof_stops_a_new_grant(client, monkeypatch, going):
    """The sign-in proof waits on Redis with no lock held; the deletion lands there."""
    owner, family, person, _grantee, other, connection = await _setup(
        client, f"race-{going.split()[0]}{len(going)}"
    )
    from app.api import breakglass

    proof = breakglass.require_sharing_auth

    async def deleted_meanwhile(*args, **kwargs):
        await proof(*args, **kwargs)
        if going == "role":
            async with db.SessionLocal() as session:
                await session.execute(
                    update(Membership)
                    .where(Membership.family_id == uuid.UUID(family))
                    .values(role=Role.member)
                )
                await session.commit()
        else:
            await _ask_to_delete(
                *{
                    "family": (Family, other),
                    "person": (FamilyMember, person),
                    "own family": (Family, family),
                }[going]
            )

    monkeypatch.setattr(breakglass, "require_sharing_auth", deleted_meanwhile)
    refused = await client.post(
        f"/families/{family}/break-glass-grants",
        json={"member_id": person, "connection_id": connection, "delay_hours": 0},
        headers=_auth(owner),
    )
    assert refused.status_code == 404, refused.text
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(BreakGlassGrant.id))).all() == []
