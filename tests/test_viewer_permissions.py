"""Viewer (read-only role) enforcement, exhaustively.

A spec-driven walker asserts every mutating ``/…{family_id}…`` operation refuses a
viewer with its declared 403 or local 404 — except an extension's retired operations, which
answer every caller the fixed 410 and grant nothing — plus named regressions for the endpoint classes
the walker can't reach:
connection/link endpoints guarded inline (the copy-routine hole), the deliberate
viewer-allowed notification ack/snooze, the invite-role escalation guard, and the
memberships roster/role endpoints.
"""

from __future__ import annotations

import uuid

import pytest

from app.main import app
from tests.account_acceptance import valid_acceptance
from tests.capability_retirement_cases import RETIRED_BODY
from tests.edition import hosted_cases
from tests.invitation_helpers import complete_invite_signup


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": f"{email.split('@')[0]} unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


async def _add_co_member(client, owner_token, unit_id, email, role, *, mail) -> str:
    """Invite someone into the unit with a role and have them join; return their token.

    Under the one-account-one-family model, co-membership is reached by a brand-new
    account via register-and-accept (an existing account joining a second family is a
    409), so the invitee is created *through* the invite rather than registered first.
    """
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
    token = resp.json()["access_token"]
    if role in ("owner", "admin"):
        uid = (await client.get("/me", headers=_auth(token))).json()["id"]
        confirmed = await client.post(
            f"/families/{unit_id}/memberships/{uid}/confirm-role", headers=_auth(owner_token)
        )
        assert confirmed.status_code == 200, confirmed.text
    return token


async def _connect(client, a_token, a_unit, b_token, b_unit) -> str:
    """Request a connection from unit A and have unit B accept; return its id."""
    conn = (
        await client.post(
            f"/units/{a_unit}/connections",
            json={"target_family_id": b_unit},
            headers=_auth(a_token),
        )
    ).json()
    accepted = await client.post(f"/connections/{conn['id']}/accept", headers=_auth(b_token))
    assert accepted.status_code == 200, accepted.text
    return conn["id"]


# ---------------------------------------------------------------------------
# A. Exhaustive walker: every mutating {family_id} operation refuses a viewer.
# ---------------------------------------------------------------------------

# Operations a viewer is deliberately allowed to reach — skipped by the walker.
_WALKER_SKIP = {
    # hubs: a READ — the unsaved tile list is too long for a query string.
    ("post", "/families/{family_id}/members/{member_id}/hub-data"),
    # Self-service departure is allowed for every role; covered below.
    ("post", "/families/{family_id}/leave"),
    # Behind a flag that is off; tests/test_family_key_change.py asks with it on.
    ("post", "/families/{family_id}/key-change"),
    # Read-only POST by design: decrypt-and-preview, creates nothing (viewer-reachable).
    ("post", "/families/{family_id}/documents/{document_id}/extract"),
    ("post", "/families/{family_id}/documents/{document_id}/lab-extract"),
    # Viewer-allowed by design (family-shared bell rows); covered by
    # test_viewer_can_ack_and_snooze_notifications below.
    ("post", "/families/{family_id}/notifications/{notification_id}/read"),
    ("post", "/families/{family_id}/notifications/{notification_id}/snooze"),
}

# Endpoints whose role check is inline in the handler (not a guard dependency), so an
# empty json body would 422 before the check runs — send a schema-valid body instead.
_WALKER_BODY = {
    ("post", "/families/{family_id}/report-schedules"): lambda: {
        "template_id": str(uuid.uuid4()),
        "recipient_email": "synthetic@example.com",
        "cadence": "weekly",
    },
    ("post", "/units/{family_id}/connections"): lambda: {"target_family_id": str(uuid.uuid4())},
    ("patch", "/families/{family_id}/assistant/threads/{thread_id}"): lambda: {"title": "new"},
    ("post", "/families/{family_id}/assistant/chat"): lambda: {"question": "repeat"},
    ("post", "/families/{family_id}/assistant/chat/stream"): lambda: {"question": "repeat"},
}


# Explicit feature/current-actor adapters return local 404, never session rejection.
_POLICY_REFUSALS = {
    ("delete", "/families/{family_id}/assistant/threads/{thread_id}"),
    ("delete", "/families/{family_id}/cycle-logs/{entry_id}"),
    ("delete", "/families/{family_id}/food-estimate/consent"),
    ("delete", "/families/{family_id}/genetic-variants/{variant_id}"),
    ("delete", "/families/{family_id}/hubs/{hub_id}"),
    ("delete", "/families/{family_id}/immunizations/{imm_id}"),
    ("delete", "/families/{family_id}/insurance-claims/{claim_id}"),
    ("delete", "/families/{family_id}/insurance-policies/{policy_id}"),
    ("delete", "/families/{family_id}/meal-photos/{photo_id}"),
    ("delete", "/families/{family_id}/medical-expenses/{expense_id}"),
    ("delete", "/families/{family_id}/pregnancies/{pregnancy_id}"),
    ("delete", "/families/{family_id}/pregnancy-logs/{log_id}"),
    ("delete", "/families/{family_id}/treatment-cycles/{cycle_id}"),
    ("delete", "/families/{family_id}/treatment-cycles/{cycle_id}/reminders"),
    ("patch", "/families/{family_id}/assistant/threads/{thread_id}"),
    ("patch", "/families/{family_id}/cycle-logs"),
    ("patch", "/families/{family_id}/cycle-preference"),
    ("patch", "/families/{family_id}/genetic-variants/{variant_id}"),
    ("patch", "/families/{family_id}/insurance-claims/{claim_id}"),
    ("patch", "/families/{family_id}/insurance-policies/{policy_id}"),
    ("patch", "/families/{family_id}/medical-expenses/{expense_id}"),
    ("patch", "/families/{family_id}/pregnancies/{pregnancy_id}"),
    ("patch", "/families/{family_id}/report-schedules/{schedule_id}"),
    ("patch", "/families/{family_id}/treatment-cycles/{cycle_id}"),
    ("post", "/families/{family_id}/archive/import"),
    ("post", "/families/{family_id}/assistant/chat"),
    ("post", "/families/{family_id}/assistant/chat/stream"),
    ("post", "/families/{family_id}/assistant/threads"),
    ("post", "/families/{family_id}/collections/{collection_id}/share-links"),
    ("post", "/families/{family_id}/cycle-logs"),
    ("post", "/families/{family_id}/documents/{document_id}/share-links"),
    ("post", "/families/{family_id}/exports/import"),
    ("post", "/families/{family_id}/food-estimate"),
    ("post", "/families/{family_id}/food-estimate/consent"),
    ("post", "/families/{family_id}/genetic-variants"),
    ("post", "/families/{family_id}/hubs/{hub_id}/hide"),
    ("post", "/families/{family_id}/hubs/{hub_id}/unhide"),
    ("post", "/families/{family_id}/immunizations"),
    ("post", "/families/{family_id}/insurance-claims"),
    ("post", "/families/{family_id}/insurance-policies"),
    ("post", "/families/{family_id}/integrations/libreview"),
    ("post", "/families/{family_id}/integrations/oauth/{provider}/complete"),
    ("post", "/families/{family_id}/intimacy-log"),
    ("post", "/families/{family_id}/meal-photos"),
    ("post", "/families/{family_id}/measurements/import/preview"),
    ("post", "/families/{family_id}/medical-expenses"),
    ("post", "/families/{family_id}/members/{member_id}/hubs"),
    ("post", "/families/{family_id}/members/{member_id}/intake-links"),
    ("post", "/families/{family_id}/members/{member_id}/report-links"),
    # The review preview carries the same mint authority as the link it precedes.
    ("post", "/families/{family_id}/members/{member_id}/report-preview"),
    ("post", "/families/{family_id}/pregnancies"),
    ("post", "/families/{family_id}/pregnancy-logs"),
    ("post", "/families/{family_id}/report-schedules"),
    ("post", "/families/{family_id}/report-schedules/{schedule_id}/password"),
    ("post", "/families/{family_id}/treatment-cycles"),
    ("post", "/families/{family_id}/treatment-cycles/{cycle_id}/reminders"),
    ("post", "/families/{family_id}/voice-intent"),
    ("post", "/families/{family_id}/voice-intent/apply"),
    ("post", "/families/{family_id}/voice-intent/apply-batch"),
    ("post", "/families/{family_id}/members/{member_id}/report-links/prepare"),
    ("post", "/families/{family_id}/report-links/{link_id}/activate"),
    ("post", "/families/{family_id}/share-links/{link_id}/activate"),
    ("post", "/families/{family_id}/documents/{document_id}/share-links/prepare"),
    ("post", "/families/{family_id}/collections/{collection_id}/share-links/prepare"),
    ("post", "/families/{family_id}/report-schedules/{schedule_id}/runs/prepare"),
    ("post", "/families/{family_id}/report-schedules/{schedule_id}/runs/{run_id}/activate"),
    ("post", "/families/{family_id}/breakglass/grants/{grant_id}/snapshot/prepare"),
    ("put", "/families/{family_id}/cycle-preference"),
    ("put", "/families/{family_id}/hubs/{hub_id}"),
}


# An extension's retired operations answer the fixed 410 for every role.
_HOSTED = hosted_cases("viewer_permission_cases")
RETIRED_OPERATIONS: set[tuple[str, str]] = _HOSTED.RETIRED_OPERATIONS if _HOSTED else set()


@pytest.mark.asyncio
async def test_every_family_mutation_is_viewer_403(client, *, mail):
    owner, unit, _self_id = await _ctx(client, "walker-owner@example.com")
    viewer = await _add_co_member(
        client, owner, unit, "walker-viewer@example.com", "viewer", mail=mail
    )

    # The LIVE spec (not the committed openapi.json) so new endpoints are always walked.
    spec = app.openapi()
    walked = 0
    retired_seen = set()
    for path, ops in spec["paths"].items():
        # The operator console is another realm: a patient's token is a 401 there.
        if "{family_id}" not in path or path.startswith("/admin/"):
            continue
        for method in ("post", "put", "patch", "delete"):
            op = ops.get(method)
            if op is None or (method, path) in _WALKER_SKIP:
                continue
            # Real family id; every other path param gets a random UUID (also a
            # perfectly plausible value for the few plain-string params).
            url = path.replace("{family_id}", unit)
            for param in {p.split("}")[0] for p in url.split("{")[1:]}:
                url = url.replace("{" + param + "}", str(uuid.uuid4()))

            # Guard dependencies resolve before field-level validation, so any
            # *parseable* body is enough for the authority refusal to win over a 422.
            kwargs: dict = {}
            content = op.get("requestBody", {}).get("content", {})
            if (method, path) in _WALKER_BODY:
                kwargs["json"] = _WALKER_BODY[(method, path)]()
            elif "application/json" in content:
                kwargs["json"] = {}
            elif "multipart/form-data" in content:
                kwargs["files"] = {"file": ("x.txt", b"hello", "text/plain")}

            resp = await client.request(method.upper(), url, headers=_auth(viewer), **kwargs)
            # These use local 404 authority refusals on these writes; native clients
            # classify JSON 403 as session rejection and would erase their offline vault.
            local_refusal = (
                method.upper() == "POST"
                and path
                in {
                    "/families/{family_id}/measurements",
                    "/families/{family_id}/measurements/batch",
                    "/families/{family_id}/measurements/import",
                    "/families/{family_id}/measurements/import/{run_id}/commit",
                    "/families/{family_id}/profile-sync",
                    "/units/{family_id}/connections",
                    "/units/{family_id}/connection-code",
                    "/families/{family_id}/members/{member_id}/move-out",
                }
            ) or (method.upper(), path) in {
                ("DELETE", "/families/{family_id}/measurements"),
                ("DELETE", "/families/{family_id}/measurements/{measurement_id}"),
                ("DELETE", "/families/{family_id}/integrations/{integration_id}"),
                ("POST", "/families/{family_id}/integrations/{integration_id}/sync"),
                ("POST", "/families/{family_id}/assistant/threads"),
                ("PATCH", "/families/{family_id}/assistant/threads/{thread_id}"),
                ("DELETE", "/families/{family_id}/assistant/threads/{thread_id}"),
                ("POST", "/families/{family_id}/assistant/chat"),
                ("POST", "/families/{family_id}/assistant/chat/stream"),
                ("DELETE", "/units/{family_id}/connection-code"),
                # Intake review answers a non-admin "submission not found".
                ("POST", "/families/{family_id}/intake-submissions/{submission_id}/apply"),
                ("POST", "/families/{family_id}/intake-submissions/{submission_id}/reject"),
            }
            local_refusal |= (method, path) in _POLICY_REFUSALS
            operation = (method, path)
            if operation in RETIRED_OPERATIONS:
                assert resp.status_code == 410
                assert resp.json() == RETIRED_BODY
                assert resp.headers["cache-control"] == "no-store"
                assert "location" not in resp.headers
                retired_seen.add(operation)
                walked += 1
                continue
            assert resp.status_code == (404 if local_refusal else 403), (
                f"{method.upper()} {path} let a viewer through: {resp.status_code} {resp.text}"
            )
            if (method, path) in _POLICY_REFUSALS:
                assert resp.json() == {"detail": "feature not available"}
            if path == "/units/{family_id}/connection-code":
                assert resp.json() == {"detail": "connection not found"}
                assert (await client.get("/me", headers=_auth(viewer))).status_code == 200
            walked += 1

    # Guard against a spec-shape change silently walking nothing.
    assert walked > 80, f"walker only found {walked} mutating family operations"
    assert retired_seen == RETIRED_OPERATIONS


# ---------------------------------------------------------------------------
# B. Named regressions.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("stays", ["everything", "nothing"])
@pytest.mark.parametrize("take_copy", [False, True])
async def test_viewer_can_leave_family(client, stays, take_copy, *, mail):
    owner, unit, _ = await _ctx(client, "leave-owner@example.com")
    viewer = await _add_co_member(
        client, owner, unit, "leave-viewer@example.com", "member", mail=mail
    )
    person = await client.post(
        f"/families/{unit}/members", json={"display_name": "Viewer"}, headers=_auth(owner)
    )
    assert person.status_code == 201, person.text
    from tests.claim_helpers import authorize_claim

    grant = await authorize_claim(
        client, mail, viewer, unit, person.json()["id"], issuer=owner, adult_year=1990
    )
    claimed = await client.post(
        f"/families/{unit}/members/{person.json()['id']}/claim-self",
        headers=_auth(viewer),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text
    viewer_id = (await client.get("/me", headers=_auth(viewer))).json()["id"]
    demoted = await client.patch(
        f"/families/{unit}/memberships/{viewer_id}", json={"role": "viewer"}, headers=_auth(owner)
    )
    assert demoted.status_code == 200, demoted.text
    response = await client.post(
        f"/families/{unit}/leave",
        json={"stays": stays, "take_copy": take_copy, "password": "correct horse battery staple"},
        headers=_auth(viewer),
    )
    assert response.status_code == 202, response.text
    assert (await client.get(f"/families/{unit}/members", headers=_auth(viewer))).status_code == 403
    if take_copy:
        assert (
            await client.get(
                f"/families/{response.json()['copy_family_id']}/members", headers=_auth(viewer)
            )
        ).status_code == 200


@pytest.mark.asyncio
async def test_viewer_can_ack_and_snooze_notifications(client, tick_reminders, *, mail):
    """The deliberate exception: viewers may acknowledge/snooze the shared bell."""
    import datetime

    owner, unit, self_id = await _ctx(client, "bell-owner@example.com")
    viewer = await _add_co_member(
        client, owner, unit, "bell-viewer@example.com", "viewer", mail=mail
    )

    await client.post(
        f"/families/{unit}/events",
        json={
            "member_id": self_id,
            "event_type": "vaccination",
            "title": "Flu shot",
            "scheduled_for": (datetime.date.today() + datetime.timedelta(days=2)).isoformat(),
            "reminder_days_before": 7,
        },
        headers=_auth(owner),
    )
    await tick_reminders()
    notifs = (await client.get(f"/families/{unit}/notifications", headers=_auth(viewer))).json()
    assert len(notifs) == 1
    nid = notifs[0]["id"]

    read = await client.post(f"/families/{unit}/notifications/{nid}/read", headers=_auth(viewer))
    assert read.status_code == 204
    snooze = await client.post(
        f"/families/{unit}/notifications/{nid}/snooze?minutes=60", headers=_auth(viewer)
    )
    assert snooze.status_code == 204


@pytest.mark.asyncio
async def test_viewer_cannot_use_connection_endpoints(client, *, mail):
    """The /connections/* endpoints live outside the {family_id} walker bucket and are
    guarded inline — the exact class that had the copy-routine hole."""
    o1_token, unit1, self1 = await _ctx(client, "conn-o1@example.com")
    o2_token, unit2, _ = await _ctx(client, "conn-o2@example.com")
    conn = await _connect(client, o1_token, unit1, o2_token, unit2)

    # O2 shares a routine over the connection.
    made = await client.post(
        f"/families/{unit2}/workout-routines",
        json={
            "name": "Push",
            "shared": True,
            "exercises": [
                {
                    "name": "Bench Press",
                    "measurement_type": "weight_reps",
                    "sets": [{"set_type": "working", "weight": 60, "reps": 5}],
                }
            ],
        },
        headers=_auth(o2_token),
    )
    assert made.status_code == 201, made.text
    routine_id = made.json()["id"]

    viewer = await _add_co_member(
        client, o1_token, unit1, "conn-viewer@example.com", "viewer", mail=mail
    )
    member = await _add_co_member(
        client, o1_token, unit1, "conn-member@example.com", "member", mail=mail
    )

    # Copy-routine creates a routine in the caller's family: viewer 403, member OK.
    blocked = await client.post(
        f"/connections/{conn}/copy-routine",
        json={"routine_id": routine_id},
        headers=_auth(viewer),
    )
    assert blocked.status_code == 403, blocked.text
    copied = await client.post(
        f"/connections/{conn}/copy-routine",
        json={"routine_id": routine_id},
        headers=_auth(member),
    )
    assert copied.status_code == 201, copied.text

    # The other inline-guarded connection actions are admin-gated: local 404s preserve viewer sessions.
    propose = await client.post(
        f"/connections/{conn}/links", json={"member_id": self1}, headers=_auth(viewer)
    )
    assert propose.status_code == 404
    assert (
        await client.post(f"/connections/{conn}/accept", headers=_auth(viewer))
    ).status_code == 404
    assert (
        await client.post(f"/connections/{conn}/reject", headers=_auth(viewer))
    ).status_code == 404
    assert (
        await client.post(f"/connections/{conn}/revoke", headers=_auth(viewer))
    ).status_code == 404


@pytest.mark.asyncio
async def test_admin_cannot_invite_owner(client, *, mail):
    """The invite path enforces the same 'only an owner grants ownership' rule as
    update_membership — an admin can't mint an owner login via an invitation."""
    owner, unit, _ = await _ctx(client, "invrole-owner@example.com")
    admin = await _add_co_member(
        client, owner, unit, "invrole-admin@example.com", "admin", mail=mail
    )

    blocked = await client.post(
        f"/units/{unit}/invitations",
        json={"email": "new-owner@example.com", "role": "owner"},
        headers=_auth(admin),
    )
    assert blocked.status_code == 403
    assert "only an owner can grant ownership" in blocked.text

    allowed = await client.post(
        f"/units/{unit}/invitations",
        json={"email": "new-owner@example.com", "role": "owner"},
        headers=_auth(owner),
    )
    assert allowed.status_code == 201, allowed.text


@pytest.mark.asyncio
async def test_memberships_roster_and_role_management(client, *, mail):
    owner, unit, _ = await _ctx(client, "roster-owner@example.com")
    admin = await _add_co_member(
        client, owner, unit, "roster-admin@example.com", "admin", mail=mail
    )
    await _add_co_member(client, owner, unit, "roster-member@example.com", "member", mail=mail)

    roster = await client.get(f"/families/{unit}/memberships", headers=_auth(owner))
    assert roster.status_code == 200
    rows = roster.json()
    by_email = {r["email"]: r for r in rows}
    assert set(by_email) == {
        "roster-owner@example.com",
        "roster-admin@example.com",
        "roster-member@example.com",
    }
    assert by_email["roster-owner@example.com"]["role"] == "owner"
    assert by_email["roster-admin@example.com"]["role"] == "admin"
    assert by_email["roster-member@example.com"]["role"] == "member"
    assert by_email["roster-owner@example.com"]["is_self"] is True
    assert all("user_id" in r and "display_name" in r for r in rows)

    member_uid = by_email["roster-member@example.com"]["user_id"]
    owner_uid = by_email["roster-owner@example.com"]["user_id"]

    # An admin can demote a member to viewer…
    patched = await client.patch(
        f"/families/{unit}/memberships/{member_uid}",
        json={"role": "viewer"},
        headers=_auth(admin),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["role"] == "viewer"

    # …but only an owner can grant ownership.
    blocked = await client.patch(
        f"/families/{unit}/memberships/{member_uid}",
        json={"role": "owner"},
        headers=_auth(admin),
    )
    assert blocked.status_code == 403

    # An admin cannot demote or remove an owner, including the last owner.
    demote_owner = await client.patch(
        f"/families/{unit}/memberships/{owner_uid}",
        json={"role": "member"},
        headers=_auth(admin),
    )
    assert demote_owner.status_code == 403
    remove_owner = await client.delete(
        f"/families/{unit}/memberships/{owner_uid}", headers=_auth(admin)
    )
    assert remove_owner.status_code == 403

    # An admin can revoke an ordinary co-member's login access.
    removed = await client.delete(
        f"/families/{unit}/memberships/{member_uid}", headers=_auth(admin)
    )
    assert removed.status_code == 204
    after = (await client.get(f"/families/{unit}/memberships", headers=_auth(owner))).json()
    assert "roster-member@example.com" not in {r["email"] for r in after}


@pytest.mark.asyncio
async def test_owner_invitation_resend_and_cancel_require_owner(client, *, mail):
    owner, unit, _ = await _ctx(client, "manage-invite-owner@example.com")
    admin = await _add_co_member(
        client, owner, unit, "manage-invite-admin@example.com", "admin", mail=mail
    )
    invite = await client.post(
        f"/units/{unit}/invitations",
        json={"email": "next-owner@example.com", "role": "owner"},
        headers=_auth(owner),
    )
    assert invite.status_code == 201, invite.text
    path = f"/units/{unit}/invitations/{invite.json()['id']}"
    assert (await client.post(f"{path}/resend", headers=_auth(admin))).status_code == 403
    assert (await client.delete(path, headers=_auth(admin))).status_code == 403
    resent = await client.post(f"{path}/resend", headers=_auth(owner))
    assert resent.status_code == 200, resent.text
    assert resent.json()["token"] and resent.json()["token"] != invite.json()["token"]
    assert (await client.delete(path, headers=_auth(owner))).status_code == 204


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["owner", "admin", "member"])
@pytest.mark.parametrize("action", ["patch", "delete", "move-out"])
async def test_membership_target_rank(client, role, action, *, mail):
    owner, unit, _ = await _ctx(client, "rank-owner@example.com")
    admin = await _add_co_member(client, owner, unit, "rank-admin@example.com", "admin", mail=mail)
    target = await _add_co_member(client, owner, unit, "rank-target@example.com", role, mail=mail)
    uid = (await client.get("/me", headers=_auth(target))).json()["id"]
    person = await client.post(
        f"/families/{unit}/members",
        json={"display_name": "Target"},
        headers=_auth(owner),
    )
    mid = person.json()["id"]
    from tests.claim_helpers import authorize_claim

    grant = await authorize_claim(client, mail, target, unit, mid, issuer=owner, adult_year=1990)
    # Claim while confirmed member-or-higher, as every tested target is.
    claimed = await client.post(
        f"/families/{unit}/members/{mid}/claim-self",
        headers=_auth(target),
        json={"grant_token": grant["token"]},
    )
    assert claimed.status_code == 200, claimed.text

    async def change(actor):
        path = f"/families/{unit}/memberships/{uid}"
        if action == "patch":
            return await client.patch(path, json={"role": "viewer"}, headers=_auth(actor))
        if action == "delete":
            return await client.delete(path, headers=_auth(actor))
        return await client.post(
            f"/families/{unit}/members/{mid}/move-out",
            json={"create_connection": False, "password": "correct horse battery staple"},
            headers=_auth(actor),
        )

    if action == "move-out":
        for actor in (admin, owner):
            refused = await change(actor)
            assert refused.status_code == 409, refused.text
            assert refused.json()["detail"]["code"] == "person_has_login"
        response = await change(target)
        assert response.status_code == 200, response.text
    else:
        response = await change(admin)
        expected = 204 if action == "delete" else 200
        if role in ("owner", "admin"):
            assert response.status_code == 403, response.text
            assert (
                response.json()["detail"]
                == "Only an owner can change another owner's or admin's access."
            )
            response = await change(owner)
        assert response.status_code == expected, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("unavailable", ["inactive", "pending"])
async def test_last_owner_move_out_ignores_unavailable_owner(client, unavailable, *, mail):
    import datetime

    from app import db
    from app.models.erasure import ErasureRequest
    from app.models.user import User

    owner, unit, self_id = await _ctx(client, "last-active-owner@example.com")
    other = await _add_co_member(
        client, owner, unit, "unavailable-owner@example.com", "owner", mail=mail
    )
    uid = (await client.get("/me", headers=_auth(other))).json()["id"]
    async with db.SessionLocal() as session:
        if unavailable == "inactive":
            (await session.get(User, uuid.UUID(uid))).is_active = False
        else:
            now = datetime.datetime.now(datetime.UTC)
            session.add(
                ErasureRequest(
                    scope="login",
                    target_user_id=uuid.UUID(uid),
                    requested_via="self",
                    accepted_at=now,
                    next_attempt_at=now,
                )
            )
        await session.commit()
    response = await client.post(
        f"/families/{unit}/members/{self_id}/move-out",
        json={"create_connection": False, "password": "correct horse battery staple"},
        headers=_auth(owner),
    )
    assert response.status_code == 409, response.text
