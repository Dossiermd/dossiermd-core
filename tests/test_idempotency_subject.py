"""A replayed key answers only for the person, or the item, it was first used for.

One rule for every kind (the module doc of ``app/services/idempotency.py``): the offline-queue
creates answer a replay before they check the person, so an entry that landed leaves the phone's
queue even when its person was deleted since; and no replay ever answers with another person's
create."""

from __future__ import annotations

import ast
import datetime
import pathlib
import uuid

import pytest
from sqlalchemy import delete, func, select

from app import db
from app.models.family import FamilyMember
from app.models.idempotency import IdempotencyKey
from app.services.idempotency import FORM_KINDS, QUEUE_KINDS
from tests.test_idempotency import _auth, _ctx, _idem, _workout
from tests.test_idempotency_more_forms import _cycle_body, _dose_body, _panel_body, _upload, _zip
from tests.test_schedule import _enable_treatments_for_family

TODAY = datetime.date.today()
OTHER_PERSON = "Idempotency-Key reused for another person"
OTHER_ITEM = "Idempotency-Key reused for another item"

# Kinds whose replay does not name a person to compare, each with the reason.
NOT_COMPARED = {
    "member": "it creates the person",
    "insurance_policy": "an edit can move it to another person, so a true retry would be refused",
    "insurance_claim": "an edit can move it to another person, so a true retry would be refused",
    "medical_expense": "an edit can move it to another person, so a true retry would be refused",
    "care_provider": "an edit can move it to another person, so a true retry would be refused",
    "report_template": "an edit can move it to another person, so a true retry would be refused",
    "supplement": "assert_create_replay compares the whole request, the person included",
    "hub": "the replay checks the person in the URL itself",
    "invitation": "the replay compares the email, the role and the person itself",
    "event_resolve": "the replay checks the event itself",
    "supply_stock": "the replay checks the item itself",
    "supplement_edit": "the replay checks the item itself",
    "food_entry_batch": "the receipt names the person, and the replay checks it",
    "voice_apply": "the receipt can name many kinds of row; the answer holds nothing but its id",
    "voice_apply_batch": "the answer holds nothing of what was stored",
    "mcp_token": "it belongs to the login, not to a person",
    "exercise_catalog": "it belongs to the family, not to a person",
    "food_catalog": "it belongs to the family, not to a person",
    "supp_catalog": "it belongs to the family, not to a person",
    "routine_copy": "it belongs to the family, not to a person",
}


def test_every_create_names_its_subject_or_says_why_not():
    named: set[str] = set()
    root = pathlib.Path(__file__).resolve().parents[1] / "app" / "api"
    for path in sorted(root.glob("*.py")):
        for call in ast.walk(ast.parse(path.read_text())):
            if not isinstance(call, ast.Call):
                continue
            if getattr(call.func, "id", None) not in ("reserve", "reserve_idempotent"):
                continue
            if any(k.arg == "subject" for k in call.keywords):
                kinds = [
                    n.args[0].value
                    for n in ast.walk(call)
                    if isinstance(n, ast.Call)
                    and getattr(n.func, "id", None) in ("form_endpoint", "queue_endpoint")
                ]
                assert len(kinds) == 1, (path, call.lineno)
                named.add(kinds[0])
    mcp = {"mcp_measurement", "mcp_dose", "mcp_event"}  # app/mcp_patient/writes.py
    assert named == (FORM_KINDS | QUEUE_KINDS) - NOT_COMPARED.keys() - mcp


# --- the offline-queue kinds -------------------------------------------------------------

# Every kind whose endpoint calls ``reserve_idempotent``. ``supplement`` follows the form rule.
QUICK_LOGS = sorted(QUEUE_KINDS - {"supplement", "mcp_measurement", "mcp_dose", "mcp_event"})


async def _person(client, token: str, family: str, name: str) -> str:
    made = await client.post(
        f"/families/{family}/members", json={"display_name": name}, headers=_auth(token)
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def _made(client, token: str, url: str, body: dict) -> str:
    made = await client.post(url, json=body, headers=_auth(token))
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def _quick_log(client, token: str, family: str, kind: str, person: str | None):
    """(method, url, body) of one quick log for ``person``; None is a person (or an item) that
    does not exist."""
    base = f"/families/{family}"
    member = person or str(uuid.uuid4())
    at = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)).isoformat()
    on = {"member_id": member, "logged_on": TODAY.isoformat()}
    if kind == "supplement_intake":
        item = str(uuid.uuid4())
        if person:
            item = await _made(
                client,
                token,
                f"{base}/supplements",
                {"member_id": person, "name": "Vitamin D", "frequency": "daily"},
            )
        return "POST", f"{base}/supplements/{item}/log", {}
    if kind == "pregnancy_log":
        pregnancy = str(uuid.uuid4())
        if person:
            due = (TODAY + datetime.timedelta(days=120)).isoformat()
            pregnancy = await _made(
                client, token, f"{base}/pregnancies", {"member_id": person, "due_date": due}
            )
        body = {"pregnancy_id": pregnancy, "kind": "kick_session", "started_at": at, "count": 10}
        return "POST", f"{base}/pregnancy-logs", body
    if kind == "meal_preset_log":
        preset = await _made(
            client,
            token,
            f"{base}/meal-presets",
            {"name": "Breakfast", "meal": "breakfast", "nutrients": {"calories": 450}},
        )
        return "POST", f"{base}/meal-presets/{preset}/log", on
    suffix, body = {
        "measurement": (
            "measurements",
            {"member_id": member, "metric_type": "weight", "unit": "kg", "value": 80},
        ),
        "dose": (
            "doses",
            {"member_id": member, "name": "Ibuprofen", "amount": 400, "unit": "mg"},
        ),
        "sleep_entry": (
            "sleep-entries",
            {
                "member_id": member,
                "night_of": (TODAY - datetime.timedelta(days=1)).isoformat(),
                "duration_min": 420,
            },
        ),
        "workout": ("workout-sessions", _workout(member)),
        "food_entry": (
            "food-entries",
            {**on, "meal": "breakfast", "name": "Porridge", "nutrients": {"calories": 300}},
        ),
        "daily_checkin": ("daily-checkins", {**on, "stress": 4}),
        "stand_test": (
            "stand-tests",
            {
                "member_id": member,
                "taken_at": at,
                "supine_hr": 70,
                "readings": [{"minute": 1, "hr": 110}],
            },
        ),
        "episode": ("episodes", {"member_id": member, "started_at": at, "kind": "migraine"}),
        "newborn_log": (
            "newborn-logs",
            {"member_id": member, "kind": "bottle", "started_at": at, "volume_ml": 90},
        ),
        "intimacy_log": ("intimacy-log", {**on, "sexual_activity": "protected"}),
        "cycle_log": ("cycle-logs", {**on, "flow": "medium"}),
        "journal_entry": (
            "journal-entries",
            {"member_id": member, "entry_date": TODAY.isoformat(), "text": "A quiet day."},
        ),
    }[kind]
    return "PUT" if kind == "journal_entry" else "POST", f"{base}/{suffix}", body


async def _receipts() -> int:
    async with db.SessionLocal() as session:
        return await session.scalar(select(func.count()).select_from(IdempotencyKey))


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", QUICK_LOGS)
async def test_a_quick_log_that_landed_is_acknowledged_after_its_person_is_deleted(client, kind):
    token, family, _ = await _ctx(client, f"subject-gone-{kind}@example.com")
    person = await _person(client, token, family, "Robin")
    method, url, body = await _quick_log(client, token, family, kind, person)
    headers = _idem(token, "subject-gone-0001")
    first = await client.request(method, url, json=body, headers=headers)
    assert first.status_code in (200, 201), first.text

    async with db.SessionLocal() as session:
        await session.execute(delete(FamilyMember).where(FamilyMember.id == uuid.UUID(person)))
        await session.commit()

    replay = await client.request(method, url, json=body, headers=headers)
    assert replay.status_code == first.status_code, replay.text
    assert replay.json() == {"id": first.json()["id"], "idempotent_replay": True}
    # A new entry for the deleted person is still refused.
    fresh = await client.request(method, url, json=body, headers=_idem(token, "subject-gone-0002"))
    assert fresh.status_code == 404, fresh.text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", QUICK_LOGS)
async def test_a_quick_log_key_is_refused_for_another_person(client, kind):
    token, family, _ = await _ctx(client, f"subject-other-{kind}@example.com")
    robin = await _person(client, token, family, "Robin")
    sam = await _person(client, token, family, "Sam")
    method, url, body = await _quick_log(client, token, family, kind, robin)
    headers = _idem(token, "subject-other-0001")
    first = await client.request(method, url, json=body, headers=headers)
    assert first.status_code in (200, 201), first.text

    detail = OTHER_ITEM if kind in ("supplement_intake", "pregnancy_log") else OTHER_PERSON
    # Another real person and one who does not exist get the same answer.
    for other in (sam, None):
        _, other_url, other_body = await _quick_log(client, token, family, kind, other)
        refused = await client.request(method, other_url, json=other_body, headers=headers)
        assert refused.status_code == 409, refused.text
        assert refused.json() == {"detail": detail}
    replay = await client.request(method, url, json=body, headers=headers)
    assert replay.json() == {"id": first.json()["id"], "idempotent_replay": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", QUICK_LOGS)
async def test_a_refused_quick_log_leaves_no_receipt(client, kind):
    """The key is reserved before the person is checked. A receipt that outlived the refusal
    would acknowledge an entry that was never stored."""
    token, family, _ = await _ctx(client, f"subject-refused-{kind}@example.com")
    method, url, body = await _quick_log(client, token, family, kind, None)
    headers = _idem(token, "subject-refused-0001")
    for _attempt in range(2):
        refused = await client.request(method, url, json=body, headers=headers)
        assert refused.status_code == 404, refused.text
        assert await _receipts() == 0


# --- the form kinds ------------------------------------------------------------------------


async def _form(client, token: str, family: str, kind: str, member: str) -> tuple[str, dict]:
    if kind == "record":
        body = {"member_id": member, "record_type": "condition", "title": "Fictional asthma"}
        return "records", body
    if kind == "event":
        day = (TODAY + datetime.timedelta(days=3)).isoformat()
        return "events", {"member_id": member, "title": "Fictional visit", "scheduled_for": day}
    if kind == "treatment_cycle":
        await _enable_treatments_for_family(family)
        return "treatment-cycles", _cycle_body(member)
    if kind == "lab_panel":
        return "lab-panels", _panel_body(member)
    if kind == "immunization":
        return "immunizations", _dose_body(member)
    if kind == "routine":
        return "workout-routines", {"member_id": member, "name": "Legs", "exercises": []}
    assert kind == "supplement"
    return "supplements", {"member_id": member, "name": "Fictional tablet", "frequency": "daily"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "record",
        "event",
        "treatment_cycle",
        "lab_panel",
        "immunization",
        "routine",
        "supplement",
    ],
)
async def test_a_form_key_is_refused_for_another_person(client, kind):
    token, family, robin = await _ctx(client, f"subject-form-{kind}@example.com")
    sam = await _person(client, token, family, "Sam")
    suffix, body = await _form(client, token, family, kind, robin)
    url = f"/families/{family}/{suffix}"
    headers = _idem(token, "subject-form-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text

    refused = await client.post(url, json={**body, "member_id": sam}, headers=headers)
    assert refused.status_code == 409, refused.text
    if kind != "supplement":  # its own refusal names the changed request
        assert refused.json() == {"detail": OTHER_PERSON}
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]


@pytest.mark.asyncio
async def test_a_relationship_key_is_refused_for_another_pair(client):
    token, family, robin = await _ctx(client, "subject-pair@example.com")
    sam = await _person(client, token, family, "Sam")
    alex = await _person(client, token, family, "Alex")
    url = f"/families/{family}/relationships"
    body = {"from_member_id": robin, "to_member_id": sam, "relation_type": "parent"}
    headers = _idem(token, "subject-pair-0001")
    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    refused = await client.post(url, json={**body, "to_member_id": alex}, headers=headers)
    assert refused.status_code == 409, refused.text
    assert refused.json() == {"detail": OTHER_PERSON}


# --- uploads -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_upload_key_is_refused_for_another_person_or_file(client):
    token, family, robin = await _ctx(client, "subject-upload@example.com")
    sam = await _person(client, token, family, "Sam")
    headers = _idem(token, "subject-upload-0001")
    letter = ("letter.pdf", b"%PDF-1.4 letter", "application/pdf")
    first = await _upload(client, headers, family, robin, *letter)
    assert first.status_code == 201, first.text

    refused = await _upload(client, headers, family, sam, *letter)
    assert refused.status_code == 409, refused.text
    assert refused.json() == {"detail": OTHER_PERSON}
    for name, data in (("other.pdf", letter[1]), ("letter.pdf", b"%PDF-1.4 longer letter")):
        refused = await _upload(client, headers, family, robin, name, data, "application/pdf")
        assert refused.status_code == 409, refused.text
        assert "files are not the same now" in refused.json()["detail"]
    replay = await _upload(client, headers, family, robin, *letter)
    assert replay.json() == first.json()
    stored = await client.get(f"/families/{family}/documents", headers=_auth(token))
    assert len(stored.json()) == 1


async def _two_bundles_replay_their_own_files(client, email: str) -> None:
    token, family, person = await _ctx(client, email)
    bundles = {
        "subject-zip-0001": _zip({"a.txt": b"one", "b.txt": b"two"}),
        "subject-zip-0002": _zip({"a.txt": b"one", "c.txt": b"three"}),
    }
    first = {
        key: await _upload(
            client, _idem(token, key), family, person, "b.zip", data, "application/zip"
        )
        for key, data in bundles.items()
    }
    async with db.SessionLocal() as session:
        from app.models.document import Document

        # The same second for both, as two quick uploads get on SQLite.
        await session.execute(
            Document.__table__.update()
            .where(Document.family_id == uuid.UUID(family))
            .values(created_at=datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC))
        )
        await session.commit()
    for key, data in bundles.items():
        assert len(first[key].json()) == 2, first[key].text
        replay = await _upload(
            client, _idem(token, key), family, person, "b.zip", data, "application/zip"
        )
        assert replay.status_code == 201, replay.text
        assert sorted(d["id"] for d in replay.json()) == sorted(d["id"] for d in first[key].json())
    # A bundle with a changed, added or missing file is refused, like a changed single file.
    for files in (
        {"a.txt": b"one", "b.txt": b"changed"},
        {"a.txt": b"one", "b.txt": b"two", "c.txt": b"three"},
        {"a.txt": b"one"},
    ):
        headers = _idem(token, "subject-zip-0001")
        refused = await _upload(
            client, headers, family, person, "b.zip", _zip(files), "application/zip"
        )
        assert refused.status_code == 409, refused.text


@pytest.mark.asyncio
async def test_two_bundles_stored_in_one_second_replay_their_own_files(client):
    await _two_bundles_replay_their_own_files(client, "subject-zip@example.com")


@pytest.mark.pg
@pytest.mark.asyncio
async def test_two_bundles_replay_their_own_files_on_postgres(pg_client):
    await _two_bundles_replay_their_own_files(
        pg_client, f"subject-zip-{uuid.uuid4().hex}@example.com"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", ["blocked", "unreadable_name"])
async def test_an_unchanged_upload_still_replays(client, stored):
    """A blocked file's stored size becomes 0, and a device without the private key reads a
    private file's stand-in name. Neither is a changed file."""
    from app.models.document import Document, ScanStatus
    from app.security.tno_metadata import REDACTED_FILENAME

    token, family, person = await _ctx(client, f"subject-{stored}@example.com")
    headers = _idem(token, "subject-blocked-0001")
    letter = ("letter.pdf", b"%PDF-1.4 letter", "application/pdf")
    first = await _upload(client, headers, family, person, *letter)
    assert first.status_code == 201, first.text
    async with db.SessionLocal() as session:
        row = await session.get(Document, uuid.UUID(first.json()[0]["id"]))
        if stored == "blocked":
            row.scan_status, row.size_bytes = ScanStatus.blocked, 0
        else:
            row.filename = REDACTED_FILENAME
        await session.commit()
    replay = await _upload(client, headers, family, person, *letter)
    assert replay.status_code == 201, replay.text
    assert replay.json()[0]["id"] == first.json()[0]["id"]


@pytest.mark.pg
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", QUICK_LOGS)
async def test_a_quick_log_key_is_refused_for_another_person_on_postgres(pg_client, kind):
    """Under row-level security: a row the check cannot see would read as deleted, and the
    other person's replay would be acknowledged."""
    token, family, _ = await _ctx(pg_client, f"subject-pg-{uuid.uuid4().hex}@example.com")
    robin = await _person(pg_client, token, family, "Robin")
    sam = await _person(pg_client, token, family, "Sam")
    method, url, body = await _quick_log(pg_client, token, family, kind, robin)
    headers = _idem(token, "subject-pg-0001")
    first = await pg_client.request(method, url, json=body, headers=headers)
    assert first.status_code in (200, 201), first.text
    _, other_url, other_body = await _quick_log(pg_client, token, family, kind, sam)
    refused = await pg_client.request(method, other_url, json=other_body, headers=headers)
    assert refused.status_code == 409, refused.text
    replay = await pg_client.request(method, url, json=body, headers=headers)
    assert replay.json() == {"id": first.json()["id"], "idempotent_replay": True}
