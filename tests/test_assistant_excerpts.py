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

from app.rag.excerpts import MODEL_DID_NOT_ANSWER, MODEL_STOPPED, OWN_LISTS, excerpt_answer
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
    assert "current medications, conditions, measurements" in answer  # what can be asked instead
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


def test_a_panel_without_results_is_not_counted():
    empty = _list("lab_panel", "Bloods (2026-11-01)")
    question = "Which results were outside their reference range?"
    answer, _ = excerpt_answer(question, [NEW_PANEL, empty], GB)
    assert "1 of the 3 results in your latest 1 panel is marked outside" in answer
    answer, _ = excerpt_answer(question, [empty], GB)
    assert "no results to compare" in answer and "None of" not in answer


def test_a_name_that_is_missing_from_the_list_is_said_and_looked_for_elsewhere():
    allergies = _list("allergy", "Allergies & intolerances", "Peanuts")
    letter = _passage("Document: Letter", "Penicillin allergy, anaphylaxis", 0.9, "document")
    answer, cited = excerpt_answer("Am I allergic to penicillin?", [allergies, letter], GB)
    assert 'None of the allergies I looked at mention "penicillin".' in answer
    assert cited == [letter, allergies]
    scan = _passage("Document: MRI knee", "No tear seen.", 0.9, "document")
    answer, cited = excerpt_answer("What were the results of my MRI?", [NEW_PANEL, scan], GB)
    assert cited[0] == scan and 'I looked at mention "MRI"' in answer


def test_short_and_common_words_are_understood():
    assert "110/80" in excerpt_answer("What is my BP?", EVERYTHING, GB)[0]
    note = _passage("Note: Blood type O negative", "note: Blood type O negative", 0.9)
    note = replace(note, sources=(SourceRef("medical_records", uuid.uuid4(), None),))
    answer, cited = excerpt_answer("What is my blood type?", [*EVERYTHING, note], GB)
    assert cited == [note] and "O negative" in answer
    assert "couldn't tell which records" in excerpt_answer("Tell me more", EVERYTHING, GB)[0]


def test_every_panel_that_has_the_named_result_is_shown():
    panels = [
        _list("lab_panel", f"Lipids (2026-0{m}-01)", f"LDL cholesterol {m} mmol/L")
        for m in range(1, 7)
    ]
    answer, cited = excerpt_answer("Show my LDL history", panels, GB)
    assert cited == panels[::-1]
    assert "Older lab panels are under Lab results." in answer
    answer, cited = excerpt_answer("Summarise my recent lab results", panels, GB)
    assert cited == panels[:2:-1]
    assert "Older lab panels are under Lab results." in answer
    assert "Older" not in excerpt_answer("Show my lab results", [NEW_PANEL], GB)[0]


def test_a_second_kind_is_not_lost_and_a_panel_is_found_by_name_and_month():
    answer, _ = excerpt_answer("List my medications and my LDL results", EVERYTHING, GB)
    assert "Verapamil" in answer and "LDL" in answer and "HbA1c" not in answer
    for question in ("Show my lipid results", "Show my lipid panel"):
        answer, cited = excerpt_answer(question, EVERYTHING, GB)
        assert cited == [OLD_PANEL], question
        assert "None of" not in answer
    for question in ("Compare my lab results", "Explain my results please"):
        assert "None of" not in excerpt_answer(question, EVERYTHING, GB)[0]
    answer, _ = excerpt_answer(
        "Do my allergies or medications mention verapamil?",
        [MEDS, _list("allergy", "Allergies", "Peanuts")],
        GB,
    )
    assert 'None of the allergies I looked at mention "verapamil".' in answer
    panels = [_list("lab_panel", f"P{m} (2026-0{m}-01)", "Iron 1 u") for m in range(1, 7)]
    _, cited = excerpt_answer(
        "Show my verapamil medication and my lab results", [MEDS, *panels], GB
    )
    assert len(cited) == 4


def test_a_panel_is_not_shown_whole_for_a_shared_word():
    vitamins = _list(
        "lab_panel", "Vitamins (2026-01-05)", "Vitamin D 80 nmol/L", "Ferritin 40 ug/L"
    )
    thyroid = _list("lab_panel", "Thyroid panel (2026-02-05)", "TSH 2 mU/L")
    lipid = _list("lab_panel", "Lipid panel (2026-03-05)", "LDL cholesterol 2 mmol/L")
    loaded = [vitamins, thyroid, lipid, NEW_PANEL, CONDITIONS]
    assert "Ferritin" not in excerpt_answer("What is my vitamin D?", loaded, GB)[0]
    assert excerpt_answer("Show my lipid panel results", loaded, GB)[1] == [lipid]
    assert excerpt_answer("Show my latest lab panel", loaded, GB)[1][0] == NEW_PANEL
    assert excerpt_answer("Tell me about my diabetes", loaded, GB)[1] == [NEW_PANEL, CONDITIONS]


def test_a_person_named_like_a_month_is_looked_for():
    letter = _passage("Document: Letter", "June was discharged home.", 0.9, "document")
    for question in ("Tell me about June", "Show June's discharge letter"):
        answer, cited = excerpt_answer(question, [*EVERYTHING, letter], GB)
        assert cited == [letter] and "search by date" not in answer


def test_a_panel_asked_for_by_name_is_checked_whole():
    named = _list("lab_panel", "Allergy panel (2025-01-01)", "IgE 20 kU/L")
    peanuts = _list("allergy", "Allergies", "Peanuts")
    _, cited = excerpt_answer("Show my allergy panel", [named, *EVERYTHING, peanuts], GB)
    assert cited == [named, peanuts]
    mixed = _list(
        "lab_panel",
        "Thyroid panel (2026-02-05)",
        Fact("TSH 9 mU/L (high)", False),
        Fact("Thyroid antibodies 5 IU/mL", True),
    )
    assert "TSH 9" in excerpt_answer("Is my thyroid normal?", [mixed], GB)[0]
    iron = _list(
        "lab_panel",
        "Iron panel (2026-03-05)",
        Fact("Iron 15 umol/L", True),
        Fact("Ferritin 4 ug/L (low)", False),
    )
    answer, _ = excerpt_answer("Were any of my iron panel results abnormal?", [iron], GB)
    assert "1 of the 2 results in 1 panel is marked outside" in answer
    assert "Ferritin 4" in answer
    thyroid = _list("lab_panel", "Thyroid (2026-02-05)", "TSH 2 mU/L")
    assert excerpt_answer("How is my thyroid?", [iron, thyroid, MEDS], GB)[1] == [thyroid]
    nodule = _list("condition", "Conditions", "Thyroid nodule")
    assert excerpt_answer("How is my thyroid?", [thyroid, nodule], GB)[1] == [thyroid, nodule]


PANELS = [
    _list("lab_panel", f"Check ({day})", "Ferritin 40 ug/L")
    for day in ("2024-03-05", "2024-06-05", "2025-01-05", "2025-06-05", "2026-01-05", "2026-06-05")
]
NO_DATES = "I can't search by date"


@pytest.mark.parametrize(
    "when",
    [
        *(datetime.date(2026, m, 1).strftime(f) for m in range(1, 13) for f in ("in %B", "in %b")),
        "in January 2026",
        "from 5 May 2026",
        "from May 5th, 2026",
        "from January to March 2024",
        "from May to July",
        "between January 2025 and now",
        "since early March",
        "in 2024 and 2025",
        "between 1st and 10th January",
        "from early May",
        "for 2024",
        "2024",
    ],
)
def test_a_question_with_a_date_gets_every_panel_and_is_told(when):
    answer, cited = excerpt_answer(f"Show my lab results {when}", [*PANELS, MEDS], GB)
    assert cited == PANELS[::-1]
    assert NO_DATES in answer and "None of" not in answer


def test_a_date_keeps_the_rest_of_the_question():
    answer, cited = excerpt_answer("Show my LDL results from 2026", EVERYTHING, GB)
    assert cited and NO_DATES in answer and "HbA1c" not in answer
    answer, cited = excerpt_answer("What medications was I taking in Jan 2024?", EVERYTHING, GB)
    assert cited == [MEDS] and NO_DATES in answer
    answer, cited = excerpt_answer("How were January's lab results?", EVERYTHING, GB)
    assert cited and NO_DATES in answer and "None of" not in answer
    answer, cited = excerpt_answer("What happened in March 2026?", EVERYTHING, GB)
    assert cited == [] and answer.startswith(NO_DATES)


@pytest.mark.parametrize(
    "question",
    [
        "Hi. May I see my lab results?",
        "Do I eat more than 2000 calories a day?",
        "Is my 2000 calorie diet ok?",
        "Which lab results may help?",
    ],
)
def test_words_and_amounts_are_not_dates(question):
    food = _list("nutrition", "Food in the last 7 days", "2026-12-29 1900 kcal")
    answer, cited = excerpt_answer(question, [*PANELS, food], GB)
    assert cited and NO_DATES not in answer and "None of" not in answer


def test_ranges_are_checked_in_every_panel_loaded():
    empty = [_list("lab_panel", f"New {i} (2026-11-0{i})") for i in range(1, 4)]
    question = "Which results were outside their reference range?"
    answer, cited = excerpt_answer(question, [NEW_PANEL, *empty], GB)
    assert len(cited) == 1 and "HbA1c" in answer
    assert "Older" not in answer  # four of four were looked at


def test_older_panels_are_mentioned_when_some_loaded_ones_lack_the_result():
    others = [_list("lab_panel", f"Iron (2026-02-0{i})", "Ferritin 40 ug/L") for i in range(1, 5)]
    answer, cited = excerpt_answer("Show my LDL history", [OLD_PANEL, *others, NEW_PANEL], GB)
    assert len(cited) == 2 and "Older lab panels are under Lab results." in answer


def test_a_note_is_found_by_the_words_typed():
    note = _passage("Note: Low blood sugar episode", "note: Shaky", 0.9)
    assert excerpt_answer("Any notes on low blood sugar?", [note], GB)[1] == [note]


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
    assert cited == [] and "I found nothing about that." in answer


def test_results_in_an_uploaded_document_are_offered_when_none_were_entered():
    report = _passage("Document: Report.pdf", "Haemoglobin 140 g/L", 0.4, "document")
    answer, cited = excerpt_answer("Summarise my recent lab results", [MEDS, report], GB)
    assert cited == [report]
    assert answer.startswith("I found no lab results on record. Here's what I found")


def test_long_lists_say_how_much_is_left():
    many = _list("allergy", "Allergies & intolerances", *(f"Thing {i}" for i in range(53)))
    answer, _ = excerpt_answer("What allergies are on record?", [many], GB)
    assert "Thing 49" in answer and "Thing 50" not in answer and "- and 3 more" in answer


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
        ("slow", None, True),  # without a model it would have said so at once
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
        if status == "slow":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(status)

    async def sidecar(_timeout):
        return httpx.AsyncClient(transport=httpx.MockTransport(handle))

    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(assistant, "ai_service_client", sidecar)
    answer, _ = await _ask(client, token, unit, "What medications am I taking?", endpoint)
    assert answer.startswith(MODEL_DID_NOT_ANSWER) is note
    assert "I found no current medications on record." in answer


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
    assert "I found no current medications on record." in answer


@pytest.mark.asyncio
async def test_an_answer_the_model_breaks_off_keeps_its_sources(client, monkeypatch, ai_hosts):
    from app.api import assistant
    from app.config import get_settings

    token, unit, me = await _ctx(client, "excerpts-broken-off@example.com")
    await _add(
        client, token, unit, "records", member_id=me, record_type="condition", title="Asthma"
    )

    async def body():
        yield b"Your asthma"
        raise httpx.ReadError("gone")

    async def sidecar(_timeout):
        handler = lambda _request: httpx.Response(200, content=body())  # noqa: E731
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(assistant, "ai_service_client", sidecar)
    answer, citations = await _ask(client, token, unit, "Any migraines?", "chat/stream")
    assert answer == f"Your asthma\n\n{MODEL_STOPPED}"
    assert "Conditions" in [c["source"] for c in citations]


@pytest.mark.asyncio
async def test_a_question_about_everyone_says_whose_lists_these_are(client):
    token, unit, me = await _ctx(client, "excerpts-family@example.com")
    question = "Summarise my recent lab results"
    assert OWN_LISTS not in (await _ask(client, token, unit, question))[0]
    await _add(client, token, unit, "members", display_name="Kim")
    assert OWN_LISTS in (await _ask(client, token, unit, question))[0]
    response = await client.post(
        f"/families/{unit}/assistant/chat",
        headers=_auth(token),
        json={"question": question, "member_id": me},
    )
    assert OWN_LISTS not in response.json()["answer"]


@pytest.mark.asyncio
async def test_no_allergy_is_left_out_and_a_reading_has_the_accounts_date(client):
    token, unit, me = await _ctx(client, "excerpts-complete@example.com")
    changed = await client.patch(
        "/me", headers=_auth(token), json={"country": "US", "timezone": "America/Los_Angeles"}
    )
    assert changed.status_code == 200, changed.text
    for i in range(23):
        await _add(
            client, token, unit, "records", member_id=me, record_type="allergy", title=f"Thing {i}"
        )
    answer, _ = await _ask(client, token, unit, "What allergies are on record?")
    assert all(f"- Thing {i}\n" in f"{answer}\n" for i in range(23))
    await _add(
        client,
        token,
        unit,
        "measurements",
        member_id=me,
        metric_type="weight",
        value=100,
        unit="kg",
        measured_at="2026-01-24T02:00:00Z",
    )
    answer, _ = await _ask(client, token, unit, "What is my weight?")
    assert "(01/23/2026)" in answer


@pytest.mark.asyncio
async def test_every_result_of_a_long_panel_is_compared(client):
    token, unit, me = await _ctx(client, "excerpts-long-panel@example.com")
    results = [
        {"analyte": f"custom_{i}", "value": 5, "unit": "u", "ref_low": 1, "ref_high": 9}
        for i in range(31)
    ]
    results.append({**results[0], "analyte": "potassium", "value": 99})
    await _add(
        client,
        token,
        unit,
        "lab-panels",
        member_id=me,
        panel_type="custom",
        panel_name="Everything",
        collected_on="2026-01-05",
        results=results,
    )
    question = "Which results were outside their reference range?"
    answer, _ = await _ask(client, token, unit, question)
    assert "1 of the 32 results in your latest 1 panel is marked outside" in answer
    assert "Potassium 99" in answer
