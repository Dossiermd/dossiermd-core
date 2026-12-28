"""A change in one family tells every family whose open screens it changes.

The connected tree also shows blood relatives of families farther away, so ``tree`` goes to every
family the confirmed links reach, not only to the family that made the change.
"""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest

from app.models.family import Role
from app.services import family_live
from app.services.erasure import sweep
from app.services.erasure.engine import ClaimLostError, run_due_erasures
from app.tasks import InlineDispatcher
from tests.record_share_helpers import share_with
from tests.recording_bus import RecordingBus
from tests.test_connected_tree_scope import _auth, _ctx, _member, _three_households
from tests.test_disconnect_consequences import _add_login
from tests.test_family_realtime import _committed_before_first_publish, _track_commits

PASSWORD = "correct horse battery staple"  # noqa: S105 — synthetic


@pytest.fixture
def bus(client, monkeypatch):
    from app.deps import get_redis
    from app.main import app

    bus = RecordingBus()
    _track_commits(monkeypatch, bus)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: bus)
    return bus


def _told(bus: RecordingBus, resource: str) -> set[str]:
    return {family for family, sent in bus.events if sent == resource}


def _forget(bus: RecordingBus) -> None:
    bus.events.clear()
    bus.log.clear()


async def _households(client, bus, tag: str, **kwargs):
    s = await _three_households(client, tag, **kwargs)
    s.all = {s.a_unit, s.b_unit, s.c_unit}
    _forget(bus)
    return s


async def _share_bobs_condition(client, s) -> None:
    record = await client.post(
        f"/families/{s.b_unit}/records",
        json={"member_id": s.bob, "record_type": "condition", "title": "Coeliac disease"},
        headers=_auth(s.b_token),
    )
    assert record.status_code == 201, record.text
    shared = await share_with(record.json()["id"], s.a_unit)
    assert shared.status_code == 201, shared.text


async def test_people_and_relationship_changes_reach_every_linked_family(client, bus):
    s = await _households(client, bus, "live")

    async def expect(answer, status: int, *, kinship=True, going=False) -> None:
        assert answer.status_code == status, answer.text
        assert _told(bus, "tree") == s.all
        assert _told(bus, "family-history") == (s.all if kinship else set())
        assert going or _told(bus, "members") <= {s.b_unit}
        assert not going or _told(bus, "members") == _told(bus, "links") == s.all
        assert _committed_before_first_publish(bus.log), bus.log
        _forget(bus)

    people, auth = f"/families/{s.b_unit}/members", _auth(s.b_token)
    added = await client.post(people, json={"display_name": "BobNiece"}, headers=auth)
    await expect(added, 201, kinship=False)
    niece = f"{people}/{added.json()['id']}"
    await expect(
        await client.patch(niece, json={"sex": "female"}, headers=auth), 200, kinship=False
    )
    related = await client.post(
        f"/families/{s.b_unit}/relationships",
        json={
            "from_member_id": s.brother,
            "to_member_id": added.json()["id"],
            "relation_type": "parent",
        },
        headers=auth,
    )
    await expect(related, 201)
    edge = f"/families/{s.b_unit}/relationships/{related.json()['id']}"
    await expect(await client.delete(edge, headers=auth), 204)
    gone = await client.request("DELETE", niece, json={"password": PASSWORD}, headers=auth)
    await expect(gone, 202, going=True)


async def test_link_changes_reach_families_farther_away(client, bus):
    s = await _households(client, bus, "live-link", confirm_bc=False)
    confirmed = await client.post(
        f"/families/{s.c_unit}/links/{s.bc_link}/confirm",
        json={"member_id": s.carl},
        headers=_auth(s.c_token),
    )
    assert confirmed.status_code == 200, confirmed.text
    assert _told(bus, "tree") == s.all
    assert _told(bus, "links") == {s.b_unit, s.c_unit}

    _forget(bus)
    removed = await client.post(
        f"/families/{s.b_unit}/links/{s.bc_link}/remove", headers=_auth(s.b_token)
    )
    assert removed.status_code == 200, removed.text
    assert _told(bus, "tree") == s.all

    _forget(bus)
    await _member(client, s.c_token, s.c_unit, "CarlNiece")
    assert _told(bus, "tree") == {s.c_unit}  # no longer linked


async def test_a_disconnect_reaches_families_farther_away(client, bus):
    s = await _households(client, bus, "live-cut")
    cut = await client.post(
        f"/connections/{s.bc}/revoke?family_id={s.c_unit}", headers=_auth(s.c_token)
    )
    assert cut.status_code == 200, cut.text
    assert _told(bus, "tree") == s.all
    assert _told(bus, "connections") == {s.b_unit, s.c_unit}


async def test_deleting_a_family_reaches_the_families_connected_to_it(client, bus):
    s = await _households(client, bus, "live-erase")
    await _share_bobs_condition(client, s)
    _forget(bus)
    gone = await client.post(
        f"/families/{s.b_unit}/erase",
        json={"password": PASSWORD, "confirm": "DELETE"},
        headers=_auth(s.b_token),
    )
    assert gone.status_code == 202, gone.text
    for resource in ("tree", "members", "links"):
        assert _told(bus, resource) == s.all
    assert _told(bus, "shares") == {s.a_unit}
    for resource in ("connections", "break-glass"):
        assert _told(bus, resource) == {s.a_unit, s.c_unit}
    assert _committed_before_first_publish(bus.log), bus.log


async def test_closing_an_account_tells_connected_families_and_share_recipients(client, bus):
    s = await _households(client, bus, "live-close")
    await _share_bobs_condition(client, s)
    _forget(bus)

    closed = await client.post(
        "/auth/close-account",
        json={"confirm": True, "password": PASSWORD, "shared_data": "revoke"},
        headers=_auth(s.b_token),
    )
    assert closed.status_code == 202, closed.text
    assert closed.json()["shares_revoked"] == 1
    assert _told(bus, "shares") == {s.a_unit, s.b_unit}
    assert _told(bus, "tree") == s.all
    assert _told(bus, "connections") == {s.a_unit, s.c_unit}
    assert _committed_before_first_publish(bus.log), bus.log


@pytest.mark.parametrize("stays", ["placeholder", "nothing"])
async def test_a_finished_deletion_refreshes_linked_families_again(client, bus, monkeypatch, stays):
    s = await _households(client, bus, f"live-place-{stays}")
    await _share_bobs_condition(client, s)
    monkeypatch.setattr(InlineDispatcher, "wake_erasure", AsyncMock())
    other, _, _ = await _ctx(client, f"live-stays-{stays}@example.com")
    await _add_login(client, other, s.b_unit, Role.owner)
    _forget(bus)
    left = await client.post(
        f"/families/{s.b_unit}/leave",
        json={"password": PASSWORD, "stays": stays, "accept_no_owner": True},
        headers=_auth(s.b_token),
    )
    assert left.status_code in (200, 202), left.text
    assert _told(bus, "tree") == s.all

    _forget(bus)
    assert await run_due_erasures(redis=bus) == 1
    for resource in ("tree", "links", "members"):
        assert _told(bus, resource) == s.all
    assert _told(bus, "shares") == {s.a_unit}
    assert _committed_before_first_publish(bus.log), bus.log


async def test_a_hanging_redis_holds_the_answer_for_one_timeout(monkeypatch):
    class Hanging:
        async def publish(self, *_args):
            await asyncio.sleep(60)

    monkeypatch.setattr(family_live, "_PUBLISH_TIMEOUT_S", 0.05)
    async with asyncio.timeout(0.9):  # less than the timeout of one hint
        await family_live.publish_each(Hanging(), [uuid.uuid4() for _ in range(20)], "tree")


async def test_removing_a_login_refreshes_the_familys_people_and_logins(client, bus):
    owner, unit, _ = await _ctx(client, "live-owner@example.com")
    other, _, _ = await _ctx(client, "live-other@example.com")
    await _add_login(client, other, unit, Role.member)
    other_id = (await client.get("/me", headers=_auth(other))).json()["id"]
    _forget(bus)
    removed = await client.delete(f"/families/{unit}/memberships/{other_id}", headers=_auth(owner))
    assert removed.status_code == 204, removed.text
    assert {(unit, "memberships"), (unit, "members")} <= set(bus.events)
    assert _committed_before_first_publish(bus.log), bus.log


@pytest.mark.parametrize("error", [RuntimeError, ClaimLostError])
async def test_a_deletion_that_stops_after_its_links_are_gone_still_tells_the_others(
    client, bus, monkeypatch, error
):
    s = await _households(client, bus, f"live-{error.__name__.lower()}")
    monkeypatch.setattr(InlineDispatcher, "wake_erasure", AsyncMock())
    gone = await client.post(
        f"/families/{s.b_unit}/erase",
        json={"password": PASSWORD, "confirm": "DELETE"},
        headers=_auth(s.b_token),
    )
    assert gone.status_code == 202, gone.text
    _forget(bus)
    sweep_family = sweep.sweep_family

    async def fail_at_the_end(*args, **kwargs):
        await sweep_family(*args, **kwargs)
        raise error("busy")

    monkeypatch.setattr(sweep, "sweep_family", fail_at_the_end)
    assert await run_due_erasures(redis=bus) == 0
    assert _told(bus, "links") == s.all


async def test_the_owner_of_a_record_hears_that_the_family_it_shared_with_is_gone(
    client, bus, monkeypatch
):
    s = await _households(client, bus, "live-recipient")
    await _share_bobs_condition(client, s)
    monkeypatch.setattr(InlineDispatcher, "wake_erasure", AsyncMock())
    gone = await client.post(
        f"/families/{s.a_unit}/erase",
        json={"password": PASSWORD, "confirm": "DELETE"},
        headers=_auth(s.a_token),
    )
    assert gone.status_code == 202, gone.text
    _forget(bus)
    assert await run_due_erasures(redis=bus) == 1
    assert _told(bus, "shares") == {s.b_unit}
