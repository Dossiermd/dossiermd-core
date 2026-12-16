"""Calendar event output retains linked-resource ownership after an event type edit."""

import pytest

from app.main import app
from app.schemas import EventOut
from app.services.hubs.glance import egress_event
from tests.test_schedule import _auth, _ctx, _date, _event
from tests.test_viewer_permissions import _add_co_member


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
async def test_edited_regimen_event_exposes_its_link_to_family_viewers(client, private, *, mail):
    token, unit_id, self_id = await _ctx(client, f"event-link-{private}@example.com")
    created = await client.post(
        f"/families/{unit_id}/supplements",
        json={
            "member_id": self_id,
            "name": "Scheduled medication",
            "kind": "medication",
            "frequency": "daily",
            "reminder_times": ["08:00"],
            "exclude_from_processing": private,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    supplement = created.json()
    event_id = supplement["reminder_event_id"]
    before = await _event(client, token, unit_id, event_id)
    assert before["supplement_id"] == supplement["id"]

    edited = await client.patch(
        f"/families/{unit_id}/events/{event_id}",
        json={"event_type": "medication"},
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["event_type"] == "medication"
    assert edited.json()["supplement_id"] == supplement["id"]
    assert egress_event(EventOut.model_validate(edited.json())).supplement_id is None

    viewer = await _add_co_member(
        client, token, unit_id, f"event-link-viewer-{private}@example.com", "viewer", mail=mail
    )
    listed = await client.get(f"/families/{unit_id}/supplements", headers=_auth(viewer))
    assert listed.status_code == 200, listed.text
    visible = next(row for row in listed.json() if row["id"] == supplement["id"])
    assert visible["name"] == "Scheduled medication"
    assert visible["exclude_from_processing"] is private
    # Keep-private governs processing/egress, not co-member reads. The event already
    # exposes its title; the operational link identifies a regimen this viewer can read.
    assert await _event(client, viewer, unit_id, event_id) == edited.json()


@pytest.mark.asyncio
async def test_unlinked_event_has_a_nullable_supplement_id(client):
    token, unit_id, self_id = await _ctx(client, "event-unlinked@example.com")
    created = await client.post(
        f"/families/{unit_id}/events",
        json={"member_id": self_id, "title": "Appointment", "scheduled_for": _date(2)},
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    assert created.json()["supplement_id"] is None
    assert (await _event(client, token, unit_id, created.json()["id"]))["supplement_id"] is None


@pytest.mark.parametrize("link", ["supplement_id", "treatment_cycle_id"])
def test_event_links_are_optional_read_only_output_fields(link):
    schemas = app.openapi()["components"]["schemas"]
    output = schemas["EventOut"]
    assert output["properties"][link]["readOnly"] is True
    assert link not in output.get("required", [])
    assert {"type": "null"} in output["properties"][link]["anyOf"]
    assert link not in schemas["EventCreate"]["properties"]
    assert link not in schemas["EventUpdate"]["properties"]
