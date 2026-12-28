"""Break-glass emergency access: the consent-primitive invariants.

- Access requires a pre-existing active grant (no self-granting).
- The owner can veto during the window; a vetoed request never releases.
- After the window, a release mints a report link the grantee can open.
- Tier-2 is opt-in per grant (include_private) — off by default, private items
  stay out of the emergency report; on, they're included. Genetics is never a
  report section, so it's never released this way.
- Deactivating the grant before release cancels the request.
"""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance
from tests.capability_client import report_content
from tests.capability_helpers import link_token
from tests.connection_side import home_family
from tests.invitation_helpers import complete_invite_signup
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)

pytestmark = pytest.mark.usefixtures("enforced_mode", "patient_hsm")


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": email.split("@")[0].title(),
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _connect(client, owner_tok, owner_fid, grantee_tok, grantee_fid):
    """Owner ↔ grantee accepted connection. Returns the connection id."""
    r = await client.post(
        f"/units/{owner_fid}/connections",
        json={"target_family_id": grantee_fid, "relationship_label": "Family"},
        headers=_auth(owner_tok),
    )
    assert r.status_code == 201, r.text
    conn_id = r.json()["id"]
    r = await client.post(f"/connections/{conn_id}/accept", headers=_auth(grantee_tok))
    assert r.status_code == 200, r.text
    return conn_id


async def _add_co_member(client, owner_token, unit_id, email, role, *, mail) -> str:
    """Invite a co-member with a role via register-and-accept; return their token."""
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
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _setup(client, tag: str):
    owner_tok, owner_fid, owner_self = await _register(client, f"owner-{tag}@example.com")
    grantee_tok, grantee_fid, _ = await _register(client, f"grantee-{tag}@example.com")
    conn_id = await _connect(client, owner_tok, owner_fid, grantee_tok, grantee_fid)
    return owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id


@pytest.mark.asyncio
async def test_request_requires_a_grant(client):
    """No grant → the grantee cannot self-authorise emergency access. The refusal is the
    one emergency 404, never a reason."""
    _, _, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(client, "nogrant")
    r = await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": owner_self, "reason": "hospitalised"},
        headers=_auth(grantee_tok),
    )
    assert r.status_code == 404
    assert r.json() == {"detail": "This report is unavailable."}


@pytest.mark.asyncio
async def test_veto_blocks_release(client):
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "veto"
    )
    # Owner grants with a long window so the owner has time to veto.
    r = await client.post(
        f"/families/{owner_fid}/break-glass-grants",
        json={
            "member_id": owner_self,
            "connection_id": conn_id,
            "sections": ["profile", "records"],
            "delay_hours": 24,
        },
        headers=_auth(owner_tok),
    )
    assert r.status_code == 201, r.text

    # Grantee requests.
    r = await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": owner_self},
        headers=_auth(grantee_tok),
    )
    assert r.status_code == 201
    req_id = r.json()["id"]
    assert r.json()["status"] == "pending"

    # Owner sees it and vetoes.
    incoming = (
        await client.get(f"/families/{owner_fid}/break-glass-requests", headers=_auth(owner_tok))
    ).json()
    assert len(incoming) == 1 and incoming[0]["status"] == "pending"
    r = await client.post(
        f"/families/{owner_fid}/break-glass-requests/{req_id}/veto", headers=_auth(owner_tok)
    )
    assert r.status_code == 200 and r.json()["status"] == "vetoed"

    # Grantee polling never gets a link.
    outgoing = (
        await client.get(
            f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
            headers=_auth(grantee_tok),
        )
    ).json()
    assert outgoing[0]["status"] == "vetoed"
    assert outgoing[0]["emergency"] is None


@pytest.mark.asyncio
async def test_release_after_window_and_tier2_optin(client):
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "release"
    )

    # A normal record and a Tier-2 (private) record for the owner's self.
    await client.post(
        f"/families/{owner_fid}/records",
        json={"member_id": owner_self, "record_type": "condition", "title": "Asthma"},
        headers=_auth(owner_tok),
    )
    await client.post(
        f"/families/{owner_fid}/records",
        json={
            "member_id": owner_self,
            "record_type": "condition",
            "title": "Very private condition",
            "exclude_from_processing": True,
        },
        headers=_auth(owner_tok),
    )

    # Grant with a ZERO-hour window (releases immediately on the grantee's poll) and NO
    # Tier-2 opt-in.
    r = await client.post(
        f"/families/{owner_fid}/break-glass-grants",
        json={
            "member_id": owner_self,
            "connection_id": conn_id,
            "sections": ["records"],
            "delay_hours": 0,
            "include_private": False,
        },
        headers=_auth(owner_tok),
    )
    assert r.status_code == 201
    await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": owner_self},
        headers=_auth(grantee_tok),
    )

    # Grantee polls → released, with a report URL.
    outgoing = (
        await client.get(
            f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
            headers=_auth(grantee_tok),
        )
    ).json()
    assert outgoing[0]["status"] == "released"
    url = outgoing[0]["url"]
    assert url and "/report#token=" in url
    token = link_token(url)

    # The public report has the normal record but NOT the Tier-2 one (include_private was off).
    report = (await report_content(client, token)).json()
    titles = [rec["title"] for rec in report["records"]]
    assert "Asthma" in titles
    assert "Very private condition" not in titles

    # Now a SECOND grantee with include_private ON gets the private record too.
    grantee2_tok, grantee2_fid, _ = await _register(client, "grantee2-release@example.com")
    conn2 = await _connect(client, owner_tok, owner_fid, grantee2_tok, grantee2_fid)
    await client.post(
        f"/families/{owner_fid}/break-glass-grants",
        json={
            "member_id": owner_self,
            "connection_id": conn2,
            "sections": ["records"],
            "delay_hours": 0,
            "include_private": True,
        },
        headers=_auth(owner_tok),
    )
    await client.post(
        f"/connections/{conn2}/break-glass?family_id={grantee2_fid}",
        json={"member_id": owner_self},
        headers=_auth(grantee2_tok),
    )
    outgoing2 = (
        await client.get(
            f"/connections/{conn2}/break-glass?family_id={grantee2_fid}",
            headers=_auth(grantee2_tok),
        )
    ).json()
    token2 = link_token(outgoing2[0]["url"])
    report2 = (await report_content(client, token2)).json()
    titles2 = [rec["title"] for rec in report2["records"]]
    assert "Very private condition" in titles2


@pytest.mark.asyncio
async def test_deactivating_grant_cancels_pending_request(client):
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "cancel"
    )
    r = await client.post(
        f"/families/{owner_fid}/break-glass-grants",
        json={"member_id": owner_self, "connection_id": conn_id, "delay_hours": 0},
        headers=_auth(owner_tok),
    )
    grant_id = r.json()["id"]
    await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": owner_self},
        headers=_auth(grantee_tok),
    )
    # Owner withdraws the grant BEFORE the grantee resolves.
    r = await client.patch(
        f"/families/{owner_fid}/break-glass-grants/{grant_id}",
        json={"active": False},
        headers=_auth(owner_tok),
    )
    assert r.status_code == 200 and r.json()["active"] is False

    outgoing = (
        await client.get(
            f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
            headers=_auth(grantee_tok),
        )
    ).json()
    assert outgoing[0]["status"] == "cancelled"
    assert outgoing[0]["emergency"] is None


@pytest.mark.asyncio
async def test_viewer_cannot_request_break_glass(client, *, mail):
    """A read-only viewer in the grantee family must not be able to trigger a release —
    invoking break-glass is owner/admin only, like accept/reject/revoke."""
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "viewer"
    )
    await client.post(
        f"/families/{owner_fid}/break-glass-grants",
        json={"member_id": owner_self, "connection_id": conn_id, "delay_hours": 0},
        headers=_auth(owner_tok),
    )
    viewer_tok = await _add_co_member(
        client, grantee_tok, grantee_fid, "bg-viewer@example.com", "viewer", mail=mail
    )
    r = await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": owner_self},
        headers=_auth(viewer_tok),
    )
    assert r.status_code == 404
    # The grantee ADMIN can still request.
    r = await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": owner_self},
        headers=_auth(grantee_tok),
    )
    assert r.status_code == 201


@pytest.mark.asyncio
async def test_deleting_grant_revokes_the_released_link(client):
    """Cutting a grant must also kill an already-released (password-less, possibly Tier-2)
    emergency link — not merely block new requests."""
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "revoke"
    )
    r = await client.post(
        f"/families/{owner_fid}/break-glass-grants",
        json={"member_id": owner_self, "connection_id": conn_id, "delay_hours": 0},
        headers=_auth(owner_tok),
    )
    grant_id = r.json()["id"]
    await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": owner_self},
        headers=_auth(grantee_tok),
    )
    outgoing = (
        await client.get(
            f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
            headers=_auth(grantee_tok),
        )
    ).json()
    token = link_token(outgoing[0]["url"])
    # The link works before revocation.
    assert (await report_content(client, token)).status_code == 200

    # Owner deletes the grant → the outstanding link must be revoked (inert).
    r = await client.delete(
        f"/families/{owner_fid}/break-glass-grants/{grant_id}", headers=_auth(owner_tok)
    )
    assert r.status_code == 204
    assert (await report_content(client, token)).status_code != 200


@pytest.mark.asyncio
async def test_normal_report_link_never_includes_tier2(client):
    """Regression: the report-link Tier-2 change must not leak private records through an
    ordinary physician report link (include_tier2 defaults False)."""
    owner_tok, owner_fid, owner_self = await _register(client, "report-tier2@example.com")
    await client.post(
        f"/families/{owner_fid}/records",
        json={
            "member_id": owner_self,
            "record_type": "condition",
            "title": "Private thing",
            "exclude_from_processing": True,
        },
        headers=_auth(owner_tok),
    )
    r = await mint_report_link(
        client,
        owner_fid,
        owner_self,
        {"sections": ["records"], "password_protect": False},
        _auth(owner_tok),
    )
    assert r.status_code == 201, r.text
    token = r.json()["token"]
    report = (await report_content(client, token)).json()
    assert all(rec["title"] != "Private thing" for rec in report["records"])


async def _grant_for_request(client, tag: str):
    """An accepted connection plus an active 24 h grant on the owner's self member."""
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(client, tag)
    r = await client.post(
        f"/families/{owner_fid}/break-glass-grants",
        json={
            "member_id": owner_self,
            "connection_id": conn_id,
            "sections": ["profile"],
            "delay_hours": 24,
        },
        headers=_auth(owner_tok),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"], owner_fid, owner_self, grantee_tok, conn_id


async def _pending_and_alerts(grant_id: str, owner_fid: str) -> tuple[list[str], int]:
    import uuid

    from sqlalchemy import func, select

    import app.db as db
    from app.models.breakglass import BreakGlassRequest
    from app.models.schedule import Notification

    async with db.SessionLocal() as session:
        pending = [
            str(i)
            for i in (
                await session.execute(
                    select(BreakGlassRequest.id).where(
                        BreakGlassRequest.grant_id == uuid.UUID(grant_id),
                        BreakGlassRequest.status == "pending",
                    )
                )
            ).scalars()
        ]
        alerts = (
            await session.execute(
                select(func.count())
                .select_from(Notification)
                .where(
                    Notification.family_id == uuid.UUID(owner_fid),
                    Notification.kind == "break_glass",
                )
            )
        ).scalar_one()
    return pending, alerts


async def _refuses_a_second_pending_request(client, tag: str) -> None:
    import datetime
    import uuid

    from sqlalchemy.exc import IntegrityError

    import app.db as db
    from app.models.breakglass import BreakGlassRequest

    grant_id, owner_fid, *_ = await _grant_for_request(client, tag)

    async def insert(status: str) -> None:
        async with db.SessionLocal() as session:
            session.add(
                BreakGlassRequest(
                    grant_id=uuid.UUID(grant_id),
                    family_id=uuid.UUID(owner_fid),
                    veto_deadline=datetime.datetime.now(tz=datetime.UTC),
                    status=status,
                )
            )
            await session.commit()

    # Ended requests are history: any number of them, beside one pending one.
    for status in ("cancelled", "cancelled", "released", "pending"):
        await insert(status)
    with pytest.raises(IntegrityError):
        await insert("pending")
    pending, _alerts = await _pending_and_alerts(grant_id, owner_fid)
    assert len(pending) == 1


@pytest.mark.asyncio
async def test_the_database_refuses_a_second_pending_request_for_a_grant(client):
    await _refuses_a_second_pending_request(client, "onepending")


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_postgres_refuses_a_second_pending_request_for_a_grant(pg_client):
    import uuid

    await _refuses_a_second_pending_request(pg_client, f"onepending-{uuid.uuid4().hex}")


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.asyncio
async def test_two_concurrent_requests_for_one_grant_create_one_pending(pg_client):
    """Two concurrent invocations of one grant (a double tap, a client retry racing the
    original) serialise on the grant row: one pending request, one owner alert."""
    import asyncio
    import uuid

    tag = f"race-{uuid.uuid4().hex}"
    grant_id, owner_fid, owner_self, grantee_tok, conn_id = await _grant_for_request(pg_client, tag)
    grantee_fid = await home_family(pg_client, grantee_tok)
    url = f"/connections/{conn_id}/break-glass?family_id={grantee_fid}"
    body = {"member_id": owner_self}
    first, second = await asyncio.wait_for(
        asyncio.gather(
            pg_client.post(url, json=body, headers=_auth(grantee_tok)),
            pg_client.post(url, json=body, headers=_auth(grantee_tok)),
        ),
        timeout=20,
    )
    assert first.status_code == second.status_code == 201, (first.text, second.text)
    assert first.json()["id"] == second.json()["id"]
    pending, alerts = await _pending_and_alerts(grant_id, owner_fid)
    assert pending == [first.json()["id"]]
    assert alerts == 1

    third = await pg_client.post(url, json=body, headers=_auth(grantee_tok))
    assert third.status_code == 201, third.text
    assert third.json()["id"] == first.json()["id"]


async def _set_break_glass(enabled: bool, *, deny_families: list[str] | None = None) -> None:
    from sqlalchemy import select

    from app import db
    from app.models.feature_flag import FeatureFlag

    async with db.SessionLocal() as session:
        row = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "break_glass"))
        if row is None:
            row = FeatureFlag(key="break_glass")
            session.add(row)
        row.default_enabled = enabled
        row.rules = {"deny": {"families": deny_families}} if deny_families else {}
        await session.commit()


async def _grant(client, tok, fid, member_id, conn_id, **extra):
    return await client.post(
        f"/families/{fid}/break-glass-grants",
        json={"member_id": member_id, "connection_id": conn_id, "delay_hours": 0, **extra},
        headers=_auth(tok),
    )


@pytest.mark.asyncio
async def test_break_glass_switch_is_enforced_on_the_server(client):
    """Switching ``break_glass`` off closes create, request, the releasing poll and
    reissue on the server too — not just the client UI. Switching a grant off still works."""
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "f01"
    )
    granted = await _grant(client, owner_tok, owner_fid, owner_self, conn_id)
    assert granted.status_code == 201, granted.text
    grant_id = granted.json()["id"]
    first = await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": owner_self},
        headers=_auth(grantee_tok),
    )
    assert first.status_code == 201, first.text
    polled = await client.get(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}", headers=_auth(grantee_tok)
    )
    assert polled.json()[0]["status"] == "released"
    released_id = polled.json()[0]["id"]

    await _set_break_glass(False)
    off = {"detail": "feature not available"}
    created = await _grant(client, owner_tok, owner_fid, owner_self, conn_id)
    assert (created.status_code, created.json()) == (404, off)
    widened = await client.patch(
        f"/families/{owner_fid}/break-glass-grants/{grant_id}",
        json={"delay_hours": 1},
        headers=_auth(owner_tok),
    )
    assert (widened.status_code, widened.json()) == (404, off)
    requested = await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": owner_self},
        headers=_auth(grantee_tok),
    )
    assert (requested.status_code, requested.json()) == (404, off)
    poll = await client.get(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}", headers=_auth(grantee_tok)
    )
    assert (poll.status_code, poll.json()) == (404, off)
    reissued = await client.post(
        f"/connections/{conn_id}/break-glass/{released_id}/reissue?family_id={grantee_fid}",
        headers=_auth(grantee_tok),
    )
    assert (reissued.status_code, reissued.json()) == (404, off)
    switched_off = await client.patch(
        f"/families/{owner_fid}/break-glass-grants/{grant_id}",
        json={"active": False},
        headers=_auth(owner_tok),
    )
    assert switched_off.status_code == 200, switched_off.text


@pytest.mark.asyncio
async def test_owner_side_switch_off_stops_the_release(client):
    """With the feature off only for the data holder's family, a due request is
    cancelled at the grantee's poll and a new one reads as the one emergency refusal."""
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "f01own"
    )
    assert (await _grant(client, owner_tok, owner_fid, owner_self, conn_id)).status_code == 201
    first = await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": owner_self},
        headers=_auth(grantee_tok),
    )
    assert first.status_code == 201, first.text
    await _set_break_glass(True, deny_families=[owner_fid])
    poll = await client.get(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}", headers=_auth(grantee_tok)
    )
    assert poll.status_code == 200, poll.text
    assert (poll.json()[0]["status"], poll.json()[0]["emergency"]) == ("cancelled", None)
    again = await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": owner_self},
        headers=_auth(grantee_tok),
    )
    assert again.status_code == 404
    assert again.json() == {"detail": "This report is unavailable."}


async def _covered_adult(client, owner_tok, owner_fid, email, *, mail):
    """A co-member adult with their own login and person; returns (token, member_id)."""
    inv = await client.post(
        f"/units/{owner_fid}/invitations",
        json={"email": email, "role": "member", "name": "Grown kid"},
        headers=_auth(owner_tok),
    )
    assert inv.status_code == 201, inv.text
    joined = await complete_invite_signup(
        client,
        mail,
        path="/auth/register-and-accept",
        body={
            "acceptance": valid_acceptance(),
            "token": inv.json()["token"],
            "password": "correct horse battery staple",
            "country": "GB",
        },
    )
    assert joined.status_code == 201, joined.text
    return joined.json()["access_token"], inv.json()["member_id"]


@pytest.mark.asyncio
async def test_admin_cannot_add_another_logins_private_records(client, *, mail):
    """Only the covered login can put their own "Keep private" records in a grant. An
    admin's grant for them is refused with include_private, on create and on edit."""
    owner_tok, owner_fid, _, _, _, conn_id = await _setup(client, "b02priv")
    _, adult = await _covered_adult(
        client, owner_tok, owner_fid, "b02-adult@example.com", mail=mail
    )
    refused = await _grant(client, owner_tok, owner_fid, adult, conn_id, include_private=True)
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "include_private_subject_only"
    plain = await _grant(client, owner_tok, owner_fid, adult, conn_id)
    assert plain.status_code == 201, plain.text
    widened = await client.patch(
        f"/families/{owner_fid}/break-glass-grants/{plain.json()['id']}",
        json={"include_private": True},
        headers=_auth(owner_tok),
    )
    assert widened.status_code == 403, widened.text
    assert widened.json()["detail"]["code"] == "include_private_subject_only"
    # A managed person (no login of their own) is still the admins' to decide for.
    managed = await client.post(
        f"/families/{owner_fid}/members", json={"display_name": "Child"}, headers=_auth(owner_tok)
    )
    allowed = await _grant(
        client, owner_tok, owner_fid, managed.json()["id"], conn_id, include_private=True
    )
    assert allowed.status_code == 201, allowed.text


@pytest.mark.asyncio
async def test_covered_login_sees_vetoes_and_revokes_grants_about_them(client, *, mail):
    """A member-role adult covered by a grant can list it, veto its request and revoke
    it; they see nothing about anyone else's grants."""
    owner_tok, owner_fid, owner_self, grantee_tok, grantee_fid, conn_id = await _setup(
        client, "b02veto"
    )
    adult_tok, adult = await _covered_adult(
        client, owner_tok, owner_fid, "b02-subject@example.com", mail=mail
    )
    about_them = await _grant(client, owner_tok, owner_fid, adult, conn_id, delay_hours=24)
    assert about_them.status_code == 201, about_them.text
    assert (await _grant(client, owner_tok, owner_fid, owner_self, conn_id)).status_code == 201
    listed = await client.get(f"/families/{owner_fid}/break-glass-grants", headers=_auth(adult_tok))
    assert listed.status_code == 200, listed.text
    assert [g["member_id"] for g in listed.json()] == [adult]
    request = await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee_fid}",
        json={"member_id": adult},
        headers=_auth(grantee_tok),
    )
    assert request.status_code == 201, request.text
    incoming = await client.get(
        f"/families/{owner_fid}/break-glass-requests", headers=_auth(adult_tok)
    )
    assert [r["id"] for r in incoming.json()] == [request.json()["id"]]
    vetoed = await client.post(
        f"/families/{owner_fid}/break-glass-requests/{request.json()['id']}/veto",
        headers=_auth(adult_tok),
    )
    assert vetoed.status_code == 200 and vetoed.json()["status"] == "vetoed"
    owner_grant = next(
        g
        for g in (
            await client.get(f"/families/{owner_fid}/break-glass-grants", headers=_auth(owner_tok))
        ).json()
        if g["member_id"] == owner_self
    )
    not_theirs = await client.delete(
        f"/families/{owner_fid}/break-glass-grants/{owner_grant['id']}", headers=_auth(adult_tok)
    )
    assert not_theirs.status_code == 404
    revoked = await client.delete(
        f"/families/{owner_fid}/break-glass-grants/{about_them.json()['id']}",
        headers=_auth(adult_tok),
    )
    assert revoked.status_code == 204, revoked.text
    assert (
        await client.get(f"/families/{owner_fid}/break-glass-grants", headers=_auth(adult_tok))
    ).json() == []
