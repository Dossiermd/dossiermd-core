"""Idempotency-Key on the user-facing form creates.

A form's create can commit and still lose its response — a read timeout, a TLS drop, a
client deadline shorter than the server's work. The form stays open with its fields
intact and invites the retry, and without a key that retry is a second person, record or
medication (and a person also takes a second seat). With one key per form instance the
retry answers with what the first attempt created, as the FULL response body the client
consumes (``setQueryData``, ``created.id``), re-read through the normal read path — the
receipt itself stays body-free (app/models/idempotency.py).

Form kinds are a sibling registry of the offline queue's (``FORM_KINDS`` vs
``QUEUE_KINDS``): nothing replays them months later, so they keep the ordinary seven-day
receipt window.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import func, select

from tests.quota_cases import legacy_create_unit
from tests.test_idempotency import _auth, _ctx, _idem


async def _set_member_seats(unit_id: str, seats: int | None) -> None:
    import app.db as db
    from app.models.family import Family

    async with db.SessionLocal() as session:
        family = await session.get(Family, uuid.UUID(unit_id))
        family.member_seats = seats
        await session.commit()


async def _members(client, token: str, unit_id: str) -> list[dict]:
    resp = await client.get(f"/families/{unit_id}/members", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _records(client, token: str, unit_id: str, member_id: str) -> list[dict]:
    resp = await client.get(
        f"/families/{unit_id}/records", params={"member_id": member_id}, headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# --- people -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_member_replay_returns_the_same_person_and_adds_no_one(client):
    token, unit_id, _ = await _ctx(client, "form-member@example.com")
    url = f"/families/{unit_id}/members"
    body = {"display_name": "Mum", "relationship_label": "Mother", "birth_year": 1960}
    headers = _idem(token, "form-member-key-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    # The response was lost; the still-open form submits again under the same key.
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()  # the full FamilyMemberOut, not an {id} marker

    names = [m["display_name"] for m in await _members(client, token, unit_id)]
    assert names.count("Mum") == 1


@pytest.mark.asyncio
async def test_at_the_seat_limit_a_replay_answers_and_a_new_key_is_refused(client):
    """The first attempt took the last seat. Its retry must not meet the seat refusal — the
    person it is asking about already exists — so the key is looked up before the seat."""
    token, unit_id, _ = await _ctx(client, "form-member-seat@example.com")
    await _set_member_seats(unit_id, 2)  # the self person + one
    url = f"/families/{unit_id}/members"
    headers = _idem(token, "form-member-seat-0001")

    first = await client.post(url, json={"display_name": "Dad"}, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json={"display_name": "Dad"}, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]

    fresh = await client.post(
        url, json={"display_name": "Gran"}, headers=_idem(token, "form-member-seat-0002")
    )
    assert fresh.status_code == 409, fresh.text  # Typed capacity refusal
    assert fresh.json()["detail"]["code"] == "member_limit_reached"


@pytest.mark.asyncio
async def test_a_seat_refusal_does_not_consume_the_key(client):
    token, unit_id, _ = await _ctx(client, "form-member-seat-refused@example.com")
    await _set_member_seats(unit_id, 1)  # already full: the self person
    url = f"/families/{unit_id}/members"
    headers = _idem(token, "form-member-refused-0001")

    refused = await client.post(url, json={"display_name": "Sister"}, headers=headers)
    assert refused.status_code == 409, refused.text  # Typed capacity refusal
    assert refused.json()["detail"]["code"] == "member_limit_reached"

    await _set_member_seats(unit_id, None)  # the user frees a seat and tries again
    created = await client.post(url, json={"display_name": "Sister"}, headers=headers)
    assert created.status_code == 201, created.text
    names = [m["display_name"] for m in await _members(client, token, unit_id)]
    assert names.count("Sister") == 1


@pytest.mark.asyncio
async def test_a_deceased_replay_records_the_cause_of_death_once(client):
    token, unit_id, _ = await _ctx(client, "form-member-deceased@example.com")
    url = f"/families/{unit_id}/members"
    body = {
        "display_name": "Grandad",
        "is_deceased": True,
        "cause_of_death": "Bowel cancer",
        "cause_of_death_hereditary": True,
    }
    headers = _idem(token, "form-member-deceased-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()

    conditions = await _records(client, token, unit_id, first.json()["id"])
    assert [r["title"] for r in conditions] == ["Bowel cancer"]


@pytest.mark.asyncio
async def test_a_relationship_replay_returns_the_edge_not_a_conflict(client):
    """Without a key, the retry of a relationship whose response was lost meets "relationship
    already exists" — an error for a save that worked."""
    token, unit_id, self_id = await _ctx(client, "form-relationship@example.com")
    child = await client.post(
        f"/families/{unit_id}/members", json={"display_name": "Son"}, headers=_auth(token)
    )
    assert child.status_code == 201, child.text
    url = f"/families/{unit_id}/relationships"
    body = {
        "from_member_id": self_id,
        "to_member_id": child.json()["id"],
        "relation_type": "parent",
    }
    headers = _idem(token, "form-relationship-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()

    edges = (await client.get(url, headers=_auth(token))).json()
    assert len(edges) == 1
    # A new key for the same pair is still the ordinary duplicate refusal.
    again = await client.post(url, json=body, headers=_idem(token, "form-relationship-0002"))
    assert again.status_code == 409


# --- records ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_record_replay_returns_the_decrypted_record_without_a_second_fan_out(
    client, monkeypatch
):
    from app.tasks import InlineDispatcher

    fan_outs: list[str] = []
    propagate = InlineDispatcher.propagate

    async def counting_propagate(self, session, record, shared_by_user_id):
        fan_outs.append(str(record.id))
        await propagate(self, session, record, shared_by_user_id)

    monkeypatch.setattr(InlineDispatcher, "propagate", counting_propagate)

    token, unit_id, self_id = await _ctx(client, "form-record@example.com")
    url = f"/families/{unit_id}/records"
    body = {
        "member_id": self_id,
        "record_type": "condition",
        "title": "Type 2 diabetes",
        "body": "Diagnosed at the practice",
        "is_hereditary": True,
        "code_system": "icd10",
        "code": "E11",
        "details": {"severity": "moderate", "empty": ""},
    }
    headers = _idem(token, "form-record-key-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()  # decrypted title/body/code/details, as created

    assert [r["id"] for r in await _records(client, token, unit_id, self_id)] == [
        first.json()["id"]
    ]
    assert fan_outs == [first.json()["id"]]  # the hereditary fan-out ran once


# --- medications and supplements ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_supplement_replay_does_not_duplicate_it_or_its_reminders(client):
    import app.db as db
    from app.models.schedule import CalendarEvent

    token, unit_id, self_id = await _ctx(client, "form-supplement@example.com")
    url = f"/families/{unit_id}/supplements"
    body = {
        "member_id": self_id,
        "name": "Metformin",
        "kind": "medication",
        "frequency": "twice_daily",
        "reminder_times": ["08:00", "20:00"],
        "reminder_days_before": 0,
    }
    headers = _idem(token, "form-supplement-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text

    async def reminder_count() -> int:
        async with db.SessionLocal() as session:
            return (
                await session.execute(
                    select(func.count())
                    .select_from(CalendarEvent)
                    .where(CalendarEvent.supplement_id == uuid.UUID(first.json()["id"]))
                )
            ).scalar_one()

    reminders = await reminder_count()
    assert reminders > 0
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()

    listed = (await client.get(url, headers=_auth(token))).json()
    assert [s["id"] for s in listed] == [first.json()["id"]]
    assert await reminder_count() == reminders


# --- key scoping ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_form_key_cannot_replay_against_another_unit(client):
    token, unit_id, _ = await _ctx(client, "form-unit-scope@example.com")
    headers = _idem(token, "form-unit-scope-0001")
    first = await client.post(
        f"/families/{unit_id}/members", json={"display_name": "Aunt"}, headers=headers
    )
    assert first.status_code == 201, first.text

    second_unit = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert second_unit.status_code == 201, second_unit.text
    other_unit_id = second_unit.json()["id"]
    before = await _members(client, token, other_unit_id)
    cross_unit = await client.post(
        f"/families/{other_unit_id}/members", json={"display_name": "Aunt"}, headers=headers
    )
    assert cross_unit.status_code == 409, cross_unit.text
    assert await _members(client, token, other_unit_id) == before


@pytest.mark.asyncio
async def test_another_user_may_use_the_same_key(client):
    token, unit_id, _ = await _ctx(client, "form-user-a@example.com")
    other_token, other_unit_id, _ = await _ctx(client, "form-user-b@example.com")
    key = "form-shared-opaque-0001"
    mine = await client.post(
        f"/families/{unit_id}/members", json={"display_name": "Uncle"}, headers=_idem(token, key)
    )
    assert mine.status_code == 201, mine.text
    theirs = await client.post(
        f"/families/{other_unit_id}/members",
        json={"display_name": "Uncle"},
        headers=_idem(other_token, key),
    )
    assert theirs.status_code == 201, theirs.text
    assert theirs.json()["id"] != mine.json()["id"]


@pytest.mark.asyncio
async def test_a_key_reused_across_kinds_conflicts(client):
    token, unit_id, self_id = await _ctx(client, "form-cross-kind@example.com")
    member = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Cousin"},
        headers=_idem(token, "form-cross-kind-0001"),
    )
    assert member.status_code == 201, member.text
    record = await client.post(
        f"/families/{unit_id}/records",
        json={"member_id": self_id, "record_type": "condition", "title": "Asthma"},
        headers=_idem(token, "form-cross-kind-0001"),
    )
    assert record.status_code == 409, record.text

    # `supplement` (the regimen form) and `supplement_intake` (the quick-log) are different
    # kinds, not one a longer spelling of the other — in both directions.
    supp = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": self_id, "name": "Vitamin D", "frequency": "daily"},
        headers=_idem(token, "form-cross-kind-0002"),
    )
    assert supp.status_code == 201, supp.text
    supp_id = supp.json()["id"]
    as_intake = await client.post(
        f"/families/{unit_id}/supplements/{supp_id}/log",
        json={},
        headers=_idem(token, "form-cross-kind-0002"),
    )
    assert as_intake.status_code == 409, as_intake.text
    intake = await client.post(
        f"/families/{unit_id}/supplements/{supp_id}/log",
        json={},
        headers=_idem(token, "form-cross-kind-0003"),
    )
    assert intake.status_code == 201, intake.text
    as_supplement = await client.post(
        f"/families/{unit_id}/supplements",
        json={"member_id": self_id, "name": "Vitamin D", "frequency": "daily"},
        headers=_idem(token, "form-cross-kind-0003"),
    )
    assert as_supplement.status_code == 409, as_supplement.text


@pytest.mark.asyncio
async def test_without_a_key_every_submit_creates(client):
    token, unit_id, self_id = await _ctx(client, "form-no-key@example.com")
    for n in range(2):
        resp = await client.post(
            f"/families/{unit_id}/members", json={"display_name": "Twin"}, headers=_auth(token)
        )
        assert resp.status_code == 201, resp.text
        # Distinct titles: the SAME active condition twice is a 409 condition_exists, which is not
        # what this test is about (a keyless submit creates every time).
        record = await client.post(
            f"/families/{unit_id}/records",
            json={"member_id": self_id, "record_type": "condition", "title": f"Eczema {n}"},
            headers=_auth(token),
        )
        assert record.status_code == 201, record.text
    names = [m["display_name"] for m in await _members(client, token, unit_id)]
    assert names.count("Twin") == 2
    assert len(await _records(client, token, unit_id, self_id)) == 2


# --- registry ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["member", "food_entry_batch"])
async def test_form_receipts_keep_the_seven_day_window(client, kind):
    """Nothing replays a form months later, so a form receipt is not a queue receipt: it
    keeps the ordinary seven days rather than the queue's year."""
    import app.db as db
    from app.models.idempotency import IdempotencyKey
    from app.models.user import User
    from app.services.idempotency import form_endpoint, prune_idempotency_keys

    email = "form-prune@example.com"
    await _ctx(client, email)
    family_id = uuid.uuid4()
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        user_id = (await session.execute(select(User.id).where(User.email == email))).scalar_one()
        for key, age_days in (("form-6-days", 6), ("form-8-days", 8)):
            session.add(
                IdempotencyKey(
                    user_id=user_id,
                    key=key,
                    endpoint=form_endpoint(kind, family_id),
                    resource_id=uuid.uuid4(),
                    created_at=now - datetime.timedelta(days=age_days),
                )
            )
        await session.commit()
        assert await prune_idempotency_keys(session) == 1
        kept = (await session.execute(select(IdempotencyKey.key))).scalars().all()
    assert kept == ["form-6-days"]


def test_form_kinds_are_a_separate_registry_that_fits_the_column():
    from app.models.idempotency import IdempotencyKey
    from app.services.idempotency import FORM_KINDS, QUEUE_KINDS, form_endpoint

    # Regimen creates share their discriminator with durable queued writes.
    assert FORM_KINDS & QUEUE_KINDS == {"supplement"}
    width = IdempotencyKey.__table__.c.endpoint.type.length
    for kind in FORM_KINDS:
        assert len(form_endpoint(kind, uuid.uuid4())) <= width
    # An unregistered kind raises rather than writing a receipt nobody accounted for.
    with pytest.raises(ValueError):
        form_endpoint("measurement", uuid.uuid4())


def test_every_form_kind_is_used_by_an_endpoint():
    """Static drift check over app/api: every ``form_endpoint("…")`` literal is a
    registered kind (a runtime ValueError otherwise) and every registered kind has an
    endpoint (otherwise the registry promises a key the server silently ignores)."""
    import pathlib
    import re

    from app.services.idempotency import FORM_KINDS

    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    used: set[str] = set()
    # The patient MCP's write tools key their receipts through reserve_key (app/mcp_patient).
    for path in (*(root / "api").rglob("*.py"), *(root / "mcp_patient").rglob("*.py")):
        used.update(re.findall(r'form_endpoint\(\s*"([a-z_]+)"', path.read_text()))
    assert used == set(FORM_KINDS)


# --- Postgres lane ----------------------------------------------------------------------------


@pytest.mark.pg
@pytest.mark.asyncio
async def test_concurrent_same_key_member_creates_make_one_person(pg_client, monkeypatch):
    """The abandoned attempt and its retry can be in flight at once (a client deadline
    shorter than the server's work). Whichever arbitration applies — the family lock the
    create takes before reserving (the second request queues behind the first and finds its
    receipt), or the unique reservation when both pass the empty lookup — exactly one
    person is created and both answers are the same 201."""
    import asyncio

    import app.services.idempotency as service

    token, unit_id, _ = await _ctx(pg_client, f"form-race-{uuid.uuid4().hex}@example.com")
    url = f"/families/{unit_id}/members"
    headers = _idem(token, "form-member-concurrent-0001")
    lookup = service._receipt
    both_checked = asyncio.Event()
    checked = 0

    async def concurrent_initial_lookup(*args, **kwargs):
        nonlocal checked
        result = await lookup(*args, **kwargs)
        if result is None:
            checked += 1
            if checked == 2:
                both_checked.set()
            # The create takes the family crypto lock before reserving, so the second request
            # normally queues behind this one and never reaches here: bound the rendezvous.
            try:
                await asyncio.wait_for(both_checked.wait(), timeout=1)
            except TimeoutError:
                pass
        return result

    monkeypatch.setattr(service, "_receipt", concurrent_initial_lookup)
    first, replay = await asyncio.wait_for(
        asyncio.gather(
            pg_client.post(url, json={"display_name": "Racing Mum"}, headers=headers),
            pg_client.post(url, json={"display_name": "Racing Mum"}, headers=headers),
        ),
        timeout=20,
    )
    assert first.status_code == replay.status_code == 201, (first.text, replay.text)
    assert first.json() == replay.json()
    names = [m["display_name"] for m in await _members(pg_client, token, unit_id)]
    assert names.count("Racing Mum") == 1
