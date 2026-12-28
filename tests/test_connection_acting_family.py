"""One person can run both families of a connection. Emergency access and shared routines act
for the family the request names, never for one the server picks."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import func, select

from app import db
from app.models.breakglass import BreakGlassRequest
from app.models.family import Membership, Role
from app.models.report import ProfileShareLink
from tests.report_review_cases import enforced_mode  # noqa: F401 — a fixture
from tests.test_breakglass import _auth, _setup
from tests.test_breakglass_release import _grant
from tests.test_disconnect_consequences import _add_login
from tests.test_routine_sharing import _make_routine

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode", "patient_hsm")]


async def _both_sides(client, tag: str):
    """A connection from A to B, and A's login, which also administers B."""
    a_tok, a_fid, a_self, b_tok, b_fid, conn = await _setup(client, tag)
    await _add_login(client, a_tok, b_fid, Role.admin)
    b_self = next(
        m["id"]
        for m in (await client.get(f"/families/{b_fid}/members", headers=_auth(b_tok))).json()
        if m["is_self"]
    )
    return a_tok, {a_fid: a_self, b_fid: b_self}, b_tok, conn


async def _set_role(token: str, client, family_id: str, role: Role) -> None:
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == uuid.UUID(family_id), Membership.user_id == user_id
            )
        )
        membership.role = role
        await session.commit()


async def test_emergency_access_acts_for_the_named_family(client):
    token, people, b_tok, conn = await _both_sides(client, "both-emergency")
    (a_fid, a_self), (b_fid, b_self) = people.items()
    # Each family lets the other ask for its own person.
    await _grant(client, token, a_fid, a_self, conn, delay_hours=0)
    await _grant(client, b_tok, b_fid, b_self, conn, delay_hours=0)
    url = f"/connections/{conn}/break-glass"
    for acting, subject, own in ((a_fid, b_self, a_self), (b_fid, a_self, b_self)):
        side = f"?family_id={acting}"
        offered = await client.get(f"{url}-grants{side}", headers=_auth(token))
        assert [g["member_id"] for g in offered.json()] == [subject], offered.text
        # Its own person is not something this family can ask for.
        refused = await client.post(url + side, json={"member_id": own}, headers=_auth(token))
        assert refused.status_code == 404, refused.text
        asked = await client.post(url + side, json={"member_id": subject}, headers=_auth(token))
        assert asked.status_code == 201, asked.text
        polled = (await client.get(url + side, headers=_auth(token))).json()
        assert [(r["id"], r["status"]) for r in polled] == [(asked.json()["id"], "released")]
        assert polled[0]["url"]
        reissue = f"{url}/{asked.json()['id']}/reissue"
        other = b_fid if acting == a_fid else a_fid
        wrong = await client.post(f"{reissue}?family_id={other}", headers=_auth(token))
        assert wrong.status_code == 404, wrong.text
        fresh = await client.post(reissue + side, headers=_auth(token))
        assert fresh.status_code == 200 and fresh.json()["url"] != polled[0]["url"], fresh.text


async def test_a_viewer_in_one_family_still_acts_as_admin_of_the_other(client):
    a_tok, a_fid, a_self, b_tok, b_fid, conn = await _setup(client, "viewer-admin")
    await _add_login(client, b_tok, a_fid, Role.viewer)
    await _grant(client, a_tok, a_fid, a_self, conn, delay_hours=0)
    asked = await client.post(
        f"/connections/{conn}/break-glass?family_id={b_fid}",
        json={"member_id": a_self},
        headers=_auth(b_tok),
    )
    assert asked.status_code == 201, asked.text


async def test_routines_are_listed_and_copied_for_the_named_family(client):
    token, people, b_tok, conn = await _both_sides(client, "both-routines")
    a_fid, b_fid = people
    from_a = await _make_routine(client, token, a_fid, "From A", shared=True)
    from_b = await _make_routine(client, b_tok, b_fid, "From B", shared=True)
    for acting, theirs, own in ((a_fid, from_b, from_a), (b_fid, from_a, from_b)):
        side = f"?family_id={acting}"
        listed = await client.get(
            f"/connections/{conn}/shared-routines{side}", headers=_auth(token)
        )
        assert [r["id"] for r in listed.json()] == [theirs["id"]], listed.text
        copy = f"/connections/{conn}/copy-routine{side}"
        mine = await client.post(copy, json={"routine_id": own["id"]}, headers=_auth(token))
        assert mine.status_code == 404, mine.text
        copied = await client.post(copy, json={"routine_id": theirs["id"]}, headers=_auth(token))
        assert copied.status_code == 201, copied.text
        rows = await client.get(f"/families/{acting}/workout-routines", headers=_auth(token))
        assert {r["id"] for r in rows.json()} == {own["id"], copied.json()["id"]}


async def test_a_family_you_cannot_act_for_is_one_404(client, monkeypatch):
    a_tok, a_fid, a_self, b_tok, b_fid, conn = await _setup(client, "refused")
    c_tok, c_fid, *_ = await _setup(client, "refused-c")
    await _add_login(client, a_tok, c_fid, Role.admin)
    await _add_login(client, c_tok, a_fid, Role.viewer)
    routine = await _make_routine(client, b_tok, b_fid, shared=True)

    async def locked(*_args, **_kwargs):
        raise AssertionError("a refused caller must not take the families' locks")

    monkeypatch.setattr("app.api.links.lock_connection_sides", locked)
    monkeypatch.setattr("app.services.breakglass.lock_source_egress_families", locked)
    request = f"/break-glass/{uuid.uuid4()}/reissue"
    reads = [
        ("GET", "/break-glass-grants", None),
        ("GET", "/break-glass", None),
        ("GET", "/shared-routines", None),
    ]
    writes = [
        ("POST", "/break-glass", {"member_id": a_self}),
        ("POST", request, None),
        ("POST", "/copy-routine", {"routine_id": routine["id"]}),
    ]
    callers = [
        (a_tok, c_fid, conn),  # administers it, but it isn't a side
        (a_tok, b_fid, conn),  # the other side, where A is nobody
        (c_tok, b_fid, conn),  # an outsider naming a side
        (a_tok, a_fid, uuid.uuid4()),  # no such connection
    ]
    cases = [(*caller, *route) for caller in callers for route in reads + writes]
    cases += [(c_tok, a_fid, conn, *route) for route in writes]  # only a viewer there
    for token, family_id, connection_id, method, path, body in cases:
        r = await client.request(
            method,
            f"/connections/{connection_id}{path}?family_id={family_id}",
            json=body,
            headers=_auth(token),
        )
        assert (r.status_code, r.text) == (404, '{"detail":"connection not found"}'), path
    # Never guessed either.
    for method, path, body in reads + writes:
        r = await client.request(
            method, f"/connections/{conn}{path}", json=body, headers=_auth(a_tok)
        )
        assert r.status_code == 422, (path, r.text)


async def test_a_role_lost_while_waiting_for_the_locks_copies_nothing(client, monkeypatch):
    from app.api import links

    a_tok, a_fid, _, b_tok, b_fid, conn = await _setup(client, "lost-copy")
    routine = await _make_routine(client, b_tok, b_fid, shared=True)
    real = links.lock_connection_sides

    async def demoted_meanwhile(session, *args, **kwargs):
        await _set_role(a_tok, client, a_fid, Role.viewer)
        return await real(session, *args, **kwargs)

    monkeypatch.setattr(links, "lock_connection_sides", demoted_meanwhile)
    r = await client.post(
        f"/connections/{conn}/copy-routine?family_id={a_fid}",
        json={"routine_id": routine["id"]},
        headers=_auth(a_tok),
    )
    assert r.status_code == 404, r.text
    rows = await client.get(f"/families/{a_fid}/workout-routines", headers=_auth(a_tok))
    assert rows.json() == []


async def test_a_role_lost_while_waiting_for_the_locks_releases_nothing(client, monkeypatch):
    """The poll hands its caller the one-time link, so the caller's own role counts, not only
    the role of the admin who asked. The request waits for someone who may open it."""
    from app.services import breakglass

    a_tok, a_fid, a_self, b_tok, b_fid, conn = await _setup(client, "lost-poll")
    c_tok, *_ = await _setup(client, "lost-poll-c")
    await _add_login(client, c_tok, b_fid, Role.admin)
    await _grant(client, a_tok, a_fid, a_self, conn, delay_hours=0)
    url = f"/connections/{conn}/break-glass?family_id={b_fid}"
    asked = await client.post(url, json={"member_id": a_self}, headers=_auth(b_tok))
    assert asked.status_code == 201, asked.text
    real = breakglass.lock_source_egress_families

    async def demoted_meanwhile(session, **kwargs):
        await _set_role(c_tok, client, b_fid, Role.member)
        return await real(session, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(breakglass, "lock_source_egress_families", demoted_meanwhile)
        polled = await client.get(url, headers=_auth(c_tok))
    [row] = polled.json()
    assert (row["status"], row["url"], row["emergency"]) == ("pending", None, None)
    async with db.SessionLocal() as session:
        stored = await session.get(BreakGlassRequest, uuid.UUID(asked.json()["id"]))
        assert stored.status == "pending" and stored.veto_deadline <= datetime.datetime.now(
            stored.veto_deadline.tzinfo
        )
        assert await session.scalar(select(func.count()).select_from(ProfileShareLink)) == 0
    [released] = (await client.get(url, headers=_auth(b_tok))).json()
    assert released["status"] == "released" and released["url"]
