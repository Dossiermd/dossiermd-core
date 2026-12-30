"""The assistant's answer without an AI model: the right records, in words a person reads.

The first case is a real complaint: "Summarise my recent lab results" was answered with
medications, raw metric keys and unrounded numbers.
"""

from __future__ import annotations

import datetime
import re
import uuid
from dataclasses import replace

import httpx
import pytest

from app.rag.excerpts import MODEL_DID_NOT_ANSWER, excerpt_answer
from app.rag.retrieval import Fact, RetrievedChunk
from app.services.private_egress import SourceRef
from app.services.render_preferences import render_dates, resolve_render_preferences
from tests.test_ai_egress import ai_hosts as ai_hosts
from tests.test_assistant import _auth, _ctx, _sse_events

GB = resolve_render_preferences(country="GB", date_style=None, time_style=None, timezone=None)
US = resolve_render_preferences(country="US", date_style=None, time_style=None, timezone=None)


def _list(kind: str, source: str, *facts: str | Fact) -> RetrievedChunk:
    lines = tuple(Fact(f) if isinstance(f, str) else f for f in facts)
    text = f"{source}: " + "; ".join(f.text for f in lines)
    return RetrievedChunk(text, source, kind, uuid.uuid4(), 0.0, facts=lines)


def _passage(source: str, text: str, distance: float, kind: str = "record") -> RetrievedChunk:
    return RetrievedChunk(text, source, kind, uuid.uuid4(), distance)


MEDS = _list(
    "medication", "Current medications", "Verapamil (Every day · 08:00)", "Metformin 500 mg"
)
READINGS = _list(
    "measurement",
    "Latest measurements",
    "Weight 115 kg (2026-12-23)",
    "Blood pressure 110/80 mmHg (2026-11-27)",
)
CONDITIONS = _list("condition", "Conditions", "Type 1 diabetes mellitus (2026-06-11)")
DIABETES = _passage(
    "Condition: Type 1 diabetes mellitus (2026-06-11)", "condition: Type 1 diabetes mellitus", 0.8
)
OLD_PANEL = _list("lab_panel", "Lipids (2026-01-05)", Fact("LDL cholesterol 2.9 mmol/L", True))
NEW_PANEL = _list(
    "lab_panel",
    "Diabetes review (2026-10-12)",
    Fact("HbA1c 52 mmol/mol (high)", False),
    Fact("LDL cholesterol 2.1 mmol/L", True),
    Fact("White blood cells 6 10^9/L (no reference range)", None),
)
EVERYTHING = [MEDS, READINGS, CONDITIONS, OLD_PANEL, NEW_PANEL, DIABETES]


def test_a_question_about_lab_results_never_gets_other_records():
    answer, cited = excerpt_answer(
        "Summarise my recent lab results", [MEDS, READINGS, CONDITIONS, DIABETES], GB
    )
    assert answer.startswith("I found no lab results on record.")
    assert "medications, conditions, measurements" in answer  # what can be asked instead
    for other in ("Verapamil", "115", "diabetes"):
        assert other not in answer
    assert cited == []


def test_lab_results_come_newest_first_and_alone():
    answer, cited = excerpt_answer("Summarise my recent lab results", EVERYTHING, GB)
    assert cited == [NEW_PANEL, OLD_PANEL]
    assert "**Diabetes review (12/10/2026)**\n- HbA1c 52 mmol/mol (high)" in answer
    assert answer.count("Diabetes review") == 1
    assert "Verapamil" not in answer


@pytest.mark.parametrize(
    "question", ["What is my latest LDL?", "Show my LDL results", "what about ldl cholesterol"]
)
def test_a_named_result_is_the_only_one_shown(question):
    answer, _ = excerpt_answer(question, EVERYTHING, GB)
    assert "2.1 mmol/L" in answer and "2.9 mmol/L" in answer
    assert "HbA1c" not in answer


def test_blood_tests_are_not_narrowed_to_names_with_blood_in_them():
    answer, _ = excerpt_answer("What did my last blood test show?", EVERYTHING, GB)
    assert "HbA1c" in answer and "110/80" not in answer


def test_out_of_range_results_are_counted_never_guessed():
    question = "Which results were outside their reference range?"
    answer, _ = excerpt_answer(question, EVERYTHING, GB)
    assert "1 of the 4 results in your latest 2 panels is marked outside" in answer
    assert "1 has no range to compare with" in answer
    assert "HbA1c" in answer and "LDL" not in answer
    answer, _ = excerpt_answer(question, [OLD_PANEL], GB)
    assert "None of the 1 result in your latest 1 panel is marked outside" in answer


def test_a_medicine_time_never_drops_the_others():
    """A dose shown as "08:00" does not say "morning": the whole list is the safe answer."""
    meds = _list("medication", "Current medications", "A (in the morning)", "B (08:00)")
    answer, _ = excerpt_answer("What do I take in the morning?", [meds], GB)
    assert "- A" in answer and "- B" in answer


def test_a_question_that_asks_for_a_judgement_is_told_so():
    answer, _ = excerpt_answer("Are there interactions between my medications?", EVERYTHING, GB)
    assert "not judge it" in answer and "Verapamil" in answer


def test_a_word_question_finds_records_and_unrelated_ones_stay_out():
    letter = _passage(
        "Document: Clinic letter", "x " * 400 + "Your asthma is stable.", 0.9, "document"
    )
    answer, cited = excerpt_answer("What does the letter say about asthma?", [MEDS, letter], GB)
    assert cited == [letter]
    assert "Your asthma is stable." in answer and len(answer) < 600
    answer, cited = excerpt_answer("Do I have migraines?", EVERYTHING, GB)
    assert cited == [] and "I found nothing on record about that." in answer


def test_results_in_an_uploaded_document_are_offered_when_none_were_entered():
    report = _passage("Document: Report.pdf", "Haemoglobin 140 g/L", 0.4, "document")
    answer, cited = excerpt_answer("Summarise my recent lab results", [MEDS, report], GB)
    assert cited == [report]
    assert answer.startswith("I found no lab results on record. Here's what I found")


def test_long_lists_say_how_much_is_left():
    many = _list("allergy", "Allergies & intolerances", *(f"Thing {i}" for i in range(23)))
    answer, _ = excerpt_answer("What allergies are on record?", [many], GB)
    assert "Thing 19" in answer and "Thing 20" not in answer and "- and 3 more" in answer


def test_dates_follow_the_account():
    long = resolve_render_preferences(
        country="GB", date_style="long", time_style=None, timezone=None
    )
    iso = resolve_render_preferences(country="GB", date_style="ymd", time_style=None, timezone=None)
    text = "on 2026-06-08, 2026-99-99"
    assert render_dates(text, GB) == "on 08/06/2026, 2026-99-99"
    assert render_dates(text, US) == "on 06/08/2026, 2026-99-99"
    assert render_dates(text, long) == "on 8 Jun 2026, 2026-99-99"
    assert render_dates(text, iso) == text


def test_a_listed_condition_is_not_repeated_unless_it_has_notes():
    ref = SourceRef("medical_records", uuid.uuid4(), None)
    listed = replace(_list("condition", "Conditions", "Asthma"), sources=(ref,))
    bare = replace(_passage("Condition: Asthma", "condition: Asthma", 0.9), sources=(ref,))
    answer, cited = excerpt_answer("Tell me about my asthma", [listed, bare], GB)
    assert cited == [listed] and answer.count("Asthma") == 1
    noted = replace(bare, text="condition: Asthma\nWorse in spring")
    answer, cited = excerpt_answer("Tell me about my asthma", [listed, noted], GB)
    assert cited == [listed, noted] and "**Condition: Asthma**\nWorse in spring" in answer


async def _ask(client, token, unit, question, endpoint="chat"):
    response = await client.post(
        f"/families/{unit}/assistant/{endpoint}", headers=_auth(token), json={"question": question}
    )
    assert response.status_code == 200, response.text
    if endpoint == "chat":
        return response.json()["answer"], response.json()["citations"]
    events = _sse_events(response.text)
    assert not any(e["type"] == "error" for e in events), response.text
    text = "".join(e["text"] for e in events if e["type"] == "token")
    return text, events[-1]["citations"]


async def _add(client, token, family, path, **body):
    response = await client.post(f"/families/{family}/{path}", headers=_auth(token), json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
async def test_the_reported_answer_end_to_end(client, endpoint):
    token, unit, me = await _ctx(client, "excerpts@example.com")
    now = datetime.datetime.now(datetime.UTC)
    for metric, value, unit_name, custom in (
        ("other", 1974.4999999999998, "kcal/day", "bmr"),
        ("height", 186.00000143051147, "cm", None),
        ("resting_heart_rate", 70.0, "bpm", None),
    ):
        await _add(
            client,
            token,
            unit,
            "measurements",
            member_id=me,
            metric_type=metric,
            custom_metric=custom,
            value=value,
            unit=unit_name,
            measured_at=now.isoformat(),
        )
    await _add(
        client,
        token,
        unit,
        "records",
        member_id=me,
        record_type="condition",
        title="Type 1 diabetes mellitus",
        occurred_on="2026-06-11",
    )

    answer, citations = await _ask(client, token, unit, "Summarise my recent lab results", endpoint)
    assert "I found no lab results on record." in answer
    assert citations == []

    answer, citations = await _ask(
        client, token, unit, "What are my latest measurements?", endpoint
    )
    for line in ("BMR 1,974 kcal/day", "Height 186 cm", "Resting heart rate 70 bpm"):
        assert line in answer
    assert not re.search(r"_|\d{4}-\d{2}-\d{2}|\d\.\d{4}", answer)
    assert [c["source"] for c in citations] == ["Latest measurements"]

    answer, _ = await _ask(client, token, unit, "What conditions are on record?", endpoint)
    assert "- Type 1 diabetes mellitus (11/06/2026)" in answer


@pytest.mark.asyncio
async def test_a_private_condition_is_never_quoted(client):
    token, unit, me = await _ctx(client, "excerpts-private@example.com")
    for title, private in (("Asthma", False), ("SECRET-CONDITION", True)):
        await _add(
            client,
            token,
            unit,
            "records",
            member_id=me,
            record_type="condition",
            title=title,
            exclude_from_processing=private,
        )
    answer, _ = await _ask(client, token, unit, "What conditions are on record?")
    assert "Asthma" in answer and "SECRET" not in answer


@pytest.mark.asyncio
async def test_a_damaged_condition_does_not_hide_the_others(client):
    from app import db
    from app.models.record import MedicalRecord

    token, unit, me = await _ctx(client, "excerpts-damaged@example.com")
    ids = [
        await _add(client, token, unit, "records", member_id=me, record_type="condition", title=t)
        for t in ("Asthma", "Broken")
    ]
    async with db.SessionLocal() as session:
        row = await session.get(MedicalRecord, uuid.UUID(ids[1]))
        row.title_ciphertext = row.title_ciphertext[:-1] + bytes([row.title_ciphertext[-1] ^ 1])
        await session.commit()
    answer, _ = await _ask(client, token, unit, "What conditions are on record?")
    assert "- Asthma" in answer and "- (unreadable)" in answer


@pytest.mark.asyncio
async def test_readings_come_in_the_units_the_account_uses(client):
    token, unit, me = await _ctx(client, "excerpts-units@example.com")
    changed = await client.patch(
        "/me", headers=_auth(token), json={"unit_system": "imperial", "country": "US"}
    )
    assert changed.status_code == 200, changed.text
    await _add(
        client,
        token,
        unit,
        "measurements",
        member_id=me,
        metric_type="weight",
        value=100,
        unit="kg",
        measured_at=datetime.datetime.now(datetime.UTC).isoformat(),
    )
    answer, _ = await _ask(client, token, unit, "What is my weight?")
    assert "Weight 220.5 lb" in answer


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["chat", "chat/stream"])
@pytest.mark.parametrize(
    ("status", "provider", "note"),
    [
        (409, None, False),  # the sidecar has no model: the normal way to run, nothing to excuse
        (502, None, True),
        ("unreachable", None, False),  # nobody can tell whether it has one
        ("unreachable", "openai", True),
    ],
)
async def test_the_answer_says_when_a_model_that_is_set_up_did_not_write_it(
    client, monkeypatch, ai_hosts, endpoint, status, provider, note
):
    from app import db
    from app.api import assistant
    from app.config import get_settings
    from app.services.instance_settings import AI_CHAT_KEY, set_setting

    token, unit, me = await _ctx(client, "excerpts-model@example.com")
    if provider:
        async with db.SessionLocal() as session:
            await set_setting(session, AI_CHAT_KEY, {"provider": provider, "model": "test"})
            await session.commit()

    def handle(request):
        if status == "unreachable":
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(status)

    async def sidecar(_timeout):
        return httpx.AsyncClient(transport=httpx.MockTransport(handle))

    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(assistant, "ai_service_client", sidecar)
    answer, _ = await _ask(client, token, unit, "What medications am I taking?", endpoint)
    assert answer.startswith(MODEL_DID_NOT_ANSWER) is note
    assert "I found no medications on record." in answer


@pytest.mark.asyncio
async def test_nothing_is_sent_to_the_sidecar_when_the_console_chose_no_model(client, monkeypatch):
    from app import db
    from app.api import assistant
    from app.config import get_settings
    from app.services.instance_settings import AI_CHAT_KEY, set_setting

    token, unit, _ = await _ctx(client, "excerpts-off@example.com")
    async with db.SessionLocal() as session:
        await set_setting(session, AI_CHAT_KEY, {"provider": "extractive"})
        await session.commit()

    async def forbidden(*_args):
        raise AssertionError("the records were about to be sent")

    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(assistant, "ai_service_client", forbidden)
    answer, _ = await _ask(client, token, unit, "What medications am I taking?")
    assert "I found no medications on record." in answer
