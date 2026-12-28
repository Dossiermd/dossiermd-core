"""The recovery service keeps an emergency key share only while it can still be needed."""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import delete, update

from app import db
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.report import ProfileShareLink
from app.services.recovery_hsm_client import get_recovery_hsm_client
from app.worker.main import end_finished_emergency_holds
from tests.recovery_service import hsm  # noqa: F401
from tests.test_outward_emergency import _pair, _request_and_release


async def _write(statement) -> None:
    async with db.SessionLocal() as session:
        await session.execute(statement)
        await session.commit()


async def _ask(owner, contact):
    return await contact.post(
        f"/connections/{owner.conn_id}/break-glass?family_id={contact.fid}",
        {"member_id": owner.mid},
    )


async def _kept(clock: list[int]) -> list[str]:
    clock[0] += 2 * 3600  # a new hold is left alone for an hour
    return [str(rid) for rid in await get_recovery_hsm_client().breakglass_holds()]


@pytest.mark.parametrize("ending", ["revoked", "expired", "new keys", "switched off", "deleted"])
async def test_a_released_share_goes_when_its_link_can_no_longer_be_replaced(client, hsm, ending):  # noqa: F811
    owner, contact = await _pair(client)
    gid = await owner.grant()
    await owner.snapshot(gid)
    request = (await _request_and_release(owner, contact, hsm))["id"]
    reissue = f"/connections/{owner.conn_id}/break-glass/{request}/reissue?family_id={contact.fid}"

    assert await _kept(hsm) == [request]
    assert await end_finished_emergency_holds({}) == 0
    assert (await contact.post(reissue)).status_code == 200

    now = datetime.datetime.now(datetime.UTC)
    if ending == "revoked":
        await _write(update(ProfileShareLink).values(revoked_at=now))
    elif ending == "expired":
        await _write(update(ProfileShareLink).values(expires_at=now))
    elif ending == "new keys":
        keys = await owner.keys(uuid.UUID(gid), 2)
        assert (await owner.patch(gid, {"emergency_keys": keys})).status_code == 200
    elif ending == "switched off":
        assert (await owner.patch(gid, {"active": False})).status_code == 200
    else:
        path = f"/families/{owner.dev.fid}/break-glass-grants/{gid}"
        gone = await client.delete(path, headers=owner.dev.headers("DELETE", path))
        assert gone.status_code == 204, gone.text
    assert await end_finished_emergency_holds({}) == 1
    assert await _kept(hsm) == []
    assert await end_finished_emergency_holds({}) == 0


async def test_a_waiting_request_keeps_its_share_and_a_new_one_is_not_judged(client, hsm):  # noqa: F811
    owner, contact = await _pair(client)
    await owner.grant(delay_hours=24)
    asked = await _ask(owner, contact)
    assert asked.status_code == 201, asked.text
    assert await get_recovery_hsm_client().breakglass_holds() == []
    assert await _kept(hsm) == [asked.json()["id"]]
    assert await end_finished_emergency_holds({}) == 0
    # An operator's incident command takes the keys and leaves the request waiting.
    await _write(update(BreakGlassGrant).values(active=False, wrapped_share_b=None))
    assert await end_finished_emergency_holds({}) == 1
    assert await _kept(hsm) == []


async def test_an_old_decline_does_not_stop_a_newer_request(client, hsm):  # noqa: F811
    owner, contact = await _pair(client)
    gid = await owner.grant()
    first = (await _request_and_release(owner, contact, hsm))["id"]
    old = BreakGlassRequest.id == uuid.UUID(first)
    await _write(update(BreakGlassRequest).where(old).values(status="vetoed"))
    keys = await owner.keys(uuid.UUID(gid), 2)
    assert (await owner.patch(gid, {"emergency_keys": keys})).status_code == 200
    second = await _ask(owner, contact)
    assert second.status_code == 201, second.text
    await _kept(hsm)
    assert await end_finished_emergency_holds({}) == 1
    listed = await contact.get(f"/connections/{owner.conn_id}/break-glass?family_id={contact.fid}")
    [row] = [r for r in listed.json() if r["id"] == second.json()["id"]]
    assert row["status"] == "released"


@pytest.mark.parametrize("cleared", [True, False])
@pytest.mark.parametrize("ending", ["never saved", "cancelled"])
async def test_a_request_that_ended_without_a_decline_can_be_made_again(
    client,
    hsm,  # noqa: F811
    ending,
    cleared,
):
    """Also before the daily job has cleared what the first one left."""
    owner, contact = await _pair(client)
    await owner.grant(delay_hours=24)
    first = uuid.UUID((await _ask(owner, contact)).json()["id"])
    mine = BreakGlassRequest.id == first
    if ending == "never saved":  # the hold started, then the app's own save failed
        await _write(delete(BreakGlassRequest).where(mine))
    else:
        await _write(update(BreakGlassRequest).where(mine).values(status="cancelled"))
    assert await _kept(hsm) == [str(first)]
    if cleared:
        assert await end_finished_emergency_holds({}) == 1
    again = await _ask(owner, contact)
    assert again.status_code == 201, again.text
    assert await _kept(hsm) == [again.json()["id"]]


@pytest.mark.parametrize("missed", ["release", "decline", "decline, before the daily job"])
async def test_a_decline_is_final_when_one_side_missed_a_step(client, hsm, missed):  # noqa: F811
    """The service handed over the share but the app never saved the release, or the app saved
    the decline but the service never heard of it."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    request = uuid.UUID((await _ask(owner, contact)).json()["id"])
    if missed == "release":
        hsm[0] += 120
        await get_recovery_hsm_client().release_breakglass_share_b(
            request_id=request, grant_id=uuid.UUID(gid)
        )
        declined = await owner.dev.post(
            f"/families/{owner.dev.fid}/break-glass-requests/{request}/veto"
        )
        assert declined.status_code == 200, declined.text
    else:
        await _write(
            update(BreakGlassRequest).where(BreakGlassRequest.id == request).values(status="vetoed")
        )
        assert await _kept(hsm) == [str(request)]
        if missed == "decline":
            assert await end_finished_emergency_holds({}) == 1
    again = await _ask(owner, contact)
    assert again.status_code == 409, again.text
    assert again.json()["detail"]["code"] == "breakglass_grant_vetoed"
