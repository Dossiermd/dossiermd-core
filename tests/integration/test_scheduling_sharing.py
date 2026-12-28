"""Critical paths: scheduling & sharing — calendar/events, notifications, triggers,
record sharing, document share links, physician report links + builder, break-glass,
caregiver overview, intake, and global search.

One happy path per feature (deep edge cases live in the per-feature test_*.py). Every
test drives the REAL ASGI app over the in-memory SQLite harness (``tests/conftest.py``).

Features covered:
  1. Calendar events / schedule  — create → list (decrypted) → complete + recurring roll-forward
  2. Notifications               — an in-window event surfaces a reminder after the worker tick
  3. Triggers                    — condition-pack catalog + the case-crossover analysis endpoint
  4. Sharing (SharedRecord)      — share a record over an accepted connection; recipient reads it
  5. Document share links        — mint a password-protected link; public fetch round-trips bytes
  6. Report links + builder      — authenticated report assembly + public report viewer (opened handle)
  7. Break-glass                 — grant → request → post-window release with a report link
  8. Caregiver                   — the per-member caregiver overview endpoint
  9. Intake                      — mint an intake link + public submit → a pending submission
 10. Search                      — a named person + record surface as global-search hits
"""

from __future__ import annotations

import datetime

import pytest

from tests.capability_client import (
    document_content,
    document_meta,
    fragment_token,
    intake_submit,
    report_content,
)
from tests.event_helpers import resolve_body
from tests.integration.helpers import add_member, register
from tests.record_share_helpers import read_share, share_with
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
    mint_report_link,
)

pytestmark = pytest.mark.usefixtures("enforced_mode")


def _date(offset_days: int) -> str:
    return (datetime.date.today() + datetime.timedelta(days=offset_days)).isoformat()


async def accept_connection(client, a, b) -> str:
    """A requests a two-sided connection to B; B accepts. Returns the connection id."""
    req = await client.post(
        f"/units/{a.family_id}/connections",
        json={"target_family_id": b.family_id},
        headers=a.h,
    )
    assert req.status_code == 201, req.text
    conn_id = req.json()["id"]
    accept = await client.post(f"/connections/{conn_id}/accept", headers=b.h)
    assert accept.status_code == 200, accept.text
    return conn_id


async def hereditary_record(
    client, ctx, member_id: str, title: str = "Huntington's disease"
) -> str:
    r = await client.post(
        f"/families/{ctx.family_id}/records",
        json={
            "member_id": member_id,
            "record_type": "condition",
            "title": title,
            "body": "Confirmed genetic diagnosis.",
            "is_hereditary": True,
            "inheritance_pattern": "autosomal_dominant",
        },
        headers=ctx.h,
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


# --- 1. Calendar events / schedule ---------------------------------------------------


@pytest.mark.asyncio
async def test_calendar_event_create_list_complete(client):
    """schedule.py: create an event → it lists (title decrypted) → complete it; a recurring
    event rolls forward into a fresh next occurrence on completion."""
    ctx = await register(client)
    # One-off appointment.
    r = await client.post(
        f"/families/{ctx.family_id}/events",
        json={
            "member_id": ctx.self_member_id,
            "event_type": "appointment",
            "title": "GP appointment",
            "scheduled_for": _date(5),
            "reminder_days_before": 14,
        },
        headers=ctx.h,
    )
    assert r.status_code == 201, r.text
    event_id = r.json()["id"]

    events = (await client.get(f"/families/{ctx.family_id}/events", headers=ctx.h)).json()
    assert any(e["title"] == "GP appointment" for e in events)  # decrypted on read

    done = await client.post(
        f"/families/{ctx.family_id}/events/{event_id}/resolve",
        json=await resolve_body(event_id),
        headers=ctx.h,
    )
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "completed"

    # A yearly recurring event spawns its next occurrence when completed.
    created = (
        await client.post(
            f"/families/{ctx.family_id}/events",
            json={
                "member_id": ctx.self_member_id,
                "event_type": "screening",
                "title": "Annual eye test",
                "scheduled_for": _date(0),
                "recurrence_interval": 1,
                "recurrence_unit": "year",
            },
            headers=ctx.h,
        )
    ).json()
    nxt = (
        await client.post(
            f"/families/{ctx.family_id}/events/{created['id']}/resolve",
            json=await resolve_body(created["id"]),
            headers=ctx.h,
        )
    ).json()
    assert nxt["id"] != created["id"] and nxt["status"] == "scheduled"
    assert nxt["title"] == "Annual eye test"  # re-encrypted under the new row


# --- 2. Notifications ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_notification_reminder_surfaces_after_tick(client, tick_reminders):
    """schedule.py: an event due inside its reminder window surfaces a bell notification
    once the worker's reminder tick runs; the list read decrypts its title."""
    ctx = await register(client)
    await client.post(
        f"/families/{ctx.family_id}/events",
        json={
            "member_id": ctx.self_member_id,
            "event_type": "vaccination",
            "title": "MMR booster",
            "scheduled_for": _date(3),
            "reminder_days_before": 7,
        },
        headers=ctx.h,
    )
    await tick_reminders()  # the worker cron generates due reminders
    notifs = (await client.get(f"/families/{ctx.family_id}/notifications", headers=ctx.h)).json()
    assert len(notifs) == 1
    assert notifs[0]["title"] == "MMR booster"
    assert notifs[0]["read"] is False


# --- 3. Triggers ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trigger_catalog_and_analysis(client):
    """triggers.py: the Tier-0 condition-pack catalog lists migraine, and the case-crossover
    analysis endpoint runs server-side (locked progress state before enough attacks)."""
    ctx = await register(client)
    cat = await client.get(f"/families/{ctx.family_id}/condition-pack-catalog", headers=ctx.h)
    assert cat.status_code == 200, cat.text
    assert "migraine" in {p["key"] for p in cat.json()["packs"]}

    analysis = await client.get(
        f"/families/{ctx.family_id}/members/{ctx.self_member_id}/trigger-analysis?pack=migraine",
        headers=ctx.h,
    )
    assert analysis.status_code == 200, analysis.text
    body = analysis.json()
    assert body["pack"] == "migraine"
    assert body["status"] == "locked"  # no episodes logged yet
    assert body["attacks_logged"] == 0


# --- 4. Sharing (SharedRecord) -------------------------------------------------------


@pytest.mark.asyncio
async def test_share_record_over_connection(client):
    """sharing.py: over an accepted connection A shares a record with B; B reads it decrypted
    with provenance, using only B's own key (per-share CEK re-wrapped under each unit's DEK)."""
    a = await register(client, "share-a@example.com")
    b = await register(client, "share-b@example.com")
    await accept_connection(client, a, b)
    record_id = await hereditary_record(client, a, a.self_member_id)

    shared = await share_with(record_id, b.family_id)
    assert shared.status_code == 201, shared.text
    shared_id = shared.json()["id"]

    content = await read_share(b.family_id, shared_id)
    assert content.status_code == 200, content.text
    data = content.json()
    assert data["title"] == "Huntington's disease"
    assert data["is_hereditary"] is True


# --- 5. Document share links ---------------------------------------------------------


@pytest.mark.asyncio
async def test_document_share_link_public_view(client):
    """documents.py + public.py: mint a password-protected share link for a document; the public
    handle read needs the password, then serves the decrypted bytes inline."""
    ctx = await register(client)
    doc_bytes = b"%PDF-1.4 a lab report a physician should see"
    up = await client.post(
        f"/families/{ctx.family_id}/documents",
        data={"member_id": ctx.self_member_id, "document_type": "lab_report"},
        files={"file": ("labs.pdf", doc_bytes, "application/pdf")},
        headers=ctx.h,
    )
    assert up.status_code == 201, up.text
    doc_id = up.json()[0]["id"]

    link = (
        await client.post(
            f"/families/{ctx.family_id}/documents/{doc_id}/share-links",
            json={"expires_in_days": 14},  # password_protect defaults on
            headers=ctx.h,
        )
    ).json()
    token = link["token"]
    password = link["password"]
    assert link["password_protected"] is True and password

    # Meta gate: no PHI, says a password is required.
    meta = await document_meta(client, token)
    assert meta.status_code == 200 and meta.json()["requires_password"] is True

    # Without the password → 401; with it → the sealed copy, which the reader's browser opens.
    assert (await document_content(client, token)).status_code == 401
    view = await document_content(client, token, password=password)
    assert view.status_code == 200, view.text
    assert view.content == doc_bytes
    assert view.headers["content-disposition"].startswith("attachment")


# --- 6. Report links + builder -------------------------------------------------------


@pytest.mark.asyncio
async def test_report_builder_and_public_link(client):
    """reports.py + members.py + public.py: assemble a member report for the signed-in user,
    then mint a public report link and fetch the same assembled report through its opened handle."""
    ctx = await register(client)
    # Authenticated builder (no link minted).
    rep = await client.get(
        f"/families/{ctx.family_id}/members/{ctx.self_member_id}/report", headers=ctx.h
    )
    assert rep.status_code == 200, rep.text
    assert rep.json()["profile"]["name"]

    # Mint a public report link (password off for a clean anonymous fetch).
    link = await mint_report_link(
        client,
        ctx.family_id,
        ctx.self_member_id,
        {"sections": ["profile"], "password_protect": False},
        ctx.h,
    )
    assert link.status_code == 201, link.text
    token = link.json()["token"]

    public = await report_content(client, token)
    assert public.status_code == 200, public.text
    assert public.json()["profile"]["name"]


# --- 7. Break-glass ------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("patient_hsm")
async def test_break_glass_grant_request_release(client):
    """breakglass.py: the owner pre-authorises a grant to a connected unit; the grantee requests
    emergency access; with a zero-hour window the grantee's poll releases a report link."""
    owner = await register(client, "bg-owner@example.com")
    grantee = await register(client, "bg-grantee@example.com")
    conn_id = await accept_connection(client, owner, grantee)

    grant = await client.post(
        f"/families/{owner.family_id}/break-glass-grants",
        json={
            "member_id": owner.self_member_id,
            "connection_id": conn_id,
            "sections": ["profile", "records"],
            "delay_hours": 0,
        },
        headers=owner.h,
    )
    assert grant.status_code == 201, grant.text

    req = await client.post(
        f"/connections/{conn_id}/break-glass?family_id={grantee.family_id}",
        json={"member_id": owner.self_member_id, "reason": "hospitalised"},
        headers=grantee.h,
    )
    assert req.status_code == 201, req.text
    assert req.json()["status"] == "pending"

    # The grantee polls: the zero-hour window has elapsed → released with a report URL.
    outgoing = (
        await client.get(
            f"/connections/{conn_id}/break-glass?family_id={grantee.family_id}", headers=grantee.h
        )
    ).json()
    assert outgoing[0]["status"] == "released"
    # The capability rides the URL fragment (never sent to a server), not a path segment.
    assert outgoing[0]["url"] and "/report#token=" in outgoing[0]["url"]


# --- 8. Caregiver --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_caregiver_overview(client):
    """caregiver.py: the caregiver overview returns a per-member health pulse (Tier-0 counts +
    decrypted lab flags) for everyone in the unit, including the caller's own person."""
    ctx = await register(client)
    r = await client.get(f"/families/{ctx.family_id}/caregiver/overview", headers=ctx.h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["generated_on"]
    assert any(m["is_self"] for m in body["members"])


# --- 9. Intake -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_intake_link_and_public_submit(client):
    """intake.py + public.py: mint a capability link for a managed person; an unauthenticated
    third party submits a health history through the intake handle, landing a PENDING review item."""
    ctx = await register(client)
    person = await add_member(client, ctx, "Grandma Jo")

    link = await client.post(
        f"/families/{ctx.family_id}/members/{person}/intake-links",
        json={"password_protect": False},
        headers=ctx.h,
    )
    assert link.status_code == 201, link.text
    raw_token = fragment_token(link.json()["url"])

    submit = await intake_submit(
        client,
        raw_token,
        {"answers": {"conditions": [{"label": "Hypertension", "display": "Hypertension"}]}},
    )
    assert submit.status_code == 200, submit.text
    assert submit.json() == {"ok": True}

    pending = (
        await client.get(
            f"/families/{ctx.family_id}/intake-submissions?status=pending", headers=ctx.h
        )
    ).json()
    assert len(pending) == 1
    assert pending[0]["status"] == "pending"
    assert pending[0]["source"] == "link"
    # The review list is metadata-only; the answers come from the per-row detail.
    assert "summary" not in pending[0] and "answers" not in pending[0]
    detail = await client.get(
        f"/families/{ctx.family_id}/intake-submissions/{pending[0]['id']}", headers=ctx.h
    )
    assert detail.status_code == 200, detail.text
    assert len(detail.json()["answers"]["conditions"]) == 1


# --- 10. Search ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_search_finds_person_and_record(client):
    """search.py: a Tier-0 person name matches in SQL and an encrypted record title matches
    via the warm per-family index — both surface as global-search hits."""
    ctx = await register(client)
    await add_member(client, ctx, "Zephyrina")
    r = await client.post(
        f"/families/{ctx.family_id}/records",
        json={
            "member_id": ctx.self_member_id,
            "record_type": "condition",
            "title": "Hypertension",
            "occurred_on": "2024-01-01",
        },
        headers=ctx.h,
    )
    assert r.status_code == 201, r.text

    people = (await client.get(f"/families/{ctx.family_id}/search?q=zephyr", headers=ctx.h)).json()
    assert any(h["kind"] == "member" and h["title"] == "Zephyrina" for h in people["hits"])

    records = (
        await client.get(f"/families/{ctx.family_id}/search?q=hyperten", headers=ctx.h)
    ).json()
    assert any(h["kind"] == "record" and h["title"] == "Hypertension" for h in records["hits"])
