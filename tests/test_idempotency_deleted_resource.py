"""A form key whose first result was deleted since creates again.

The receipt outlives the row by up to seven days. A form that kept its key would otherwise
answer 404 to a valid save. ``tests/test_create_adoption.py`` and ``tests/test_upload_receipts.py``
cover the single-resource creates and the uploads; the other kinds, the kinds that must keep
replaying, and the concurrent retry are here."""

from __future__ import annotations

import ast
import asyncio
import datetime
import pathlib
import uuid

import pytest
from sqlalchemy import func, select

from app import db
from app.models.idempotency import IdempotencyKey
from app.services.idempotency import FORM_KINDS
from tests.test_idempotency import _auth, _ctx, _idem
from tests.test_idempotency_more_forms import _cycle_body, _dose_body, _panel_body, _upload, _zip
from tests.test_schedule import _enable_treatments_for_family

# Form kinds that never create again, each with the reason. Any other kind passes its model as
# ``resource`` to ``reserve``.
KEEPS_REPLAYING = {
    "member": "a stale retry must not bring back an erased person",
    "supplement": "also an offline-queue kind: a late replay must not restart a medication",
    "invitation": "it creates a person and sends an email, and both outlive the invitation",
    "intake_local": "the records it applied outlive the submission",
    "report_schedule": "a stale retry must not restart sending reports outside the family",
    "collection": "deleting a collection can keep its files",
    "hub": "showing a hidden hub again deletes its row while the hub lives on",
    "event_resolve": "not a create",
    "supply_stock": "not a create",
    "supplement_edit": "not a create",
    "mcp_token": "a repeat always makes a new token, and ends the one whose answer was lost",
    "voice_apply": "answers without reading the row again",
    "voice_apply_batch": "answers without reading the row again",
    "food_entry_batch": "the receipt names the person, not a created row",
}


def test_every_form_kind_creates_again_or_says_why_not():
    creates_again: set[str] = set()
    root = pathlib.Path(__file__).resolve().parents[1] / "app" / "api"
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for function in ast.walk(tree):
            if not isinstance(function, ast.AsyncFunctionDef):
                continue
            reserves = [
                node
                for node in ast.walk(function)
                if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "reserve"
            ]
            kinds = [
                node.args[0].value
                for node in ast.walk(function)
                if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "form_endpoint"
            ]
            if reserves and any(k.arg == "resource" for k in reserves[0].keywords):
                assert len(reserves) == len(kinds) == 1, (path, function.name)
                creates_again.add(kinds[0])
    assert creates_again == FORM_KINDS - KEEPS_REPLAYING.keys()


async def _created(client, token, family, member, kind) -> tuple[str, dict]:
    """The create URL and body of one kind."""
    today = datetime.date.today()
    if kind == "record":
        body = {"member_id": member, "record_type": "condition", "title": "Fictional asthma"}
        return "records", body
    if kind == "event":
        day = (today + datetime.timedelta(days=3)).isoformat()
        return "events", {"member_id": member, "title": "Fictional visit", "scheduled_for": day}
    if kind == "relationship":
        child = await client.post(
            f"/families/{family}/members", json={"display_name": "Robin"}, headers=_auth(token)
        )
        assert child.status_code == 201, child.text
        return "relationships", {
            "from_member_id": member,
            "to_member_id": child.json()["id"],
            "relation_type": "parent",
        }
    if kind == "treatment_cycle":
        await _enable_treatments_for_family(family)
        return "treatment-cycles", _cycle_body(member)
    if kind == "lab_panel":
        return "lab-panels", _panel_body(member)
    if kind == "immunization":
        return "immunizations", _dose_body(member)
    assert kind == "assessment"
    return "assessments", {
        "member_id": member,
        "questionnaire_key": "mrc",
        "taken_on": "2026-10-13",
        "answers": {"q1": 2},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "record",
        "event",
        "relationship",
        "treatment_cycle",
        "lab_panel",
        "immunization",
        "assessment",
    ],
)
async def test_create_delete_create_with_one_key_makes_a_new_item(client, kind):
    token, family, member = await _ctx(client, f"deleted-{kind}@example.com")
    suffix, body = await _created(client, token, family, member, kind)
    url = f"/families/{family}/{suffix}"
    headers = _idem(token, f"deleted-{kind}-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.json()["id"] == first.json()["id"]

    gone = await client.delete(f"{url}/{first.json()['id']}", headers=_auth(token))
    assert gone.status_code in (200, 204), gone.text
    again = await client.post(url, json=body, headers=headers)
    assert again.status_code == 201, again.text
    assert again.json()["id"] != first.json()["id"]
    # The new item's own receipt: one more retry replays it.
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == again.json()["id"]


@pytest.mark.asyncio
async def test_a_deleted_document_is_stored_again_but_a_bundle_is_not(client):
    """A receipt names a bundle's first file only. The others may still be stored, so a bundle's
    key never stores them a second time."""
    token, family, member = await _ctx(client, "deleted-document@example.com")
    url = f"/families/{family}/documents"
    letter = ("letter.pdf", b"%PDF-1.4 letter", "application/pdf")
    headers = _idem(token, "deleted-document-0001")
    first = await _upload(client, headers, family, member, *letter)
    assert first.status_code == 201, first.text
    first_id = first.json()[0]["id"]
    assert (await client.delete(f"{url}/{first_id}", headers=_auth(token))).status_code == 204
    again = await _upload(client, headers, family, member, *letter)
    assert again.status_code == 201, again.text
    assert again.json()[0]["id"] != first_id

    bundle = ("b.zip", _zip({"a.txt": b"one", "b.txt": b"two"}), "application/zip")
    headers = _idem(token, "deleted-document-0002")
    stored = await _upload(client, headers, family, member, *bundle)
    assert len(stored.json()) == 2, stored.text
    receipt = await _receipt_resource("deleted-document-0002")
    assert (await client.delete(f"{url}/{receipt}", headers=_auth(token))).status_code == 204
    refused = await _upload(client, headers, family, member, *bundle)
    assert refused.status_code == 404, refused.text
    assert len((await client.get(url, headers=_auth(token))).json()) == 2


async def _receipt_resource(key: str) -> uuid.UUID:
    async with db.SessionLocal() as session:
        return await session.scalar(
            select(IdempotencyKey.resource_id).where(IdempotencyKey.key == key)
        )


@pytest.mark.asyncio
async def test_a_deleted_medication_is_not_restarted_by_its_old_key(client):
    token, family, member = await _ctx(client, "deleted-supplement@example.com")
    url = f"/families/{family}/supplements"
    body = {"member_id": member, "name": "Fictional tablet", "frequency": "daily"}
    headers = _idem(token, "deleted-supplement-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    gone = await client.delete(f"{url}/{first.json()['id']}", headers=_auth(token))
    assert gone.status_code == 204, gone.text
    assert (await client.post(url, json=body, headers=headers)).status_code == 404
    assert (await client.get(url, headers=_auth(token))).json() == []


@pytest.mark.asyncio
async def test_receipt_exists_agrees_with_reserve_about_a_deleted_row(client):
    """A route that skips a budget for a replay must not skip it for a create that runs again."""
    from starlette.requests import Request

    from app.models.report import ReportTemplate
    from app.services.idempotency import form_endpoint, receipt_exists

    token, family, member = await _ctx(client, "deleted-budget@example.com")
    url = f"/families/{family}/report-templates"
    body = {"member_id": member, "name": "Visit", "sections": ["records"], "window_days": 30}
    key = "deleted-budget-0001"
    first = await client.post(url, json=body, headers=_idem(token, key))
    assert first.status_code == 201, first.text
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    request = Request({"type": "http", "headers": [(b"idempotency-key", key.encode())]})
    endpoint = form_endpoint("report_template", uuid.UUID(family))

    async def exists() -> bool:
        async with db.SessionLocal() as session:
            return await receipt_exists(
                session, request, user_id, endpoint, resource=ReportTemplate
            )

    assert await exists()
    gone = await client.delete(f"{url}/{first.json()['id']}", headers=_auth(token))
    assert gone.status_code == 204, gone.text
    assert not await exists()


@pytest.mark.pg
@pytest.mark.asyncio
async def test_concurrent_retries_after_a_delete_make_one_new_item(pg_client, monkeypatch):
    """Both retries read the stale receipt before either drops it. One creates; the other
    meets its new receipt and replays it."""
    import app.services.idempotency as service
    from app.models.immunization import Immunization

    token, family, member = await _ctx(pg_client, f"deleted-race-{uuid.uuid4().hex}@example.com")
    url = f"/families/{family}/immunizations"
    headers = _idem(token, "deleted-race-0001")
    first = await pg_client.post(url, json=_dose_body(member), headers=headers)
    assert first.status_code == 201, first.text
    gone = await pg_client.delete(f"{url}/{first.json()['id']}", headers=_auth(token))
    assert gone.status_code == 204, gone.text

    barrier, deleted = asyncio.Barrier(2), service._resource_deleted

    async def both_saw_it_deleted(*args):
        answer = await deleted(*args)
        await asyncio.wait_for(barrier.wait(), timeout=10)
        return answer

    monkeypatch.setattr(service, "_resource_deleted", both_saw_it_deleted)
    answers = await asyncio.wait_for(
        asyncio.gather(
            *(pg_client.post(url, json=_dose_body(member), headers=headers) for _ in range(2))
        ),
        timeout=30,
    )
    assert [a.status_code for a in answers] == [201, 201], [a.text for a in answers]
    assert len({a.json()["id"] for a in answers}) == 1
    async with db.SessionLocal() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(Immunization)
            .where(Immunization.family_id == uuid.UUID(family))
        )
    assert count == 1
