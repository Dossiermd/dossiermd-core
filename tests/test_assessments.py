"""Clinical assessments: scoring engine + catalog + encrypted CRUD round-trip + isolation."""

from __future__ import annotations

import datetime
import io
import json
import uuid
import zipfile
from dataclasses import replace

import pytest
from sqlalchemy import select

import app.db as db
from app.export.portable import _archive_recorded_at
from app.models.schedule import CalendarEvent, Notification
from app.services import questionnaire_catalog as qcatalog
from tests.account_acceptance import valid_acceptance
from tests.questionnaire_cases import UNAVAILABLE, unavailable_questionnaire  # noqa: F401
from tests.recent_auth_cases import proof_headers

pytestmark = pytest.mark.usefixtures("unavailable_questionnaire")


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    unit = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit, self_id


# --- pure scoring engine (no DB) ------------------------------------------------------


def test_every_third_party_instrument_has_attribution():
    original = {"readiness_checkin"}
    assert qcatalog.get("readiness_checkin").attribution is None
    for key, instrument in qcatalog.CATALOG.items():
        if key not in original:
            assert instrument.attribution and instrument.attribution.strip(), key
            assert len(instrument.attribution) <= 160, key
            # The MRC scale's reuse terms require this exact credit, and the CDC's STEADI
            # brochure carries the authors' permission; no other instrument may claim a
            # permission it was not given.
            if key == "mrc":
                assert "Used with the permission of the Medical Research Council" in (
                    instrument.attribution
                )
            elif key == "steadi":
                assert "adapted with permission of the authors" in instrument.attribution
                assert "CDC does not endorse DossierMD" in instrument.attribution
            elif key == "katz_adl":
                assert "Hartford Institute for Geriatric Nursing" in instrument.attribution
                assert "NYU Rory Meyers College of Nursing" in instrument.attribution
                assert "permission" not in instrument.attribution.lower(), key
            else:
                assert "permission" not in instrument.attribution.lower(), key
            assert "public domain" not in instrument.attribution.lower(), key
            payload = qcatalog.questionnaire_payload(instrument)
            assert payload["attribution"] == instrument.attribution


async def test_catalog_serves_third_party_notices(client):
    token, unit, _ = await _ctx(client, "catalog-notices@example.com")
    resp = await client.get(f"/families/{unit}/questionnaire-catalog", headers=_auth(token))
    assert resp.status_code == 200
    for instrument in resp.json()["questionnaires"]:
        if instrument["key"] != "readiness_checkin":
            assert instrument.get("attribution"), instrument["key"]


def test_scoring_engine_known_instruments():
    # Max scores match the published instruments.
    assert {k: qcatalog.get(k).max_score for k in ("phq9", "gad7")} == {
        "phq9": 27,
        "gad7": 21,
    }
    phq9 = qcatalog.get("phq9")
    # All "nearly every day" → severe.
    score, mx, band = qcatalog.score_answers(phq9, {q.id: 3 for q in phq9.questions})
    assert (score, mx, band.severity, band.label) == (27, 27, "severe", "Severe depression")
    # All zero → minimal.
    assert qcatalog.score_answers(phq9, {q.id: 0 for q in phq9.questions})[2].severity == "none"


def test_scoring_engine_rejects_bad_answers():
    phq9 = qcatalog.get("phq9")
    full = {q.id: 0 for q in phq9.questions}
    with pytest.raises(ValueError, match="missing"):
        qcatalog.score_answers(phq9, {"q1": 0})
    with pytest.raises(ValueError, match="invalid value"):
        qcatalog.score_answers(phq9, {**full, "q1": 9})
    with pytest.raises(ValueError, match="unknown question"):
        qcatalog.score_answers(phq9, {**full, "qZ": 1})


def test_public_domain_instrument_pack():
    """MRC / PHQ-15 / AUDIT-C ship as pure catalog additions (freely usable only —
    MIDAS/RAPID3/SIBDQ are licensed and deliberately NOT bundled)."""
    assert {k: qcatalog.get(k).max_score for k in ("mrc", "phq15", "auditc")} == {
        "mrc": 5,
        "phq15": 30,
        "auditc": 12,
    }
    # The MRC scale is the 1959 grades 1-5, never the modified 0-4 mMRC.
    assert qcatalog.get("mmrc") is None
    mrc = qcatalog.get("mrc")
    assert [o.value for o in mrc.questions[0].options] == [1, 2, 3, 4, 5]
    # MRC grade 3 is the treatment-conversation threshold band.
    _, _, band = qcatalog.score_answers(mrc, {"q1": 3})
    assert band.severity == "moderate" and band.advice
    _, _, band = qcatalog.score_answers(mrc, {"q1": 2})
    assert band.severity == "low"
    # AUDIT-C: 3 (all first question) crosses the female screening threshold band.
    auditc = qcatalog.get("auditc")
    _, _, band = qcatalog.score_answers(auditc, {"q1": 3, "q2": 0, "q3": 0})
    assert band.severity == "low" and "3 or more for women" in band.advice
    # PHQ-15: fifteen 0–2 items; all "bothered a lot" → high band.
    phq15 = qcatalog.get("phq15")
    score, mx, band = qcatalog.score_answers(phq15, {q.id: 2 for q in phq15.questions})
    assert (score, mx, band.severity) == (30, 30, "high")


def test_count_question_scoring():
    """The engine's count input: a bounded integer whose value IS the score
    contribution (unlocks day-count instruments; no bundled instrument uses it yet)."""
    q = qcatalog.Questionnaire(
        key="_test_count",
        name="Test",
        short_name="T",
        category="mental_health",
        description="",
        instructions="",
        questions=(
            qcatalog.Question(id="d1", text="On how many days…", input="count", count_max=90),
            qcatalog.Question(
                id="o1", text="Pick one", options=qcatalog._opts(("No", 0), ("Yes", 1))
            ),
        ),
        bands=(qcatalog.Band(min=0, max=91, label="Any", severity="none"),),
    )
    assert q.max_score == 91
    score, mx, band = qcatalog.score_answers(q, {"d1": 45, "o1": 1})
    assert (score, mx, band.label) == (46, 91, "Any")
    with pytest.raises(ValueError, match="out of range"):
        qcatalog.score_answers(q, {"d1": 91, "o1": 0})
    with pytest.raises(ValueError, match="out of range"):
        qcatalog.score_answers(q, {"d1": -1, "o1": 0})
    # The serialized payload carries the input kind + bounds for generic rendering.
    payload = qcatalog.questionnaire_payload(q)
    d1 = next(x for x in payload["questions"] if x["id"] == "d1")
    assert (d1["input"], d1["count_min"], d1["count_max"]) == ("count", 0, 90)


def test_readiness_checkin_instrument():
    """The code-only training-readiness pulse: five 0–3 items, HIGHER = BETTER (an
    ability-scale direction like Katz/Lawton), band labels double as training advice."""
    r = qcatalog.get("readiness_checkin")
    assert r is not None and r.higher_is_worse is False
    assert r.max_score == 15 and len(r.questions) == 5
    # Soreness is reverse-worded: "Not sore at all" is the good end (3).
    q2 = {o.label: o.value for o in next(q for q in r.questions if q.id == "q2").options}
    assert q2["Not sore at all"] == 3 and q2["Very sore"] == 0
    # All-zero → the take-it-easy band; all-3 → primed.
    _, _, band = qcatalog.score_answers(r, {q.id: 0 for q in r.questions})
    assert band.severity == "moderate" and band.label.startswith("Take it easy")
    _, _, band = qcatalog.score_answers(r, {q.id: 3 for q in r.questions})
    assert band.severity == "none" and band.label.startswith("Primed")
    # The mid band ("Train as planned") covers 6–10.
    _, _, band = qcatalog.score_answers(r, {"q1": 2, "q2": 2, "q3": 2, "q4": 0, "q5": 0})
    assert band.label == "Train as planned"


def test_steadi_weighting():
    # STEADI q1 ("fallen in the past year") is weighted 2 points.
    sq1 = next(q for q in qcatalog.get("steadi").questions if q.id == "q1")
    assert max(o.value for o in sq1.options) == 2


# --- API: catalog + CRUD round-trip ---------------------------------------------------


@pytest.mark.asyncio
async def test_questionnaire_catalog_endpoint(client):
    token, unit, _me = await _ctx(client, "assess-cat@example.com")
    resp = await client.get(f"/families/{unit}/questionnaire-catalog", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    keys = {q["key"] for q in resp.json()["questionnaires"]}
    assert {"phq9", "gad7", "katz_adl", "steadi", UNAVAILABLE} <= keys
    phq9 = next(q for q in resp.json()["questionnaires"] if q["key"] == "phq9")
    assert len(phq9["questions"]) == 9 and phq9["max_score"] == 27
    assert phq9["bands"] and phq9["questions"][0]["options"]
    availability = {q["key"]: q["available_for_new"] for q in resp.json()["questionnaires"]}
    assert availability[UNAVAILABLE] is False
    assert availability["phq9"] is True


@pytest.mark.asyncio
async def test_assessment_crud_round_trip(client):
    token, unit, me = await _ctx(client, "assess@example.com")
    catalog = (
        await client.get(f"/families/{unit}/questionnaire-catalog", headers=_auth(token))
    ).json()["questionnaires"]
    phq9 = next(q for q in catalog if q["key"] == "phq9")
    answers = {q["id"]: 1 for q in phq9["questions"]}  # all "several days" → 9 → mild

    created = await client.post(
        f"/families/{unit}/assessments",
        json={
            "member_id": me,
            "questionnaire_key": "phq9",
            "taken_on": "2026-06-01",
            "answers": answers,
            "notes": "after a rough fortnight",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    # Server is authoritative for the score + interpretation.
    assert body["score"] == 9 and body["max_score"] == 27
    assert body["band_severity"] == "low" and body["interpretation"] == "Mild depression"
    # Answering EVERY item "several days" endorses item 9 too, so the rendered severity is
    # escalated above the band's.
    assert body["severity"] == "high"
    assert [f["question_id"] for f in body["flags"]] == ["q9"]

    # Listed back, decrypted through the boundary.
    listed = await client.get(
        f"/families/{unit}/assessments", params={"member_id": me}, headers=_auth(token)
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    got = listed.json()[0]
    assert (
        got["score"] == 9
        and got["answers"] == answers
        and got["notes"] == "after a rough fortnight"
    )

    # Filter by questionnaire_key.
    none = await client.get(
        f"/families/{unit}/assessments",
        params={"member_id": me, "questionnaire_key": "gad7"},
        headers=_auth(token),
    )
    assert none.json() == []

    deleted = await client.delete(
        f"/families/{unit}/assessments/{body['id']}", headers=_auth(token)
    )
    assert deleted.status_code == 204
    assert (await client.get(f"/families/{unit}/assessments", headers=_auth(token))).json() == []


@pytest.mark.asyncio
async def test_assessment_rejects_invalid(client):
    token, unit, me = await _ctx(client, "assess-bad@example.com")
    # Unknown questionnaire.
    r1 = await client.post(
        f"/families/{unit}/assessments",
        json={
            "member_id": me,
            "questionnaire_key": "nope",
            "taken_on": "2026-06-01",
            "answers": {},
        },
        headers=_auth(token),
    )
    assert r1.status_code == 422
    # Incomplete answers.
    r2 = await client.post(
        f"/families/{unit}/assessments",
        json={
            "member_id": me,
            "questionnaire_key": "gad7",
            "taken_on": "2026-06-01",
            "answers": {"q1": 1},
        },
        headers=_auth(token),
    )
    assert r2.status_code == 422


@pytest.mark.asyncio
async def test_assessment_retake_reminder_suppressed_once_taken(client, tick_reminders):
    """A recurring re-take reminder (event_type=assessment + questionnaire_key) surfaces as a
    notification carrying the key for the deep-link, and self-suppresses once the questionnaire
    is taken that day (decoupled self-log model, like sleep/cycle)."""
    token, unit, me = await _ctx(client, "assess-remind@example.com")
    today = datetime.date.today().isoformat()
    ev = await client.post(
        f"/families/{unit}/events",
        json={
            "member_id": me,
            "event_type": "assessment",
            "questionnaire_key": "phq9",
            "scheduled_for": today,
            "recurrence_interval": 1,
            "recurrence_unit": "month",
            "reminder_days_before": 0,
            "title": "Re-take PHQ-9",
        },
        headers=_auth(token),
    )
    assert ev.status_code == 201, ev.text
    assert ev.json()["questionnaire_key"] == "phq9"

    await (
        tick_reminders()
    )  # the worker generates the due reminder (GET /notifications is read-only)
    notifs = (await client.get(f"/families/{unit}/notifications", headers=_auth(token))).json()
    asmt = [n for n in notifs if n.get("event_type") == "assessment"]
    assert asmt and asmt[0]["questionnaire_key"] == "phq9"

    # Taking the questionnaire today satisfies the reminder → it disappears from notifications.
    phq9 = qcatalog.get("phq9")
    made = await client.post(
        f"/families/{unit}/assessments",
        json={
            "member_id": me,
            "questionnaire_key": "phq9",
            "taken_on": today,
            "answers": {q.id: 0 for q in phq9.questions},
        },
        headers=_auth(token),
    )
    assert made.status_code == 201, made.text
    notifs2 = (await client.get(f"/families/{unit}/notifications", headers=_auth(token))).json()
    assert not [n for n in notifs2 if n.get("event_type") == "assessment"]


@pytest.mark.asyncio
async def test_assessments_isolated_per_family(client):
    a_token, a_unit, a_me = await _ctx(client, "assess-a@example.com")
    b_token, b_unit, _b = await _ctx(client, "assess-b@example.com")
    cat = (
        await client.get(f"/families/{a_unit}/questionnaire-catalog", headers=_auth(a_token))
    ).json()["questionnaires"]
    gad7 = next(q for q in cat if q["key"] == "gad7")
    made = await client.post(
        f"/families/{a_unit}/assessments",
        json={
            "member_id": a_me,
            "questionnaire_key": "gad7",
            "taken_on": "2026-06-02",
            "answers": {q["id"]: 0 for q in gad7["questions"]},
        },
        headers=_auth(a_token),
    )
    assert made.status_code == 201
    # B can't see or delete A's assessment.
    assert (
        await client.get(f"/families/{b_unit}/assessments", headers=_auth(b_token))
    ).json() == []
    resp = await client.delete(
        f"/families/{b_unit}/assessments/{made.json()['id']}", headers=_auth(b_token)
    )
    assert resp.status_code == 404


# --- Per-item risk flags (fire regardless of the total score) --------------------


def test_item_flag_fires_regardless_of_total_score():
    """PHQ-9 item 9 (self-harm ideation) must flag on ANY positive answer, even when the
    total lands in the "Minimal depression" band. Regression for the audit's headline bug:
    q9=3 with everything else 0 scored 3/27 and displayed a green "Minimal depression"
    badge with no advice at all."""
    phq9 = qcatalog.get("phq9")
    clean = {q.id: 0 for q in phq9.questions}

    # Nothing endorsed → no flags.
    assert qcatalog.fired_flags(phq9, clean) == ()

    # Only item 9, at its lowest positive value.
    flags = qcatalog.fired_flags(phq9, {**clean, "q9": 1})
    assert len(flags) == 1
    assert flags[0].question_id == "q9"
    assert flags[0].crisis is True
    assert flags[0].severity == "high"

    # …and at its highest. The total is still 3/27 → "Minimal depression".
    answers = {**clean, "q9": 3}
    score, _mx, band = qcatalog.score_answers(phq9, answers)
    assert (score, band.severity, band.label) == (3, "none", "Minimal depression")
    # But the effective severity the clients render is escalated by the flag.
    assert qcatalog.fired_flags(phq9, answers)
    assert qcatalog.effective_severity(phq9, answers) == "high"


def test_item_flag_never_lowers_severity():
    """A flag may only raise the badge. All-3s is already "severe"; the "high" flag must
    not pull it down."""
    phq9 = qcatalog.get("phq9")
    answers = {q.id: 3 for q in phq9.questions}
    _s, _m, band = qcatalog.score_answers(phq9, answers)
    assert band.severity == "severe"
    assert qcatalog.effective_severity(phq9, answers) == "severe"


def test_unflagged_instruments_have_no_flags():
    """Only instruments with a genuine item-level rule carry one — a readiness check-in
    must not sprout a crisis callout even when every item is at its maximum."""
    for key in ("gad7", "auditc", "readiness_checkin", "katz_adl"):
        q = qcatalog.get(key)
        top = {
            question.id: (
                question.count_max
                if question.input == "count"
                else max(o.value for o in question.options)
            )
            for question in q.questions
        }
        assert qcatalog.fired_flags(q, top) == (), key


def test_every_item_flag_points_at_a_real_question():
    """Drift guard: a flag naming a question id the instrument doesn't have would silently
    never fire."""
    for key, q in qcatalog.CATALOG.items():
        ids = {question.id for question in q.questions}
        for flag in q.item_flags:
            assert flag.question_id in ids, f"{key}: {flag.question_id}"
            assert flag.severity in qcatalog.SEVERITY_RANK
            assert flag.label and flag.advice


# --- Crisis resources ------------------------------------------------------------


def test_crisis_resources_table():
    """A Tier-0 lookup keyed on ISO-3166 alpha-2, with an EU-wide and then a global
    fallback — so the instruction and the means always ship together."""
    gb = qcatalog.crisis_resources_for("GB")
    assert gb["country"] == "GB"
    assert any("116 123" in ln["number"] for ln in gb["lines"])

    us = qcatalog.crisis_resources_for("US")
    assert any("988" in ln["number"] for ln in us["lines"])

    # An EU/EEA member with no explicit entry falls back to the EU-harmonised number.
    ee = qcatalog.crisis_resources_for("EE")
    assert any("116 123" in ln["number"] for ln in ee["lines"])

    # Unknown / absent country still yields a usable target, never a bare instruction.
    for country in (None, "ZZ", ""):
        res = qcatalog.crisis_resources_for(country)
        assert res["fallback_url"].startswith("https://")
        assert res["emergency_hint"]

    # Every seeded line is complete enough to act on.
    for code, lines in qcatalog.CRISIS_RESOURCES.items():
        assert len(code) == 2 and code.isupper()
        for line in lines:
            assert line.name and line.number


def test_lowercase_country_code_resolves():
    """`User.country` is stored as given; the lookup must not care about case."""
    assert qcatalog.crisis_resources_for("gb")["country"] == "GB"


def test_every_severe_band_carries_its_own_advice():
    """The apps show it with the result; most severe totals get no crisis lines."""
    severe = {
        key: band.advice
        for key, q in qcatalog.CATALOG.items()
        for band in q.bands
        if band.severity == "severe"
    }
    assert "mrc" in severe
    assert all(severe.values()), severe


def test_crisis_prose_removed_from_band_advice():
    """No band may tell the user to "contact a crisis line" any more — the resources
    component carries the means, so the instruction never ships without it."""
    for key, q in qcatalog.CATALOG.items():
        for band in q.bands:
            assert "crisis line" not in (band.advice or "").lower(), key


@pytest.mark.asyncio
async def test_crisis_resources_served_with_the_catalog(client):
    """Served from the catalog endpoint (Tier-0 reference data) so the table is updatable
    without a client release, and keyed off the caller's account country."""
    token, unit, _me = await _ctx(client, "assess-crisis@example.com")
    await client.patch("/me", json={"country": "GB"}, headers=_auth(token))
    body = (
        await client.get(f"/families/{unit}/questionnaire-catalog", headers=_auth(token))
    ).json()
    assert body["crisis_resources"]["country"] == "GB"
    assert body["crisis_resources"]["lines"]
    # Item flags ride the definition so every client can render them.
    phq9 = next(q for q in body["questionnaires"] if q["key"] == "phq9")
    assert any(f["question_id"] == "q9" and f["crisis"] for f in phq9["item_flags"])
    assert next(q for q in body["questionnaires"] if q["key"] == "gad7")["item_flags"] == []


@pytest.mark.asyncio
async def test_assessment_create_returns_flags_and_escalated_severity(client):
    """End-to-end: the audit's headline reproduction, now flagged."""
    token, unit, me = await _ctx(client, "assess-flag@example.com")
    phq9 = qcatalog.get("phq9")
    answers = {q.id: 0 for q in phq9.questions} | {"q9": 3}
    created = await client.post(
        f"/families/{unit}/assessments",
        json={
            "member_id": me,
            "questionnaire_key": "phq9",
            "taken_on": "2026-06-01",
            "answers": answers,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["score"] == 3  # the number is unchanged…
    assert body["interpretation"] == "Minimal depression"  # …and so is the band label…
    assert body["severity"] == "high"  # …but the badge is no longer green.
    assert body["band_severity"] == "none"  # the un-escalated band is still available
    assert [f["question_id"] for f in body["flags"]] == ["q9"]
    assert body["flags"][0]["crisis"] is True

    # …and it survives the encrypt → decrypt round trip.
    listed = (
        await client.get(
            f"/families/{unit}/assessments", params={"member_id": me}, headers=_auth(token)
        )
    ).json()
    assert listed[0]["severity"] == "high"
    assert [f["question_id"] for f in listed[0]["flags"]] == ["q9"]


@pytest.mark.asyncio
async def test_flags_recomputed_for_rows_written_before_this_shipped(client):
    """Rows stored before item flags existed have no `flags` key in their Tier-1 payload. Absent must mean
    "recompute from the answers", never "empty because safe" — the answers are already in
    hand after decrypt, so it is free."""
    import json as _json

    from sqlalchemy import select

    from app.models.assessment import Assessment
    from app.security.boundary import open_family_cipher

    token, unit, me = await _ctx(client, "assess-legacy@example.com")
    phq9 = qcatalog.get("phq9")
    answers = {q.id: 0 for q in phq9.questions} | {"q9": 2}
    created = await client.post(
        f"/families/{unit}/assessments",
        json={
            "member_id": me,
            "questionnaire_key": "phq9",
            "taken_on": "2026-06-02",
            "answers": answers,
        },
        headers=_auth(token),
    )
    assert created.status_code == 201

    # Rewrite the payload the way the code before item flags did: no `flags`, no `band_severity`.
    # `app.db` is imported as a module, not `SessionLocal` by name — the client fixture
    # rebinds the attribute, so a name-bound import would capture the real engine.
    import app.db as _db
    from app.security.principal import Principal

    async with _db.SessionLocal() as session:
        row = (await session.execute(select(Assessment))).scalars().one()
        principal = Principal.worker("test-backfill")
        async with open_family_cipher(session, row.family_id, principal, reason="test") as c:
            payload = _json.loads(
                c.decrypt_str(row.payload_ciphertext, context=row.aad_context("payload_ciphertext"))
            )
            payload.pop("flags", None)
            payload.pop("band_severity", None)
            # An older row's `severity` IS the band severity — no escalation existed.
            assert payload["severity"] == "high"  # what the new writer stored
            payload["severity"] = "none"  # what the old writer would have stored
            row.payload_ciphertext = c.encrypt_str(
                _json.dumps(payload), context=row.aad_context("payload_ciphertext")
            )
        await session.commit()

    listed = (await client.get(f"/families/{unit}/assessments", headers=_auth(token))).json()
    assert [f["question_id"] for f in listed[0]["flags"]] == ["q9"]
    assert listed[0]["severity"] == "high"


def test_resolve_stored_is_the_one_reader():
    """`resolve_stored` is shared by the list endpoint and the physician report, so the two
    can never disagree about a pre-flag row."""
    phq9 = qcatalog.get("phq9")
    answers = {q.id: 0 for q in phq9.questions} | {"q9": 2}

    # A row written by the CURRENT writer: fields are read back verbatim.
    modern = {"answers": answers, "severity": "high", "band_severity": "none", "flags": []}
    assert qcatalog is not None
    from app.services import assessment as assessment_service

    sev, band, flags = assessment_service.resolve_stored("phq9", modern)
    assert (sev, band, flags) == ("high", "none", [])

    # A row written BEFORE item flags existed: no `flags`, and `severity` IS the band's.
    legacy = {"answers": answers, "severity": "none"}
    sev, band, flags = assessment_service.resolve_stored("phq9", legacy)
    assert band == "none"
    assert sev == "high"  # recomputed, not "empty because safe"
    assert [f["question_id"] for f in flags] == ["q9"]

    # An imported row brings the raised severity without the flags that raised it. A server that
    # doesn't know the questionnaire can't work them out, and still never shows it as calm.
    imported = {"answers": answers, "severity": "high", "band_severity": "none"}
    assert assessment_service.resolve_stored("gone", imported) == ("high", "none", [])

    # An unknown questionnaire (a catalog entry retired after the row was written) degrades
    # to the stored values rather than raising.
    sev, band, flags = assessment_service.resolve_stored("gone", legacy)
    assert (sev, band, flags) == ("none", "none", [])


@pytest.mark.asyncio
async def test_physician_report_shows_the_escalated_severity(client):
    """The report is what a CLINICIAN reads — it must not show a calm "none" for a take the
    app itself shows as "high"."""
    token, unit, me = await _ctx(client, "assess-report@example.com")
    phq9 = qcatalog.get("phq9")
    answers = {q.id: 0 for q in phq9.questions} | {"q9": 3}
    made = await client.post(
        f"/families/{unit}/assessments",
        json={
            "member_id": me,
            "questionnaire_key": "phq9",
            "taken_on": "2026-06-01",
            "answers": answers,
        },
        headers=_auth(token),
    )
    assert made.status_code == 201, made.text

    report = await client.get(
        f"/families/{unit}/members/{me}/report",
        params={"sections": "assessments"},
        headers=_auth(token),
    )
    assert report.status_code == 200, report.text
    items = report.json()["assessments"]
    assert len(items) == 1
    assert items[0]["score"] == 3
    assert items[0]["interpretation"] == "Minimal depression"
    assert items[0]["severity"] == "high"


# --- Correcting a saved assessment -----------------------------------------------


@pytest.mark.asyncio
async def test_assessment_patch_date_and_notes(client):
    """A mistyped date or a forgotten note shouldn't mean delete-and-redo — which, with only
    create/list/delete, was the ONLY correction path.
    The ANSWERS stay immutable: editing them would silently rewrite a scored clinical
    result, so a different answer is a different take."""
    token, unit, me = await _ctx(client, "assess-edit@example.com")
    phq9 = qcatalog.get("phq9")
    answers = {q.id: 1 for q in phq9.questions}
    created = (
        await client.post(
            f"/families/{unit}/assessments",
            json={
                "member_id": me,
                "questionnaire_key": "phq9",
                "taken_on": "2026-06-01",
                "answers": answers,
                "notes": "typo",
            },
            headers=_auth(token),
        )
    ).json()

    patched = await client.patch(
        f"/families/{unit}/assessments/{created['id']}",
        json={"taken_on": "2026-06-03", "notes": "after a rough fortnight"},
        headers=_auth(token),
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["taken_on"] == "2026-06-03"
    assert body["notes"] == "after a rough fortnight"
    # Score, band, flags and answers are untouched by an edit.
    assert body["score"] == created["score"]
    assert body["answers"] == created["answers"]
    assert body["severity"] == created["severity"]
    assert body["flags"] == created["flags"]

    # Persisted, not just echoed.
    listed = (await client.get(f"/families/{unit}/assessments", headers=_auth(token))).json()
    assert listed[0]["taken_on"] == "2026-06-03"
    assert listed[0]["notes"] == "after a rough fortnight"


@pytest.mark.asyncio
async def test_assessment_patch_clears_notes_and_partial_updates(client):
    token, unit, me = await _ctx(client, "assess-edit2@example.com")
    phq9 = qcatalog.get("phq9")
    created = (
        await client.post(
            f"/families/{unit}/assessments",
            json={
                "member_id": me,
                "questionnaire_key": "phq9",
                "taken_on": "2026-06-01",
                "answers": {q.id: 0 for q in phq9.questions},
                "notes": "remove me",
            },
            headers=_auth(token),
        )
    ).json()
    # Only the note — the date is left alone.
    r = await client.patch(
        f"/families/{unit}/assessments/{created['id']}",
        json={"notes": None},
        headers=_auth(token),
    )
    assert r.status_code == 200
    assert r.json()["notes"] is None
    assert r.json()["taken_on"] == "2026-06-01"
    # An empty body is a no-op, not an error.
    r2 = await client.patch(
        f"/families/{unit}/assessments/{created['id']}", json={}, headers=_auth(token)
    )
    assert r2.status_code == 200 and r2.json()["taken_on"] == "2026-06-01"


@pytest.mark.asyncio
async def test_assessment_patch_audits_a_no_op_as_a_read(client):
    """A PATCH with no fields still DECRYPTS this take's Tier-1 answers to build the
    response, so it must leave an action-level audit row — as a read, not an edit. The
    original code took an early return for that case and recorded nothing, so a decrypt of
    medical data was invisible in the log beside a mutating path that was not."""
    token, unit, me = await _ctx(client, "assess-audit@example.com")
    phq9 = qcatalog.get("phq9")
    created = (
        await client.post(
            f"/families/{unit}/assessments",
            json={
                "member_id": me,
                "questionnaire_key": "phq9",
                "taken_on": "2026-06-01",
                "answers": {q.id: 0 for q in phq9.questions},
            },
            headers=_auth(token),
        )
    ).json()

    def _actions_for(rows: list[dict]) -> list[str]:
        return [r["action"] for r in rows if r.get("resource") == created["id"]]

    # A no-op PATCH → assessment_read.
    r = await client.patch(
        f"/families/{unit}/assessments/{created['id']}", json={}, headers=_auth(token)
    )
    assert r.status_code == 200
    log = (await client.get(f"/families/{unit}/audit", headers=_auth(token))).json()
    assert "assessment_read" in _actions_for(log)
    assert "assessment_update" not in _actions_for(log)

    # A real edit → assessment_update.
    r2 = await client.patch(
        f"/families/{unit}/assessments/{created['id']}",
        json={"notes": "corrected"},
        headers=_auth(token),
    )
    assert r2.status_code == 200
    log2 = (await client.get(f"/families/{unit}/audit", headers=_auth(token))).json()
    assert "assessment_update" in _actions_for(log2)
    # The crypto boundary is audited on BOTH paths regardless.
    assert "key_unwrap" in [r["action"] for r in log2]


@pytest.mark.asyncio
async def test_assessment_patch_is_family_scoped(client):
    """IDOR guard: the path family_id is checked, never the caller-supplied row id alone."""
    a_token, a_unit, a_me = await _ctx(client, "assess-edit-a@example.com")
    b_token, b_unit, _b = await _ctx(client, "assess-edit-b@example.com")
    phq9 = qcatalog.get("phq9")
    made = (
        await client.post(
            f"/families/{a_unit}/assessments",
            json={
                "member_id": a_me,
                "questionnaire_key": "phq9",
                "taken_on": "2026-06-01",
                "answers": {q.id: 0 for q in phq9.questions},
            },
            headers=_auth(a_token),
        )
    ).json()
    resp = await client.patch(
        f"/families/{b_unit}/assessments/{made['id']}",
        json={"notes": "not yours"},
        headers=_auth(b_token),
    )
    assert resp.status_code == 404


# --- The list endpoint is bounded ------------------------------------------------


@pytest.mark.asyncio
async def test_assessment_list_has_a_default_limit(client):
    """An unfiltered list must not return (and decrypt) every assessment ever recorded.
    Newest-first ordering already exists, so a default cap is the whole fix; `limit` still
    opts into more."""
    token, unit, me = await _ctx(client, "assess-cap@example.com")
    phq9 = qcatalog.get("phq9")
    answers = {q.id: 0 for q in phq9.questions}
    for day in range(1, 8):
        r = await client.post(
            f"/families/{unit}/assessments",
            json={
                "member_id": me,
                "questionnaire_key": "phq9",
                "taken_on": f"2026-06-{day:02d}",
                "answers": answers,
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text

    import app.api.assessments as assessments_api

    original = assessments_api.DEFAULT_LIST_LIMIT
    assessments_api.DEFAULT_LIST_LIMIT = 3
    try:
        capped = (await client.get(f"/families/{unit}/assessments", headers=_auth(token))).json()
        assert len(capped) == 3
        # Newest-first, so the cap keeps the most recent takes.
        assert [a["taken_on"] for a in capped] == ["2026-06-07", "2026-06-06", "2026-06-05"]
        # An explicit limit still wins.
        all_rows = (
            await client.get(
                f"/families/{unit}/assessments", params={"limit": 100}, headers=_auth(token)
            )
        ).json()
        assert len(all_rows) == 7
    finally:
        assessments_api.DEFAULT_LIST_LIMIT = original


async def test_same_day_takes_list_the_last_recorded_first(client):
    """A warning shows for the latest take, so the order within a day has to be defined."""
    from app.models.assessment import Assessment

    token, unit, me = await _ctx(client, "assess-same-day@example.com")
    ids = []
    for value in (0, 1):
        r = await client.post(
            f"/families/{unit}/assessments",
            json={
                "member_id": me,
                "questionnaire_key": "phq9",
                "taken_on": "2026-06-01",
                "answers": {q.id: value for q in qcatalog.get("phq9").questions},
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])

    noon = datetime.datetime(2026, 6, 1, 12, tzinfo=datetime.UTC)
    # Both ways round, so neither insertion order nor id order can pass by luck.
    for newest_first in (ids, ids[::-1]):
        async with db.SessionLocal() as s:
            for hours, assessment_id in enumerate(newest_first):
                row = await s.get(Assessment, uuid.UUID(assessment_id))
                row.created_at = noon - datetime.timedelta(hours=hours)
            await s.commit()
        listed = await client.get(f"/families/{unit}/assessments", headers=_auth(token))
        assert [a["id"] for a in listed.json()] == newest_first


@pytest.mark.asyncio
async def test_a_restored_take_keeps_its_place_among_the_takes_of_its_day(client):
    token, unit, me = await _ctx(client, "assess-restore@example.com")
    url = f"/families/{unit}/assessments"

    async def post(value, **extra):
        body = {
            "member_id": me,
            "questionnaire_key": "phq9",
            "taken_on": "2026-06-01",
            "answers": {q.id: value for q in qcatalog.get("phq9").questions},
        } | extra
        return await client.post(url, json=body, headers=_auth(token))

    async def take(value, **extra):
        r = await post(value, **extra)
        assert r.status_code == 201, r.text
        return r.json()

    older = await take(0, recorded_at="2026-06-01T09:00:00Z")
    newer = await take(3, recorded_at="2026-06-01T10:00:00Z")
    deleted = await client.delete(f"{url}/{older['id']}", headers=_auth(token))
    assert deleted.status_code == 204
    restored = await take(0, recorded_at=older["created_at"])
    listed = (await client.get(url, headers=_auth(token))).json()
    assert [a["id"] for a in listed] == [newer["id"], restored["id"]]

    # A time in the future can't hold the first place for good.
    ahead = await take(1, recorded_at="2999-01-01T00:00:00Z")
    assert datetime.datetime.fromisoformat(ahead["created_at"]).year < 2999
    # Nor can one that doesn't fit a time in UTC reach the database.
    for extreme in ("0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"):
        assert (await post(1, recorded_at=extreme)).status_code == 422


def test_unavailable_definition_stays_readable_but_is_not_available_for_new():
    retired = qcatalog.get(UNAVAILABLE)
    assert retired is not None and retired.questions
    assert qcatalog.questionnaire_payload(retired)["available_for_new"] is False
    assert qcatalog.questionnaire_payload(qcatalog.get("phq9"))["available_for_new"] is True


async def test_new_unavailable_assessment_is_refused(client):
    token, unit, member = await _ctx(client, "unavailable-new@example.com")
    retired = qcatalog.get(UNAVAILABLE)
    response = await client.post(
        f"/families/{unit}/assessments",
        json={
            "member_id": member,
            "questionnaire_key": UNAVAILABLE,
            "taken_on": "2026-10-12",
            "answers": {q.id: 0 for q in retired.questions},
        },
        headers=_auth(token),
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == "This questionnaire isn't available for new assessments."
    assert (await client.get(f"/families/{unit}/assessments", headers=_auth(token))).json() == []


async def test_new_unavailable_assessment_reminder_is_refused(client, monkeypatch):
    monkeypatch.setattr("app.api.schedule._today", lambda: datetime.date(2026, 10, 12))
    token, unit, member = await _ctx(client, "unavailable-reminder-new@example.com")
    response = await client.post(
        f"/families/{unit}/events",
        json={
            "member_id": member,
            "event_type": "assessment",
            "questionnaire_key": UNAVAILABLE,
            "scheduled_for": "2026-10-12",
            "recurrence_interval": 1,
            "recurrence_unit": "month",
            "title": "Re-take the screener",
        },
        headers=_auth(token),
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == "This questionnaire isn't available for new assessments."
    assert (await client.get(f"/families/{unit}/events", headers=_auth(token))).json() == []


async def test_existing_unavailable_reminder_create_replay_survives_disable(client, monkeypatch):
    monkeypatch.setattr("app.api.schedule._today", lambda: datetime.date(2026, 10, 12))
    token, unit, member = await _ctx(client, "unavailable-reminder-replay@example.com")
    path = f"/families/{unit}/events"
    headers = {**_auth(token), "Idempotency-Key": uuid.uuid4().hex}
    body = {
        "member_id": member,
        "event_type": "assessment",
        "questionnaire_key": UNAVAILABLE,
        "scheduled_for": "2026-10-12",
        "recurrence_interval": 1,
        "recurrence_unit": "month",
        "title": "Re-take the screener",
    }
    with monkeypatch.context() as legacy:
        legacy.setitem(
            qcatalog.CATALOG,
            UNAVAILABLE,
            replace(qcatalog.get(UNAVAILABLE), available_for_new=True),
        )
        created = await client.post(path, json=body, headers=headers)
    assert created.status_code == 201, created.text
    replayed = await client.post(path, json=body, headers=headers)
    assert replayed.status_code == 201, replayed.text
    assert replayed.json()["id"] == created.json()["id"]
    assert replayed.json()["questionnaire_key"] == UNAVAILABLE
    events = await client.get(path, headers=_auth(token))
    assert events.status_code == 200, events.text
    assert [event["id"] for event in events.json()] == [created.json()["id"]]
    # A fresh key still attempts a new create, so disabling the definition refuses it.
    refused = await client.post(
        path, json=body, headers={**_auth(token), "Idempotency-Key": uuid.uuid4().hex}
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == "This questionnaire isn't available for new assessments."


@pytest.mark.parametrize(
    "current_key, new_key, expected_status",
    [
        ("phq9", UNAVAILABLE, 422),
        (UNAVAILABLE, UNAVAILABLE, 200),
        (UNAVAILABLE, "phq9", 200),
        (UNAVAILABLE, None, 200),
    ],
)
async def test_assessment_reminder_patch_validates_effective_change(
    client, monkeypatch, current_key, new_key, expected_status
):
    monkeypatch.setattr("app.api.schedule._today", lambda: datetime.date(2026, 10, 12))
    token, unit, member = await _ctx(client, "unavailable-reminder-change@example.com")
    with monkeypatch.context() as legacy:
        legacy.setitem(
            qcatalog.CATALOG,
            UNAVAILABLE,
            replace(qcatalog.get(UNAVAILABLE), available_for_new=True),
        )
        created = await client.post(
            f"/families/{unit}/events",
            json={
                "member_id": member,
                "event_type": "assessment",
                "questionnaire_key": current_key,
                "scheduled_for": "2026-10-12",
                "title": "Re-take questionnaire",
            },
            headers=_auth(token),
        )
    assert created.status_code == 201, created.text
    response = await client.patch(
        f"/families/{unit}/events/{created.json()['id']}",
        json={"questionnaire_key": new_key, "title": "Unavailable re-take"},
        headers=_auth(token),
    )
    assert response.status_code == expected_status, response.text
    if expected_status == 422:
        assert response.json()["detail"] == (
            "This questionnaire isn't available for new assessments."
        )
    else:
        assert response.json()["questionnaire_key"] == new_key
        assert response.json()["title"] == "Unavailable re-take"
    event = (await client.get(f"/families/{unit}/events", headers=_auth(token))).json()[0]
    assert event["event_type"] == "assessment"
    assert event["questionnaire_key"] == (current_key if expected_status == 422 else new_key)
    assert event["title"] == (
        "Re-take questionnaire" if expected_status == 422 else "Unavailable re-take"
    )


async def test_assessment_reminder_patch_cannot_restore_unavailable_type(client, monkeypatch):
    monkeypatch.setattr("app.api.schedule._today", lambda: datetime.date(2026, 10, 12))
    token, unit, member = await _ctx(client, "unavailable-reminder-type-change@example.com")
    with monkeypatch.context() as legacy:
        legacy.setitem(
            qcatalog.CATALOG,
            UNAVAILABLE,
            replace(qcatalog.get(UNAVAILABLE), available_for_new=True),
        )
        created = await client.post(
            f"/families/{unit}/events",
            json={
                "member_id": member,
                "event_type": "assessment",
                "questionnaire_key": UNAVAILABLE,
                "scheduled_for": "2026-10-12",
                "title": "Historical event",
            },
            headers=_auth(token),
        )
    assert created.status_code == 201, created.text
    path = f"/families/{unit}/events/{created.json()['id']}"
    appointment = await client.patch(path, json={"event_type": "appointment"}, headers=_auth(token))
    assert appointment.status_code == 200, appointment.text
    assert appointment.json()["questionnaire_key"] == UNAVAILABLE
    restored = await client.patch(
        path,
        json={"event_type": "assessment", "title": "Unavailable re-take"},
        headers=_auth(token),
    )
    assert restored.status_code == 422, restored.text
    assert restored.json()["detail"] == "This questionnaire isn't available for new assessments."
    event = (await client.get(f"/families/{unit}/events", headers=_auth(token))).json()[0]
    assert event["event_type"] == "appointment"
    assert event["questionnaire_key"] == UNAVAILABLE
    assert event["title"] == "Historical event"


async def test_existing_unavailable_reminder_can_be_edited_and_deleted(client, monkeypatch):
    monkeypatch.setattr("app.api.schedule._today", lambda: datetime.date(2026, 10, 12))
    token, unit, member = await _ctx(client, "unavailable-reminder-manage@example.com")
    with monkeypatch.context() as legacy:
        legacy.setitem(
            qcatalog.CATALOG,
            UNAVAILABLE,
            replace(qcatalog.get(UNAVAILABLE), available_for_new=True),
        )
        created = await client.post(
            f"/families/{unit}/events",
            json={
                "member_id": member,
                "event_type": "assessment",
                "questionnaire_key": UNAVAILABLE,
                "scheduled_for": "2026-10-12",
                "recurrence_interval": 1,
                "recurrence_unit": "month",
                "title": "Re-take the screener",
            },
            headers=_auth(token),
        )
    assert created.status_code == 201, created.text
    path = f"/families/{unit}/events/{created.json()['id']}"
    edited = await client.patch(
        path,
        json={"scheduled_for": "2026-11-12", "recurrence_interval": 3, "notes": "Keep paused"},
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["questionnaire_key"] == UNAVAILABLE
    assert edited.json()["scheduled_for"] == "2026-11-12"
    assert edited.json()["recurrence_interval"] == 3
    assert edited.json()["notes"] == "Keep paused"
    deleted = await client.delete(path, headers=_auth(token))
    assert deleted.status_code == 204, deleted.text
    assert (await client.get(f"/families/{unit}/events", headers=_auth(token))).json() == []


@pytest.mark.parametrize(
    "questionnaire_key, surfaces",
    [(UNAVAILABLE, False), ("retired_questionnaire", False), ("h1:unknown", False), (None, True)],
)
async def test_assessment_reminder_surfacing_respects_questionnaire_availability(
    client, monkeypatch, questionnaire_key, surfaces
):
    token, unit, member = await _ctx(client, "assessment-reminder-dormant@example.com")
    now = datetime.datetime(2026, 10, 12, 9, tzinfo=datetime.UTC)
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    monkeypatch.setattr("app.api.schedule._today", lambda: now.date())
    created = await client.post(
        f"/families/{unit}/events",
        json={
            "member_id": member,
            "event_type": "assessment",
            "questionnaire_key": "phq9" if questionnaire_key == UNAVAILABLE else questionnaire_key,
            "scheduled_for": "2026-10-12",
            "title": "Historical re-take reminder",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    event_id = uuid.UUID(created.json()["id"])
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        # Model pre-disable or imported rows, including a notification already queued for later.
        event.questionnaire_key = questionnaire_key
        event.reminder_generated = True
        for due_at in (None, now + datetime.timedelta(hours=1)):
            session.add(
                Notification(
                    family_id=uuid.UUID(unit),
                    event_id=event_id,
                    member_id=uuid.UUID(member),
                    due_on=now.date(),
                    due_at=due_at,
                )
            )
        await session.commit()
    bell = await client.get(f"/families/{unit}/notifications", headers=_auth(token))
    assert bell.status_code == 200, bell.text
    reminders = [n for n in bell.json() if n["kind"] == "reminder"]
    assert [n["event_id"] for n in reminders] == ([str(event_id)] if surfaces else [])
    next_due = await client.get(f"/families/{unit}/notifications/next-due", headers=_auth(token))
    assert next_due.status_code == 200, next_due.text
    if surfaces:
        assert datetime.datetime.fromisoformat(next_due.json()["next_due_at"]) == (
            now + datetime.timedelta(hours=1)
        )
    elif questionnaire_key != "h1:unknown":  # next-due reads no names, so it can't tell
        assert next_due.json()["next_due_at"] is None
    async with db.SessionLocal() as session:
        assert await session.get(CalendarEvent, event_id) is not None
        notifications = (
            (await session.execute(select(Notification).where(Notification.event_id == event_id)))
            .scalars()
            .all()
        )
        assert len(notifications) == 2


async def test_pre_generated_unavailable_reminders_survive_disable_and_resume(client, monkeypatch):
    from app.services.schedule import expire_stale_reminder_notifications
    from app.worker import main as worker

    token, unit, member = await _ctx(client, "unavailable-reminder-resume@example.com")
    now = datetime.datetime(2026, 10, 12, 9, tzinfo=datetime.UTC)
    future_due = now + datetime.timedelta(hours=1)
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    monkeypatch.setattr("app.api.schedule._today", lambda: now.date())
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    monkeypatch.setattr(worker, "_now", lambda: now)
    with monkeypatch.context() as legacy:
        legacy.setitem(
            qcatalog.CATALOG,
            UNAVAILABLE,
            replace(qcatalog.get(UNAVAILABLE), available_for_new=True),
        )
        created = await client.post(
            f"/families/{unit}/events",
            json={
                "member_id": member,
                "event_type": "assessment",
                "questionnaire_key": UNAVAILABLE,
                "scheduled_for": now.date().isoformat(),
                "recurrence_interval": 1,
                "recurrence_unit": "month",
                "reminder_days_before": 0,
                "title": "Historical re-take reminder",
            },
            headers=_auth(token),
        )
        assert created.status_code == 201, created.text
        event_id = uuid.UUID(created.json()["id"])
        assert await worker.tick_reminders({}) == 1
        bell = await client.get(f"/families/{unit}/notifications", headers=_auth(token))
        assert bell.status_code == 200, bell.text
        reminders = [n for n in bell.json() if n["kind"] == "reminder"]
        assert [n["event_id"] for n in reminders] == [str(event_id)]
        assert reminders[0]["questionnaire_key"] == UNAVAILABLE
        generated_id = uuid.UUID(reminders[0]["id"])
        async with db.SessionLocal() as session:
            sealed_key = (await session.get(CalendarEvent, event_id)).questionnaire_key
            # A pre-queued timed row makes next-due's enabled/disabled control non-vacuous.
            queued = Notification(
                family_id=uuid.UUID(unit),
                event_id=event_id,
                member_id=uuid.UUID(member),
                due_on=now.date(),
                due_at=future_due,
            )
            session.add(queued)
            await session.commit()
            original_ids = {generated_id, queued.id}
        next_due = await client.get(
            f"/families/{unit}/notifications/next-due", headers=_auth(token)
        )
        assert next_due.status_code == 200, next_due.text
        assert datetime.datetime.fromisoformat(next_due.json()["next_due_at"]) == future_due

    async def assert_retained():
        async with db.SessionLocal() as session:
            event = await session.get(CalendarEvent, event_id)
            assert event is not None and event.questionnaire_key == sealed_key
            assert event.scheduled_for == now.date()
            assert event.reminder_generated is True
            rows = (
                (
                    await session.execute(
                        select(Notification).where(Notification.event_id == event_id)
                    )
                )
                .scalars()
                .all()
            )
            assert {n.id for n in rows} == original_ids
            assert len(rows) == 2
            assert all(n.due_on == now.date() and n.read_at is None for n in rows)

    assert qcatalog.get(UNAVAILABLE).available_for_new is False
    async with db.SessionLocal() as session:
        assert (
            await expire_stale_reminder_notifications(session, uuid.UUID(unit), now.date(), now=now)
            == 0
        )
        await session.commit()
    await assert_retained()
    assert await worker.tick_reminders({}) == 0
    await assert_retained()
    bell = await client.get(f"/families/{unit}/notifications", headers=_auth(token))
    assert bell.status_code == 200, bell.text
    assert not [n for n in bell.json() if n["kind"] == "reminder"]

    monkeypatch.setitem(
        qcatalog.CATALOG, UNAVAILABLE, replace(qcatalog.get(UNAVAILABLE), available_for_new=True)
    )
    bell = await client.get(f"/families/{unit}/notifications", headers=_auth(token))
    assert bell.status_code == 200, bell.text
    reminders = [n for n in bell.json() if n["kind"] == "reminder"]
    assert [n["id"] for n in reminders] == [str(generated_id)]
    assert reminders[0]["questionnaire_key"] == UNAVAILABLE
    next_due = await client.get(f"/families/{unit}/notifications/next-due", headers=_auth(token))
    assert next_due.status_code == 200, next_due.text
    assert datetime.datetime.fromisoformat(next_due.json()["next_due_at"]) == future_due
    assert await worker.tick_reminders({}) == 0
    await assert_retained()


@pytest.mark.parametrize(
    "questionnaire_key, generated",
    [(UNAVAILABLE, False), ("retired_questionnaire", False), (None, True)],
)
async def test_assessment_reminder_generation_respects_questionnaire_availability(
    client, tick_reminders, monkeypatch, questionnaire_key, generated
):
    token, unit, member = await _ctx(client, "assessment-reminder-generation@example.com")
    now = datetime.datetime(2026, 10, 12, 9, tzinfo=datetime.UTC)
    monkeypatch.setattr("app.api.schedule._now", lambda: now)
    monkeypatch.setattr("app.api.schedule._today", lambda: now.date())
    created = await client.post(
        f"/families/{unit}/events",
        json={
            "member_id": member,
            "event_type": "assessment",
            "questionnaire_key": "phq9" if questionnaire_key == UNAVAILABLE else questionnaire_key,
            "scheduled_for": "2026-10-12",
            "recurrence_interval": 1,
            "recurrence_unit": "month",
            "reminder_days_before": 0,
            "title": "Historical re-take reminder",
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    event_id = uuid.UUID(created.json()["id"])
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        event.questionnaire_key = questionnaire_key
        await session.commit()
    await tick_reminders(now)
    async with db.SessionLocal() as session:
        event = await session.get(CalendarEvent, event_id)
        assert event is not None and event.questionnaire_key == questionnaire_key
        assert event.scheduled_for == now.date()
        assert event.reminder_generated is generated
        notifications = (
            (await session.execute(select(Notification).where(Notification.event_id == event_id)))
            .scalars()
            .all()
        )
        assert [n.event_id for n in notifications] == ([event_id] if generated else [])
    if questionnaire_key == UNAVAILABLE:
        # Re-enabling the definition resumes the retained schedule; it was never consumed.
        monkeypatch.setitem(
            qcatalog.CATALOG,
            UNAVAILABLE,
            replace(qcatalog.get(UNAVAILABLE), available_for_new=True),
        )
        await tick_reminders(now)
        bell = await client.get(f"/families/{unit}/notifications", headers=_auth(token))
        assert bell.status_code == 200, bell.text
        reminders = [n for n in bell.json() if n["kind"] == "reminder"]
        assert [n["event_id"] for n in reminders] == [str(event_id)]
        await tick_reminders(now)
        async with db.SessionLocal() as session:
            assert (await session.get(CalendarEvent, event_id)).reminder_generated is True
            notifications = (
                (
                    await session.execute(
                        select(Notification).where(Notification.event_id == event_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(notifications) == 1


async def test_existing_unavailable_can_be_edited_and_round_trips_archive(client, monkeypatch):
    token, unit, member = await _ctx(client, "unavailable-history@example.com")
    retired = qcatalog.get(UNAVAILABLE)
    # Model a completed result written before new takes were disabled.
    with monkeypatch.context() as legacy:
        legacy.setitem(qcatalog.CATALOG, UNAVAILABLE, replace(retired, available_for_new=True))
        created = await client.post(
            f"/families/{unit}/assessments",
            json={
                "member_id": member,
                "questionnaire_key": UNAVAILABLE,
                "taken_on": "2026-10-01",
                "answers": {q.id: 1 for q in retired.questions},
            },
            headers=_auth(token),
        )
    assert created.status_code == 201, created.text
    edited = await client.patch(
        f"/families/{unit}/assessments/{created.json()['id']}",
        json={"taken_on": "2026-10-02", "notes": "Corrected historical note"},
        headers=_auth(token),
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["questionnaire_key"] == UNAVAILABLE
    assert edited.json()["score"] == len(retired.questions)
    assert edited.json()["notes"] == "Corrected historical note"
    archive = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
    )
    assert archive.status_code == 200, archive.text
    target_token, target_unit, _ = await _ctx(client, "unavailable-archive@example.com")
    imported = await client.post(
        f"/families/{target_unit}/archive/import",
        files={"file": ("archive.zip", archive.content, "application/zip")},
        headers=_auth(target_token),
    )
    assert imported.status_code == 200, imported.text
    history = await client.get(f"/families/{target_unit}/assessments", headers=_auth(target_token))
    assert history.status_code == 200, history.text
    restored = next(row for row in history.json() if row["questionnaire_key"] == UNAVAILABLE)
    assert restored["score"] == len(retired.questions)
    assert restored["notes"] == "Corrected historical note"
    assert restored["taken_on"] == "2026-10-02"


async def test_same_day_takes_keep_their_order_through_an_archive(client):
    token, unit, me = await _ctx(client, "assess-archive@example.com")
    # The newest is saved first, so neither insertion order nor the import's own can pass by luck.
    for value, hour in ((3, 11), (0, 9), (1, 10)):
        r = await client.post(
            f"/families/{unit}/assessments",
            json={
                "member_id": me,
                "questionnaire_key": "phq9",
                "taken_on": "2026-06-01",
                "answers": {q.id: value for q in qcatalog.get("phq9").questions},
                "recorded_at": f"2026-06-01T{hour:02}:00:00Z",
            },
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
    listed = (await client.get(f"/families/{unit}/assessments", headers=_auth(token))).json()
    assert [a["score"] for a in listed] == [27, 9, 0]

    archive = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
    )
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        rows = json.loads(z.read("data/assessments.json"))
        shard = z.read("viewer/data/assessments-000.js").decode()
    assert [(a["score"], a["created_at"]) for a in rows] == [
        (27, "2026-06-01T11:00:00+00:00"),
        (9, "2026-06-01T10:00:00+00:00"),
        (0, "2026-06-01T09:00:00+00:00"),
    ]
    assert all(a["created_at"] in shard for a in rows)

    target_token, target, _ = await _ctx(client, "assess-archive-target@example.com")
    imported = await client.post(
        f"/families/{target}/archive/import",
        files={"file": ("archive.zip", archive.content, "application/zip")},
        headers=_auth(target_token),
    )
    assert imported.status_code == 200, imported.text
    r = await client.get(f"/families/{target}/assessments", headers=_auth(target_token))
    assert [a["score"] for a in r.json()] == [27, 9, 0]

    async def imported_scores(email, edit):
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z, zipfile.ZipFile(out, "w") as copy:
            for name in z.namelist():
                body = z.read(name)
                if name == "data/assessments.json":
                    body = json.dumps(edit(json.loads(body))).encode()
                copy.writestr(name, body)
        other_token, other, _ = await _ctx(client, email)
        r = await client.post(
            f"/families/{other}/archive/import",
            files={"file": ("archive.zip", out.getvalue(), "application/zip")},
            headers=_auth(other_token),
        )
        assert r.status_code == 200, r.text
        r = await client.get(f"/families/{other}/assessments", headers=_auth(other_token))
        assert all(a["created_at"] < "2999" for a in r.json())
        return [a["score"] for a in r.json()]

    # A source clock that runs ahead doesn't turn a day's results round.
    def ahead(rows):
        return [a | {"created_at": a["created_at"].replace("2026", "2999")} for a in rows]

    assert await imported_scores("assess-archive-ahead@example.com", ahead) == [27, 9, 0]

    # An archive from before the time was carried lists them as they were saved.
    def untimed(rows):
        return [{k: v for k, v in a.items() if k != "created_at"} for a in reversed(rows)]

    assert await imported_scores("assess-archive-untimed@example.com", untimed) == [27, 9, 0]


async def test_an_archive_carries_the_warnings_of_a_take(client):
    """The offline viewer has no catalogue to work them out from."""
    token, unit, me = await _ctx(client, "assess-archive-flags@example.com")
    answers = {q.id: 0 for q in qcatalog.get("phq9").questions}
    flag = qcatalog.get("phq9").item_flags[0]
    r = await client.post(
        f"/families/{unit}/assessments",
        json={
            "member_id": me,
            "questionnaire_key": "phq9",
            "taken_on": "2026-06-01",
            "answers": answers | {flag.question_id: 3},
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    archive = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
    )
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        (row,) = json.loads(z.read("data/assessments.json"))
    assert {k: row.get(k) for k in ("severity", "band_severity", "flags")} == {
        k: r.json()[k] for k in ("severity", "band_severity", "flags")
    }

    target_token, target, _ = await _ctx(client, "assess-archive-flags-target@example.com")
    imported = await client.post(
        f"/families/{target}/archive/import",
        files={"file": ("archive.zip", archive.content, "application/zip")},
        headers=_auth(target_token),
    )
    assert imported.status_code == 200, imported.text
    listed = await client.get(f"/families/{target}/assessments", headers=_auth(target_token))
    (copy,) = listed.json()
    assert {k: copy[k] for k in ("severity", "band_severity", "flags")} == {
        k: r.json()[k] for k in ("severity", "band_severity", "flags")
    }


async def test_an_archive_with_an_unreadable_result_is_refused(client):
    """Every later read works from the answers and severities, so it must never be stored."""
    token, unit, me = await _ctx(client, "assess-archive-answers@example.com")
    r = await client.post(
        f"/families/{unit}/assessments",
        json={
            "member_id": me,
            "questionnaire_key": "phq9",
            "taken_on": "2026-06-01",
            "answers": {q.id: 0 for q in qcatalog.get("phq9").questions},
        },
        headers=_auth(token),
    )
    assert r.status_code == 201, r.text
    archive = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
    )
    for bad in (
        {"answers": {"q1": None}},
        {"answers": {"q1": "often"}},
        {"answers": ["q1"]},
        {"band_severity": 3},
        {"severity": "calm"},
    ):
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z, zipfile.ZipFile(out, "w") as copy:
            for name in z.namelist():
                body = z.read(name)
                if name == "data/assessments.json":
                    (row,) = json.loads(body)
                    body = json.dumps([row | bad]).encode()
                copy.writestr(name, body)
        r = await client.post(
            f"/families/{unit}/archive/import",
            files={"file": ("archive.zip", out.getvalue(), "application/zip")},
            headers=_auth(token),
        )
        assert r.status_code == 422, r.text


@pytest.mark.parametrize("value", ["0001-01-01T00:00+14:00", "0001-01-01T00:00+00:00", "yesterday"])
def test_an_archive_with_an_impossible_recorded_time_is_refused(value):
    with pytest.raises(ValueError, match="Invalid recorded time"):
        _archive_recorded_at(value)


def test_harvey_bradshaw_index_scores_like_the_published_index():
    hbi = qcatalog.get("hbi")
    assert hbi is not None and hbi.category == "digestive"
    quiet = {q.id: 0 for q in hbi.questions}
    _, _, band = qcatalog.score_answers(hbi, quiet)
    assert band.label == "Remission" and band.severity == "none"
    # Each liquid stool counts one point and each complication one point.
    score, _, band = qcatalog.score_answers(
        hbi, {**quiet, "wellbeing": 1, "pain": 1, "liquid_stools": 3}
    )
    assert (score, band.label) == (5, "Mild activity")
    score, _, band = qcatalog.score_answers(
        hbi, {**quiet, "wellbeing": 2, "pain": 2, "liquid_stools": 4, "joints": 1}
    )
    assert (score, band.label, band.severity) == (9, "Moderate activity", "moderate")
    assert band.advice
    score, _, band = qcatalog.score_answers(
        hbi, {**quiet, "wellbeing": 4, "pain": 3, "liquid_stools": 10}
    )
    assert (score, band.label, band.severity) == (17, "Severe activity", "high")
    # The abdominal-mass item needs an examination: "not checked" scores as no mass.
    mass = next(q for q in hbi.questions if q.id == "mass")
    assert mass.options[0].label == "No, or not checked" and mass.options[0].value == 0
    # The bands cover every possible score.
    covered = {s for b in hbi.bands for s in range(b.min, b.max + 1)}
    assert covered == set(range(hbi.max_score + 1))
