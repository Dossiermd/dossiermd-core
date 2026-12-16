"""Idempotency-Key on more form creates.

The first wave (tests/test_idempotency_forms.py) keyed people, records, medications and
relationships. These are the rest of the user-facing creates a slow connection turns into
duplicates: a create that commits and loses its response leaves the form open, the user
submits again, and without a key the retry is a second treatment course, lab panel,
vaccine dose, uploaded document (a second blob and a second OCR run), applied health
history (every condition and medication twice) or voice-logged dose (stamped with the
server's "now" on each attempt, so the two look like two real doses).

With one key per form instance the retry answers with what the first attempt created,
re-read through the normal read path, and creates nothing.
"""

from __future__ import annotations

import datetime
import io
import zipfile

import pytest

from tests.test_idempotency import _auth, _ctx, _idem
from tests.test_schedule import _enable_treatments_for_family

TODAY = datetime.date.today()


def _day(offset: int) -> str:
    return (TODAY + datetime.timedelta(days=offset)).isoformat()


async def _get(client, token: str, url: str, **params) -> list[dict]:
    resp = await client.get(url, params=params, headers=_auth(token))
    assert resp.status_code == 200, resp.text
    return resp.json()


# --- treatment cycles -------------------------------------------------------------------


def _cycle_body(member_id: str, regimen: str = "FOLFOX (mFOLFOX6)") -> dict:
    return {
        "member_id": member_id,
        "started_on": _day(-10),
        "cycle_length_days": 14,
        "cycles_planned": 12,
        "status": "active",
        "regimen": regimen,
        "notes": "Port flush on day 1",
    }


@pytest.mark.asyncio
async def test_a_treatment_cycle_replay_returns_the_same_course_and_adds_none(client):
    token, unit_id, self_id = await _ctx(client, "w2-treatment@example.com")
    await _enable_treatments_for_family(unit_id)
    url = f"/families/{unit_id}/treatment-cycles"
    headers = _idem(token, "w2-treatment-key-0001")

    first = await client.post(url, json=_cycle_body(self_id), headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=_cycle_body(self_id), headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()  # the decrypted TreatmentCycleOut, not an {id} marker

    assert len(await _get(client, token, url)) == 1


@pytest.mark.asyncio
async def test_at_the_cycle_ceiling_a_replay_answers_and_a_new_key_is_refused(client, monkeypatch):
    """The first attempt took the unit's last treatment slot. Its retry is asking about the
    course that already exists, so it must not meet the ceiling's 409."""
    import app.api.treatment as treatment_api

    monkeypatch.setattr(treatment_api, "MAX_CYCLES_PER_FAMILY", 1)
    token, unit_id, self_id = await _ctx(client, "w2-treatment-ceiling@example.com")
    await _enable_treatments_for_family(unit_id)
    url = f"/families/{unit_id}/treatment-cycles"
    headers = _idem(token, "w2-treatment-ceiling-0001")

    first = await client.post(url, json=_cycle_body(self_id), headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=_cycle_body(self_id), headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]

    fresh = await client.post(
        url,
        json=_cycle_body(self_id, "R-CHOP"),
        headers=_idem(token, "w2-treatment-ceiling-0002"),
    )
    assert fresh.status_code == 409, fresh.text


# --- lab panels -------------------------------------------------------------------------


def _panel_body(member_id: str) -> dict:
    return {
        "member_id": member_id,
        "panel_type": "lipid",
        "panel_name": "Lipid panel",
        "lab_name": "City Lab",
        "collected_on": _day(-1),
        "fasting": True,
        "results": [
            {"analyte": "ldl", "value": 4.0, "unit": "mmol/L", "ref_high": 3.0},
            {"analyte": "hdl", "value": 1.3, "unit": "mmol/L", "ref_low": 1.0},
        ],
    }


@pytest.mark.asyncio
async def test_a_lab_panel_replay_returns_the_same_panel_and_adds_none(client):
    token, unit_id, self_id = await _ctx(client, "w2-lab@example.com")
    url = f"/families/{unit_id}/lab-panels"
    headers = _idem(token, "w2-lab-key-0001")

    first = await client.post(url, json=_panel_body(self_id), headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=_panel_body(self_id), headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()  # decrypted results and flags included

    assert len(await _get(client, token, url, member_id=self_id)) == 1


# --- immunizations ----------------------------------------------------------------------


def _dose_body(member_id: str) -> dict:
    return {
        "member_id": member_id,
        "vaccine_code": "mmr",
        "dose_number": 1,
        "given_on": "2026-01-15",
        "lot": "ABC123",
        "provider": "Dr Smith",
    }


@pytest.mark.asyncio
async def test_an_immunization_replay_returns_the_same_dose_and_adds_none(client):
    token, unit_id, self_id = await _ctx(client, "w2-imm@example.com")
    url = f"/families/{unit_id}/immunizations"
    headers = _idem(token, "w2-imm-key-0001")

    first = await client.post(url, json=_dose_body(self_id), headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=_dose_body(self_id), headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()  # the Tier-1 lot/provider decrypted again

    assert len(await _get(client, token, url, member_id=self_id)) == 1


@pytest.mark.asyncio
async def test_without_a_key_every_wave_two_submit_creates(client):
    """No header, no change: the key is opt-in, so an older client behaves as before."""
    token, unit_id, self_id = await _ctx(client, "w2-nokey@example.com")
    url = f"/families/{unit_id}/immunizations"
    for _ in range(2):
        resp = await client.post(url, json=_dose_body(self_id), headers=_auth(token))
        assert resp.status_code == 201, resp.text
    assert len(await _get(client, token, url, member_id=self_id)) == 2


# --- documents --------------------------------------------------------------------------


async def _upload(client, headers: dict, unit_id: str, member_id: str, name, data, ctype):
    return await client.post(
        f"/families/{unit_id}/documents",
        files={"file": (name, data, ctype)},
        data={"member_id": member_id, "document_type": "other"},
        headers=headers,
    )


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_a_document_replay_returns_the_same_document_and_stores_no_second(client):
    token, unit_id, self_id = await _ctx(client, "w2-doc@example.com")
    headers = _idem(token, "w2-doc-key-0001")
    pdf = b"%PDF-1.4 discharge letter"

    first = await _upload(client, headers, unit_id, self_id, "letter.pdf", pdf, "application/pdf")
    assert first.status_code == 201, first.text
    replay = await _upload(client, headers, unit_id, self_id, "letter.pdf", pdf, "application/pdf")
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()

    assert len(await _get(client, token, f"/families/{unit_id}/documents")) == 1


@pytest.mark.asyncio
async def test_a_zip_replay_returns_every_unpacked_document_and_stores_none(client):
    """A .zip is one request and N documents; the receipt holds one id, and the replay must
    still answer with all N (the web dialog's toast counts them)."""
    token, unit_id, self_id = await _ctx(client, "w2-doc-zip@example.com")
    headers = _idem(token, "w2-doc-zip-0001")
    archive = _zip({"letter.txt": b"a clinic letter", "scan.pdf": b"%PDF-1.4 scan"})

    first = await _upload(
        client, headers, unit_id, self_id, "bundle.zip", archive, "application/zip"
    )
    assert first.status_code == 201, first.text
    assert len(first.json()) == 2
    replay = await _upload(
        client, headers, unit_id, self_id, "bundle.zip", archive, "application/zip"
    )
    assert replay.status_code == 201, replay.text

    def by_id(docs: list[dict]) -> list[dict]:
        return sorted(docs, key=lambda d: d["id"])

    assert by_id(replay.json()) == by_id(first.json())
    assert len(await _get(client, token, f"/families/{unit_id}/documents")) == 2


@pytest.mark.asyncio
async def test_a_pending_upload_replay_enqueues_no_second_scan(client, monkeypatch):
    """With a scanner configured the upload is stored pending and queued for the background
     scan. A retry after a lost response answers with the same pending row and queues nothing
    ; the ARQ job id would dedupe a second enqueue, but none is made."""
    from app.config import get_settings
    from app.deps import get_dispatcher
    from app.main import app
    from app.tasks import ArqDispatcher

    jobs = []

    class Pool:
        async def enqueue_job(self, name, *args, **kwargs):
            jobs.append((name, kwargs.get("_job_id")))

    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    app.dependency_overrides[get_dispatcher] = lambda: ArqDispatcher(Pool())  # fixture clears
    token, unit_id, self_id = await _ctx(client, "w2-doc-pending@example.com")
    headers = _idem(token, "w2-doc-pending-0001")
    pdf = b"%PDF-1.4 fine"

    first = await _upload(client, headers, unit_id, self_id, "a.pdf", pdf, "application/pdf")
    assert first.status_code == 201, first.text
    replay = await _upload(client, headers, unit_id, self_id, "a.pdf", pdf, "application/pdf")
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()
    assert replay.json()[0]["scan_status"] == "pending"
    assert jobs == [("scan_file_job", f"scan:document:{first.json()[0]['id']}")]


# --- local intake -----------------------------------------------------------------------


def _answers() -> dict:
    return {
        "answers": {
            "conditions": [
                {
                    "label": "Essential hypertension",
                    "display": "Essential hypertension",
                    "code_system": "icd10",
                    "code": "I10",
                }
            ],
            "medications": [{"name": "Metformin", "dose": 500, "dose_unit": "mg"}],
            "allergies": [{"type": "allergy", "substance": "Penicillin", "reaction": "Rash"}],
        }
    }


@pytest.mark.asyncio
async def test_a_local_intake_replay_returns_the_first_submission_and_applies_once(client):
    token, unit_id, self_id = await _ctx(client, "w2-intake@example.com")
    url = f"/families/{unit_id}/members/{self_id}/intake-submissions"
    headers = _idem(token, "w2-intake-key-0001")

    first = await client.post(url, json=_answers(), headers=headers)
    assert first.status_code == 201, first.text
    replay = await client.post(url, json=_answers(), headers=headers)
    assert replay.status_code == 201, replay.text

    def instant(body: dict) -> dict:
        # The first answer serialises the aware `applied_at` it just set; the SQLite lane
        # reads it back naive (PostgreSQL keeps the zone). Same instant either way.
        return {**body, "applied_at": body["applied_at"].removesuffix("Z")}

    assert instant(replay.json()) == instant(first.json())  # answers decrypted, same id

    submissions = await _get(client, token, f"/families/{unit_id}/intake-submissions")
    assert len(submissions) == 1
    records = await _get(client, token, f"/families/{unit_id}/records", member_id=self_id)
    titles = sorted(r["title"] for r in records)
    assert titles == ["Essential hypertension", "Penicillin"]
    supplements = await _get(client, token, f"/families/{unit_id}/supplements")
    assert [s["name"] for s in supplements].count("Metformin") == 1


# --- voice apply ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_voice_dose_replay_logs_one_dose(client):
    token, unit_id, self_id = await _ctx(client, "w2-voice-dose@example.com")
    url = f"/families/{unit_id}/voice-intent/apply"
    body = {"kind": "dose", "member_id": self_id, "dose_name": "Ibuprofen", "dose_amount": 400}
    headers = _idem(token, "w2-voice-dose-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 200, first.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()

    doses = await _get(client, token, f"/families/{unit_id}/doses", member_id=self_id)
    assert len(doses) == 1


@pytest.mark.asyncio
async def test_a_voice_measurement_replay_logs_one_reading(client):
    token, unit_id, self_id = await _ctx(client, "w2-voice-weight@example.com")
    url = f"/families/{unit_id}/voice-intent/apply"
    body = {
        "kind": "measurement",
        "member_id": self_id,
        "metric_type": "weight",
        "value": 82,
        "unit": "kg",
    }
    headers = _idem(token, "w2-voice-weight-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 200, first.text
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()

    readings = await _get(
        client,
        token,
        f"/families/{unit_id}/measurements",
        member_id=self_id,
        metric_type="weight",
    )
    assert len(readings) == 1


@pytest.mark.asyncio
async def test_a_voice_supplement_replay_adds_and_logs_it_once(client):
    """Saying "I took my vitamin D" for something not in the regimen creates the item and
    logs the intake. The retry must do neither again."""
    token, unit_id, self_id = await _ctx(client, "w2-voice-supp@example.com")
    url = f"/families/{unit_id}/voice-intent/apply"
    body = {"kind": "supplement", "member_id": self_id, "supplement_name": "Vitamin D"}
    headers = _idem(token, "w2-voice-supp-0001")

    first = await client.post(url, json=body, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["summary"] == "Added and logged"
    replay = await client.post(url, json=body, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json()["created_id"] == first.json()["created_id"]
    assert replay.json()["resource"] == first.json()["resource"] == "supplements"

    supplements = await _get(client, token, f"/families/{unit_id}/supplements")
    assert [s["name"].lower() for s in supplements].count("vitamin d") == 1
    intakes = await _get(client, token, f"/families/{unit_id}/supplement-intakes")
    assert len(intakes) == 1


# --- Postgres lane ----------------------------------------------------------------------


@pytest.mark.pg
@pytest.mark.asyncio
async def test_a_zip_replay_on_postgres_returns_every_unpacked_document(pg_client):
    """The replay finds the .zip's siblings by the receipt's transaction time. On PostgreSQL
    ``now()`` is the transaction start, shared by every row the upload wrote; the SQLite lane
    stores a one-second CURRENT_TIMESTAMP and cannot show that the match holds there."""
    import uuid

    token, unit_id, self_id = await _ctx(pg_client, f"w2-doc-zip-pg-{uuid.uuid4().hex}@example.com")
    headers = _idem(token, "w2-doc-zip-pg-0001")
    archive = _zip(
        {
            "letter.txt": b"a clinic letter",
            "scan.pdf": b"%PDF-1.4 scan",
            "notes.txt": b"follow-up in six weeks",
        }
    )

    first = await _upload(
        pg_client, headers, unit_id, self_id, "bundle.zip", archive, "application/zip"
    )
    assert first.status_code == 201, first.text
    assert len(first.json()) == 3
    replay = await _upload(
        pg_client, headers, unit_id, self_id, "bundle.zip", archive, "application/zip"
    )
    assert replay.status_code == 201, replay.text

    assert sorted(d["id"] for d in replay.json()) == sorted(d["id"] for d in first.json())
    assert len(await _get(pg_client, token, f"/families/{unit_id}/documents")) == 3
