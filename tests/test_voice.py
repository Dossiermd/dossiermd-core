"""Voice assistant — deterministic grammar parser + parse/apply/transcribe endpoints.

The grammar (`app/services/voice_intent.parse_intent`) is pure, so most coverage is fast
unit tests over utterances. The endpoints are exercised e2e over the in-memory app: parse
proposes, apply writes through the SAME service the UI uses.
"""

from __future__ import annotations

import datetime
import uuid
from zoneinfo import ZoneInfo

import pytest

from app.services.voice_intent import (
    IntakeQuantity,
    SupplementVocab,
    intake_dose_text,
    intake_summary_suffix,
    parse_intent,
    read_intake_quantity,
    tokens_for,
)
from tests.account_acceptance import valid_acceptance
from tests.measurement_helpers import derived_pair
from tests.policy_assertions import row_of
from tests.quota_cases import legacy_create_unit


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str = "alice@example.com") -> dict:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "My Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _vocab(*names: str) -> list[SupplementVocab]:
    return [SupplementVocab(id=uuid.uuid4(), name=n, kind="supplement") for n in names]


# --- pure grammar --------------------------------------------------------------------------


def test_supplement_intake_matches_regimen():
    vocab = _vocab("Vitamin D3 2000 IU", "Magnesium Glycinate")
    r = parse_intent("I took my vitamin D today", supplements=vocab)
    assert r.kind == "supplement"
    assert r.supplement_id == vocab[0].id
    assert r.confidence >= 0.7


def test_supplement_bare_name_no_verb():
    vocab = _vocab("Creatine Monohydrate")
    r = parse_intent("creatine", supplements=vocab)
    assert r.kind == "supplement" and r.supplement_id == vocab[0].id


def test_supplement_ambiguous_returns_candidates():
    vocab = _vocab("Vitamin D3", "Vitamin D2")
    r = parse_intent("took my vitamin d", supplements=vocab)
    assert r.kind == "supplement"
    assert len(r.candidates) == 2


def test_weight_metric_with_unit():
    r = parse_intent("my weight is 82 kilos", supplements=[])
    assert r.kind == "measurement" and r.metric_type == "weight"
    assert r.value == 82 and r.unit == "kg"


def test_weight_imperial_default_unit():
    r = parse_intent("weight 180 pounds", supplements=[], unit_system="imperial")
    assert r.metric_type == "weight" and r.unit == "lb" and r.value == 180


def test_blood_pressure_over():
    r = parse_intent("blood pressure 120 over 80", supplements=[])
    assert r.kind == "measurement" and r.metric_type == "blood_pressure"
    assert r.value == 120 and r.value2 == 80


def test_blood_pressure_slash_no_keyword():
    r = parse_intent("124/78", supplements=[])
    assert r.metric_type == "blood_pressure" and r.value == 124 and r.value2 == 78


def test_glucose_default_unit_by_system():
    metric = parse_intent("glucose 5.6", supplements=[])
    assert metric.metric_type == "blood_glucose" and metric.value == 5.6
    assert metric.unit == "mmol/L"
    imperial = parse_intent("blood sugar 100", supplements=[], unit_system="imperial")
    assert imperial.unit == "mg/dL"


def test_temperature_follows_preference():
    c = parse_intent("temperature 37.5", supplements=[], temperature_unit="C")
    assert c.metric_type == "temperature" and c.unit == "°C"
    f = parse_intent("temp 99.1", supplements=[], temperature_unit="F")
    assert f.unit == "°F"


def test_heart_rate_and_steps():
    hr = parse_intent("my pulse is 72", supplements=[])
    assert hr.metric_type == "heart_rate" and hr.value == 72
    steps = parse_intent("10000 steps today", supplements=[])
    assert steps.metric_type == "steps" and steps.value == 10000


def test_water_millilitres_and_glass():
    ml = parse_intent("drank 500 ml of water", supplements=[])
    assert ml.kind == "water" and ml.value == 500 and ml.unit == "ml"
    glass = parse_intent("had a glass of water", supplements=[])
    assert glass.kind == "water" and glass.value == 250
    litres = parse_intent("drank 2 litres of water", supplements=[])
    assert litres.value == 2000


def test_sleep_hours_and_minutes():
    assert parse_intent("slept 7 hours", supplements=[]).duration_min == 420
    assert parse_intent("7 hours and 30 minutes of sleep", supplements=[]).duration_min == 450
    assert parse_intent("slept seven and a half hours", supplements=[]).duration_min == 450


def test_insulin_dose():
    r = parse_intent("took 10 units of insulin", supplements=[])
    assert r.kind == "dose" and r.dose_kind == "insulin"
    assert r.dose_amount == 10 and r.dose_unit == "units"


def test_generic_dose_not_in_regimen():
    r = parse_intent("took 400 mg of ibuprofen", supplements=[])
    assert r.kind == "dose" and r.dose_amount == 400 and r.dose_unit == "mg"
    assert "ibuprofen" in (r.dose_name or "").lower()


def test_unknown_when_nothing_matches():
    assert parse_intent("what is the weather like", supplements=[]).kind == "unknown"


def test_new_supplement_not_in_regimen():
    # "took my vitamin D" with nothing tracked → propose logging + creating it (no id yet).
    r = parse_intent("I took my vitamin D today", supplements=[])
    assert r.kind == "supplement" and r.supplement_id is None
    assert (r.supplement_name or "").lower() == "vitamin d"


def test_took_a_walk_is_not_a_supplement():
    # The stoplist keeps everyday "took a …" speech from becoming a fake supplement.
    for phrase in ("I took a walk", "took a nap", "took a shower", "took a quick break"):
        assert parse_intent(phrase, supplements=[]).kind == "unknown", phrase


def test_spelled_numbers():
    r = parse_intent("weight eighty two kilos", supplements=[])
    assert r.value == 82


def test_spelled_hundreds_and_thousands():
    assert parse_intent("glucose one hundred", supplements=[], unit_system="imperial").value == 100
    assert (
        parse_intent("blood sugar a hundred", supplements=[], unit_system="imperial").value == 100
    )
    assert parse_intent("10000 steps", supplements=[]).value == 10000
    assert parse_intent("ten thousand steps", supplements=[]).value == 10000


def test_digit_decimal_with_point_word():
    # "glucose 5 point 6" (mixed digit + spoken 'point') joins to 5.6, not 5.
    assert parse_intent("glucose 5 point 6", supplements=[]).value == 5.6


def test_spoken_dose_of_regimen_item_is_supplement_not_dose():
    # A dose phrase whose name is a tracked regimen item logs a proper intake (adherence),
    # not a one-off DoseLog.
    vocab = _vocab("Magnesium Glycinate 400 mg")
    r = parse_intent("took 400 mg of magnesium", supplements=vocab)
    assert r.kind == "supplement" and r.supplement_id == vocab[0].id
    # …but an untracked painkiller stays a dose.
    d = parse_intent("took 400 mg of ibuprofen", supplements=vocab)
    assert d.kind == "dose"


def test_oxygen_sat_no_false_positive_on_common_speech():
    # "sat"/"sats" no longer match ("I sat down for 5 minutes" must not become SpO2 5%).
    assert parse_intent("I sat down for 5 minutes", supplements=[]).kind != "measurement"
    assert parse_intent("oxygen 97", supplements=[]).metric_type == "oxygen_saturation"


def test_blood_pressure_implausible_pair_not_misread():
    # A stray fraction with no BP keyword isn't a reading.
    assert parse_intent("half a cup 1/2", supplements=[]).kind != "measurement"
    # An explicit BP keyword accepts the pair but flags low confidence when implausible.
    weird = parse_intent("blood pressure 12 over 8", supplements=[])
    assert weird.metric_type == "blood_pressure" and weird.confidence <= 0.6


def test_height_feet_and_inches_to_cm():
    r = parse_intent("height 5 foot 10", supplements=[], unit_system="imperial")
    assert r.metric_type == "height" and r.unit == "cm"
    assert 177 <= (r.value or 0) <= 179  # 5'10" ≈ 177.8 cm


def test_intake_dose_text_against_regimen_dose():
    assert intake_dose_text(IntakeQuantity(fraction=0.5), 2000, "IU") == "1000 IU (half dose)"
    assert intake_dose_text(IntakeQuantity(fraction=0.25), 500, "mg") == "125 mg (quarter dose)"
    assert (
        intake_dose_text(IntakeQuantity(fraction=1 / 3), 1000, "IU")
        == "333.33 IU (third of a dose)"
    )
    assert intake_dose_text(IntakeQuantity(fraction=0.5), 1, "capsule") == "0.5 capsule (half dose)"


def test_intake_dose_text_without_regimen_dose():
    assert intake_dose_text(IntakeQuantity(fraction=0.5), None, None) == "half dose"
    assert intake_dose_text(IntakeQuantity(fraction=0.75), None, "mg") == "three-quarter dose"


def test_intake_dose_text_explicit_amount_and_nothing():
    assert intake_dose_text(IntakeQuantity(amount=1000, unit="IU"), 2000, "IU") == "1000 IU"
    assert intake_dose_text(IntakeQuantity(amount=250, unit="mg"), None, None) == "250 mg"
    assert intake_dose_text(IntakeQuantity(), 2000, "IU") is None
    assert intake_dose_text(IntakeQuantity(count=2), 2000, "IU") is None


def test_read_intake_quantity():
    assert read_intake_quantity(tokens_for("took half my vitamin d")).fraction == 0.5
    assert read_intake_quantity(tokens_for("took my vitamin d half an hour ago")).fraction is None
    q = read_intake_quantity(tokens_for("took 1000 iu of my vitamin d"))
    assert (q.amount, q.unit, q.fraction) == (1000, "IU", None)
    assert read_intake_quantity(tokens_for("took two vitamin d")).count == 2


# --- endpoints -----------------------------------------------------------------------------


async def _self_member_id(client, token: str, fid: str) -> str:
    members = (await client.get(f"/families/{fid}/members", headers=_auth(token))).json()
    return next(m["id"] for m in members if m["is_self"])


async def _add_supplement(
    client, token, fid, member_id, name, dose: float | None = None, dose_unit: str | None = None
) -> str:
    body = {"member_id": member_id, "name": name, "frequency": "daily"}
    if dose is not None:
        body["dose"] = dose
    if dose_unit is not None:
        body["dose_unit"] = dose_unit
    resp = await client.post(
        f"/families/{fid}/supplements",
        json=body,
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


@pytest.mark.asyncio
async def test_voice_supplement_parse_and_apply(client):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (
        reg["units"][0]["id"]
        if "units" in reg
        else (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    )
    member_id = await _self_member_id(client, token, fid)
    supp_id = await _add_supplement(client, token, fid, member_id, "Vitamin D3")

    parsed = await client.post(
        f"/families/{fid}/voice-intent",
        json={"text": "I took my vitamin D today"},
        headers=_auth(token),
    )
    assert parsed.status_code == 200, parsed.text
    body = parsed.json()
    assert body["kind"] == "supplement"
    assert body["supplement_id"] == supp_id
    assert body["member_id"] == member_id

    applied = await client.post(
        f"/families/{fid}/voice-intent/apply",
        json={"kind": "supplement", "member_id": member_id, "supplement_id": supp_id},
        headers=_auth(token),
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["resource"] == "supplements"

    intakes = (await client.get(f"/families/{fid}/supplement-intakes", headers=_auth(token))).json()
    assert len(intakes) == 1
    assert intakes[0]["source"] == "voice"


@pytest.mark.asyncio
async def test_voice_logs_new_supplement_by_name(client):
    # The key fix: log "vitamin D" even though it was never added to the regimen.
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)

    parsed = (
        await client.post(
            f"/families/{fid}/voice-intent",
            json={"text": "I took my vitamin D today"},
            headers=_auth(token),
        )
    ).json()
    assert parsed["kind"] == "supplement"
    assert parsed["supplement_id"] is None
    assert parsed["supplement_name"].lower() == "vitamin d"

    applied = await client.post(
        f"/families/{fid}/voice-intent/apply",
        json={
            "kind": "supplement",
            "member_id": member_id,
            "supplement_name": parsed["supplement_name"],
        },
        headers=_auth(token),
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["summary"] == "Added and logged"

    # It now exists in the regimen…
    supps = (await client.get(f"/families/{fid}/supplements", headers=_auth(token))).json()
    created = next(s for s in supps if s["name"].lower() == "vitamin d")
    assert created["kind"] == "supplement"
    assert created["supplement_class"] == "vitamin"
    # …with exactly one intake, and a repeat voice-log REUSES it (no duplicate item).
    intakes = (await client.get(f"/families/{fid}/supplement-intakes", headers=_auth(token))).json()
    assert len(intakes) == 1
    await client.post(
        f"/families/{fid}/voice-intent/apply",
        json={"kind": "supplement", "member_id": member_id, "supplement_name": "Vitamin D"},
        headers=_auth(token),
    )
    supps = (await client.get(f"/families/{fid}/supplements", headers=_auth(token))).json()
    assert sum(1 for s in supps if s["name"].lower() == "vitamin d") == 1


@pytest.mark.asyncio
async def test_voice_dose_is_dated_by_the_schedules_day(client, monkeypatch):
    """A voice-logged dose is a "log now" like the stack's Log dose: with no ``taken_on`` it
    belongs to the schedule's own day — the day its 21:00 reminder is keyed on. At
    21:05 in Los Angeles the server's UTC date has already turned; dating the dose by it left that
    evening's reminder up and satisfied the next evening's in advance."""
    reg = await _register(client, "voice-dayof@example.com")
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    created = await client.post(
        f"/families/{fid}/supplements",
        json={
            "member_id": member_id,
            "name": "Vitamin D3",
            "schedule": {
                "pattern": "daily",
                "slots": [{"time": "21:00"}],
                "remind": True,
                "tz": "America/Los_Angeles",
            },
        },
        headers=_auth(token),
    )
    assert created.status_code == 201, created.text
    supp_id = created.json()["id"]

    d = datetime.date.today()
    local = datetime.datetime.combine(
        d, datetime.time(21, 5), tzinfo=ZoneInfo("America/Los_Angeles")
    )
    now = local.astimezone(datetime.UTC)
    assert now.date() == d + datetime.timedelta(days=1)  # the server's date is already D+1
    monkeypatch.setattr("app.api.voice._now", lambda: now)
    applied = await client.post(
        f"/families/{fid}/voice-intent/apply",
        json={"kind": "supplement", "member_id": member_id, "supplement_id": supp_id},
        headers=_auth(token),
    )
    assert applied.status_code == 200, applied.text

    intakes = (
        await client.get(
            f"/families/{fid}/supplement-intakes?supplement_id={supp_id}", headers=_auth(token)
        )
    ).json()
    assert [i["taken_on"] for i in intakes] == [d.isoformat()]


@pytest.mark.asyncio
async def test_voice_measurement_parse_and_apply(client):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)

    parsed = (
        await client.post(
            f"/families/{fid}/voice-intent",
            json={"text": "my weight is 82 kilos"},
            headers=_auth(token),
        )
    ).json()
    assert parsed["kind"] == "measurement" and parsed["metric_type"] == "weight"

    applied = await client.post(
        f"/families/{fid}/voice-intent/apply",
        json={
            "kind": "measurement",
            "member_id": member_id,
            "metric_type": "weight",
            "value": 82,
            "unit": "kg",
        },
        headers=_auth(token),
    )
    assert applied.status_code == 200, applied.text

    readings = (
        await client.get(
            f"/families/{fid}/measurements?member_id={member_id}&metric_type=weight",
            headers=_auth(token),
        )
    ).json()
    assert len(readings) == 1 and readings[0]["value"] == 82
    # Provenance: a reading logged by voice is stamped source="voice", not the manual default.
    assert readings[0]["source"] == "voice"


@pytest.mark.asyncio
async def test_negated_intake_never_reaches_the_llm_tier(client, monkeypatch):
    """ "I didn't take my metformin" is a deliberate refusal, not a failed parse. Handing it to
    the LLM tier could turn it back into a dose, so the endpoint must stop at the grammar and
    say why nothing was proposed."""
    reg = await _register(client, "voice-negated@example.com")
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    await _add_supplement(client, token, fid, member_id, "Metformin")

    llm_calls: list[str] = []

    async def fake_llm(text, vocab, **kwargs):
        llm_calls.append(text)
        return None

    monkeypatch.setattr("app.api.voice._llm_egress_ok", lambda: True)
    monkeypatch.setattr("app.api.voice._llm_parse", fake_llm)
    for text in (
        "I didn't take my metformin",
        "did I take my metformin",
        "took my meds",
        "took my metformin or my ibuprofen",
    ):
        body = (
            await client.post(
                f"/families/{fid}/voice-intent", json={"text": text}, headers=_auth(token)
            )
        ).json()
        assert body["kind"] == "unknown", (text, body)
        assert body["summary"], text  # the card has something to say
    assert llm_calls == []

    # A genuinely unrecognised utterance still gets the LLM's chance.
    await client.post(
        f"/families/{fid}/voice-intent", json={"text": "blorp flibbet"}, headers=_auth(token)
    )
    assert llm_calls == ["blorp flibbet"]


@pytest.mark.asyncio
async def test_apply_rejects_foreign_supplement(client):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    resp = await client.post(
        f"/families/{fid}/voice-intent/apply",
        json={"kind": "supplement", "member_id": member_id, "supplement_id": str(uuid.uuid4())},
        headers=_auth(token),
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_voice_flag_off_404(client):
    import app.db as _appdb
    from app.models.feature_flag import FeatureFlag

    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    async with _appdb.SessionLocal() as session:
        session.add(FeatureFlag(key="voice", description="off", default_enabled=False, rules={}))
        await session.commit()
    resp = await client.post(
        f"/families/{fid}/voice-intent",
        json={"text": "took my vitamin d"},
        headers=_auth(token),
    )
    assert resp.status_code == 404
    assert (await client.get("/voice/status", headers=_auth(token))).status_code == 404


@pytest.mark.asyncio
async def test_transcribe_503_without_ai_service(client):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    assert (await client.get("/voice/status", headers=_auth(token))).json() is False
    resp = await client.post(
        f"/voice/transcribe?family_id={fid}",
        files={"file": ("clip.webm", b"not-real-audio", "audio/webm")},
        headers=_auth(token),
    )
    assert resp.status_code == 503


async def test_voice_status_requires_sign_in(client):
    assert (await client.get("/voice/status")).status_code == 401


@pytest.mark.parametrize("service_url", ["http://127.0.0.1:8001", "https://8.8.8.8"])
async def test_transcribe_rebuilds_safe_hints_and_omits_external_prompt(
    client, monkeypatch, service_url
):
    import httpx

    from app.api import voice
    from app.config import get_settings

    token, fid, mid = await _unit(client, "voice-private-hints@example.com")
    for name, private in (("SECRET-HRT", True), ("Vitamin D3", False)):
        r = await client.post(
            f"/families/{fid}/supplements",
            json={"member_id": mid, "name": name, "exclude_from_processing": private},
            headers=_auth(token),
        )
        assert r.status_code == 201, r.text
    s = get_settings()
    monkeypatch.setattr(s, "ai_service_url", service_url)
    monkeypatch.setattr(s, "ai_external_enabled", True)
    forwarded = {}

    class Transcriber:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def post(self, url, **kwargs):
            forwarded.update(kwargs)
            return httpx.Response(
                200, json={"text": "took vitamin D"}, request=httpx.Request("POST", url)
            )

    async def _transcriber(_timeout):
        return Transcriber()

    monkeypatch.setattr(voice, "ai_service_client", _transcriber)
    r = await client.post(
        f"/voice/transcribe?family_id={fid}",
        files={"file": ("clip.webm", b"audio", "audio/webm")},
        data={"hints": "SECRET-HRT, Vitamin D3, UNTRUSTED-TEXT"},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["text"] == "took vitamin D"
    if service_url == "http://127.0.0.1:8001":
        assert forwarded["data"] == {"prompt": "Vitamin D3"}
    else:
        assert not forwarded.get("data")


@pytest.mark.security_foundation
@pytest.mark.parametrize("disabled_feature", [None, "medications", "supplements", "voice"])
async def test_transcribe_rechecks_hint_policy_after_vocabulary_commit(
    client, monkeypatch, disabled_feature
):
    import httpx
    from sqlalchemy.ext.asyncio import AsyncSession

    from app import db
    from app.api import voice
    from app.config import get_settings
    from app.models.feature_flag import FeatureFlag

    token, fid, mid = await _unit(client, "voice-post-commit@example.com")
    await _add_supplement(client, token, fid, mid, "Vitamin D3")
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    original_read = voice.list_supplements
    original_commit = AsyncSession.commit
    request_session = None
    vocabulary_committed = False
    forwarded = []

    async def observed_read(session, *args, **kwargs):
        nonlocal request_session
        request_session = session
        return await original_read(session, *args, **kwargs)

    async def flip_after_commit(session):
        nonlocal vocabulary_committed
        await original_commit(session)
        if session is request_session and not vocabulary_committed:
            vocabulary_committed = True
            if disabled_feature is not None:
                async with db.SessionLocal() as other:
                    other.add(FeatureFlag(key=disabled_feature, default_enabled=False))
                    await original_commit(other)

    async def transport(self, request):
        assert vocabulary_committed
        assert not request_session.in_transaction()
        forwarded.append(await request.aread())
        return httpx.Response(200, json={"text": "took vitamin D"}, request=request)

    monkeypatch.setattr(voice, "list_supplements", observed_read)
    monkeypatch.setattr(AsyncSession, "commit", flip_after_commit)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    response = await client.post(
        f"/voice/transcribe?family_id={fid}",
        files={"file": ("clip.webm", b"audio", "audio/webm")},
        data={"hints": "Vitamin D3"},
        headers=_auth(token),
    )
    assert vocabulary_committed
    if disabled_feature == "voice":
        assert response.status_code == 404, response.text
        assert forwarded == []
    else:
        assert response.status_code == 200, response.text
        assert len(forwarded) == 1
        assert (b"Vitamin D3" in forwarded[0]) is (disabled_feature is None)


async def test_transcribe_unresolved_ai_host_sends_nothing(client, monkeypatch):
    """An AI host the egress check cannot resolve gets neither the audio nor the hints: only
    the address the check resolved may be reached, and here there is none."""
    import socket

    import httpx

    from app.api import voice
    from app.config import get_settings

    reg = await _register(client, "voice-unresolved@example.com")
    fid = (await client.get("/me", headers=_auth(reg["access_token"]))).json()["units"][0]["id"]
    s = get_settings()
    monkeypatch.setattr(s, "ai_service_url", "https://unknown.invalid")
    monkeypatch.setattr(s, "ai_external_enabled", True)

    def unresolved(*_, **__):
        raise socket.gaierror("unresolved")

    monkeypatch.setattr(socket, "getaddrinfo", unresolved)
    forwarded = {}

    class Transcriber:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def post(self, url, **kwargs):
            forwarded.update(kwargs)
            return httpx.Response(200, json={"text": "hello"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(voice.httpx, "AsyncClient", lambda **_: Transcriber())
    r = await client.post(
        f"/voice/transcribe?family_id={fid}",
        files={"file": ("clip.webm", b"audio", "audio/webm")},
        data={"hints": "SECRET-HRT"},
        headers=_auth(reg["access_token"]),
    )
    assert r.status_code == 503, r.text
    assert forwarded == {}


# --- the multi-action contract (spec Phases 2, 3, 5, 8) --------------------------------------


async def _unit(client, email: str) -> tuple[str, str, str]:
    reg = await _register(client, email)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    return token, fid, await _self_member_id(client, token, fid)


async def _parse(client, token, fid, text: str, **extra) -> dict:
    resp = await client.post(
        f"/families/{fid}/voice-intent", json={"text": text, **extra}, headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_parse_returns_every_action_and_mirrors_the_first(client):
    token, fid, _me = await _unit(client, "voice-multi@example.com")
    body = await _parse(client, token, fid, "my weight is 82 kilos and blood pressure 120 over 80")
    assert [a["kind"] for a in body["actions"]] == ["measurement", "measurement"]
    assert [a["metric_type"] for a in body["actions"]] == ["weight", "blood_pressure"]
    # The top level is actions[0], so a client that predates multi-action still works.
    assert body["metric_type"] == "weight" and body["value"] == 82


@pytest.mark.asyncio
async def test_a_named_person_is_resolved_with_their_own_regimen(client):
    token, fid, me = await _unit(client, "voice-person@example.com")
    emma = await client.post(
        f"/families/{fid}/members",
        json={"display_name": "Emma", "relationship_label": "Daughter"},
        headers=_auth(token),
    )
    assert emma.status_code in (200, 201), emma.text
    emma_id = emma.json()["id"]
    supp_id = await _add_supplement(client, token, fid, emma_id, "Iron Drops")

    body = await _parse(client, token, fid, "Emma took her iron drops", member_id=me)
    assert body["member_id"] == emma_id and body["member_name"] == "Emma"
    assert body["supplement_id"] == supp_id  # matched against EMMA's regimen, not the caller's
    body = await _parse(client, token, fid, "my daughter's temperature is 38.4", member_id=me)
    assert body["member_id"] == emma_id and body["metric_type"] == "temperature"


@pytest.mark.asyncio
async def test_alternatives_rescue_a_mishearing_but_never_drop_a_negation(client):
    token, fid, me = await _unit(client, "voice-nbest@example.com")
    supp_id = await _add_supplement(client, token, fid, me, "Levothyroxine")
    # The first guess is garbage; the recogniser's second guess names the regimen item.
    body = await _parse(
        client, token, fid, "took my leave a thigh rocks in", alternatives=["took my levothyroxine"]
    )
    assert body["supplement_id"] == supp_id
    assert body["transcript"] == "took my levothyroxine"
    # The first guess heard a negation — an alternative without it must not win.
    body = await _parse(
        client,
        token,
        fid,
        "I didn't take my levothyroxine",
        alternatives=["I did take my levothyroxine"],
    )
    assert body["kind"] == "unknown" and body["reason"] == "negated"


@pytest.mark.asyncio
async def test_spoken_times_resolve_in_the_callers_zone(client):
    token, fid, _me = await _unit(client, "voice-tz@example.com")
    body = await _parse(client, token, fid, "weight 80 kg yesterday", tz="Pacific/Auckland")
    at = datetime.datetime.fromisoformat(body["occurred_at"])
    now_nz = datetime.datetime.now(ZoneInfo("Pacific/Auckland"))
    assert at.astimezone(ZoneInfo("Pacific/Auckland")).date() == now_nz.date() - datetime.timedelta(
        days=1
    )
    # An unknown zone is ignored, never a 500.
    await _parse(client, token, fid, "weight 80 kg", tz="Not/AZone")


@pytest.mark.asyncio
async def test_apply_batch_is_atomic_and_idempotent(client):
    token, fid, me = await _unit(client, "voice-batch@example.com")
    good = {
        "kind": "measurement",
        "member_id": me,
        "metric_type": "weight",
        "value": 81,
        "unit": "kg",
    }
    bad = {"kind": "supplement", "member_id": me, "supplement_id": str(uuid.uuid4())}
    resp = await client.post(
        f"/families/{fid}/voice-intent/apply-batch",
        json={"actions": [good, bad]},
        headers=_auth(token),
    )
    assert resp.status_code == 404
    readings = (
        await client.get(f"/families/{fid}/measurements?member_id={me}", headers=_auth(token))
    ).json()
    assert readings == []  # the good action rolled back with the bad one

    headers = {**_auth(token), "Idempotency-Key": "voice-batch-key-0001"}
    first = await client.post(
        f"/families/{fid}/voice-intent/apply-batch", json={"actions": [good]}, headers=headers
    )
    assert first.status_code == 200, first.text
    assert first.json()["results"][0]["created_ids"]
    again = await client.post(
        f"/families/{fid}/voice-intent/apply-batch", json={"actions": [good]}, headers=headers
    )
    assert again.status_code == 200 and again.json()["idempotent_replay"] is True
    readings = (
        await client.get(f"/families/{fid}/measurements?member_id={me}", headers=_auth(token))
    ).json()
    assert len(readings) == 1  # the retried tap wrote nothing


@pytest.mark.asyncio
async def test_apply_refuses_a_future_or_ancient_time(client):
    token, fid, me = await _unit(client, "voice-bounds@example.com")
    base = {"kind": "measurement", "member_id": me, "metric_type": "weight", "value": 81}
    for delta in (datetime.timedelta(hours=2), -datetime.timedelta(days=60)):
        at = (datetime.datetime.now(datetime.UTC) + delta).isoformat()
        resp = await client.post(
            f"/families/{fid}/voice-intent/apply",
            json=base | {"occurred_at": at},
            headers=_auth(token),
        )
        assert resp.status_code == 422, (delta, resp.text)
    at = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=3)).isoformat()
    resp = await client.post(
        f"/families/{fid}/voice-intent/apply", json=base | {"occurred_at": at}, headers=_auth(token)
    )
    assert resp.status_code == 200, resp.text
    reading = (
        await client.get(f"/families/{fid}/measurements?member_id={me}", headers=_auth(token))
    ).json()[0]
    measured = datetime.datetime.fromisoformat(reading["measured_at"].replace("Z", "+00:00"))
    if measured.tzinfo is None:  # the SQLite lane hands back naive UTC
        measured = measured.replace(tzinfo=datetime.UTC)
    assert abs((measured - datetime.datetime.fromisoformat(at)).total_seconds()) < 2


@pytest.mark.asyncio
async def test_journal_mood_merges_into_the_days_entry(client):
    token, fid, _me = await _unit(client, "voice-journal@example.com")
    # The server can add spoken words only to the diary of someone with no login of their own:
    # everyone else's words are sealed on their device (tests/test_tno_voice_journal_sealed_prose.py).
    child = await client.post(
        f"/families/{fid}/members", json={"display_name": "Mia"}, headers=_auth(token)
    )
    assert child.status_code == 201, child.text
    mia = child.json()["id"]
    day = datetime.date.today().isoformat()
    written = await client.put(
        f"/families/{fid}/journal-entries",
        json={"member_id": mia, "entry_date": day, "text": "Morning walk.", "tags": ["walk"]},
        headers=_auth(token),
    )
    assert written.status_code == 200, written.text
    body = await _parse(client, token, fid, "feeling anxious", tz="UTC")
    assert body["kind"] == "journal" and body["mood"] == 2 and body["journal_tags"] == ["anxious"]
    resp = await client.post(
        f"/families/{fid}/voice-intent/apply-batch",
        json={
            "actions": [
                {"kind": "journal", "member_id": mia, "mood": 2, "journal_tags": ["anxious"],
                 "journal_text": "Busy afternoon.", "tz": "UTC"}
            ]
        },
        headers=_auth(token),
    )  # fmt: skip
    assert resp.status_code == 200, resp.text
    assert resp.json()["results"][0]["created_ids"] == []  # a merge isn't undoable
    entry = (
        await client.get(f"/families/{fid}/journal-entries?member_id={mia}", headers=_auth(token))
    ).json()[0]
    assert entry["mood"] == 2
    assert entry["text"] == "Morning walk.\n\nBusy afternoon."  # merged, not replaced
    assert entry["tags"] == ["walk", "anxious"]


@pytest.mark.asyncio
async def test_symptom_exercise_and_custom_series_apply(client):
    token, fid, me = await _unit(client, "voice-domains@example.com")
    body = await _parse(client, token, fid, "migraine 7 out of 10")
    assert (
        body["kind"] == "symptom" and body["symptom_kind"] == "migraine" and body["severity"] == 7
    )
    body = await _parse(client, token, fid, "ran 5 km in 28 minutes")
    assert body["kind"] == "exercise" and body["distance_m"] == 5000 and body["duration_min"] == 28

    await client.post(
        f"/families/{fid}/measurements",
        json={"member_id": me, "metric_type": "other", "custom_metric": "Energy", "value": 5},
        headers=_auth(token),
    )
    body = await _parse(client, token, fid, "energy 7")
    assert body["custom_metric"] == "Energy" and body["value"] == 7

    resp = await client.post(
        f"/families/{fid}/voice-intent/apply-batch",
        json={
            "actions": [
                {"kind": "symptom", "member_id": me, "symptom_kind": "migraine", "severity": 7},
                {"kind": "exercise", "member_id": me, "activity_type": "running",
                 "distance_m": 5000, "duration_min": 28},
            ]
        },
        headers=_auth(token),
    )  # fmt: skip
    assert resp.status_code == 200, resp.text
    assert [r["resource"] for r in resp.json()["results"]] == ["episodes", "workouts"]
    episodes = (await client.get(f"/families/{fid}/episodes", headers=_auth(token))).json()
    assert episodes[0]["kind"] == "migraine" and episodes[0]["severity"] == 7
    workouts = (
        await client.get(f"/families/{fid}/workout-sessions?member_id={me}", headers=_auth(token))
    ).json()
    assert workouts[0]["activity_type"] == "running" and workouts[0]["duration_min"] == 28
    sets = workouts[0]["exercises"][0]["sets"]
    assert sets[0]["distance_m"] == 5000


@pytest.mark.asyncio
async def test_food_apply_writes_estimated_rows(client):
    token, fid, me = await _unit(client, "voice-food@example.com")
    body = await _parse(client, token, fid, "ate two eggs for breakfast")
    assert body["kind"] == "food" and body["meal"] == "breakfast"
    assert body["food_items"]  # split into items (matched or flagged unmatched)
    resp = await client.post(
        f"/families/{fid}/voice-intent/apply-batch",
        json={
            "actions": [
                {"kind": "food", "member_id": me, "meal": "breakfast",
                 "food_items": [{"name": "Egg", "quantity": 2, "serving_unit": "egg",
                                 "nutrients": {"calories": 78}, "confidence": 0.6}]}
            ]
        },
        headers=_auth(token),
    )  # fmt: skip
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["results"][0]["created_ids"]) == 1
    # A weak "had X" nobody's catalogue knows is not proposed as a meal.
    body = await _parse(client, token, fid, "had a bad day")
    assert body["kind"] != "food"


@pytest.mark.asyncio
async def test_a_switched_off_domain_is_unavailable_by_voice(client):
    import app.db as _appdb
    from app.models.feature_flag import FeatureFlag

    token, fid, _me = await _unit(client, "voice-flagoff@example.com")
    async with _appdb.SessionLocal() as session:
        session.add(FeatureFlag(key="episodes", description="off", default_enabled=False, rules={}))
        await session.commit()
    body = await _parse(client, token, fid, "I have a migraine")
    assert body["kind"] == "unknown" and body["reason"] == "unavailable"
    assert "turned off" in body["summary"]


@pytest.mark.asyncio
async def test_voice_keys_are_scoped_to_family_and_single_or_batch(client):
    token, fid, me = await _unit(client, "voice-key-scope@example.com")
    action = {
        "kind": "measurement",
        "member_id": me,
        "metric_type": "weight",
        "value": 81,
        "unit": "kg",
    }
    headers = {**_auth(token), "Idempotency-Key": "voice-scoped-key-0001"}
    first = await client.post(
        f"/families/{fid}/voice-intent/apply-batch", json={"actions": [action]}, headers=headers
    )
    assert first.status_code == 200, first.text
    single = await client.post(f"/families/{fid}/voice-intent/apply", json=action, headers=headers)
    assert single.status_code == 409, single.text
    family = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second Unit", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert family.status_code == 201, family.text
    other_fid = family.json()["id"]
    members = await client.get(f"/families/{other_fid}/members", headers=_auth(token))
    other_me = next(member["id"] for member in members.json() if member["is_self"])
    other = await client.post(
        f"/families/{other_fid}/voice-intent/apply-batch",
        json={"actions": [{**action, "member_id": other_me}]},
        headers=headers,
    )
    assert other.status_code == 409, other.text


@pytest.mark.asyncio
async def test_voice_reserves_the_batch_key_before_creating_any_action(client, monkeypatch):
    from sqlalchemy import select

    from app.api import voice
    from app.models.idempotency import IdempotencyKey
    from app.services.idempotency import form_endpoint

    token, fid, me = await _unit(client, "voice-reservation@example.com")
    original = voice._apply_one
    fixed = voice._now()
    captures, applied_at = [], []

    def capture():
        captures.append(fixed)
        return fixed

    monkeypatch.setattr(voice, "_now", capture)

    async def apply_with_reservation(session, family_id, req, current, now, journal_days):
        applied_at.append(now)
        receipt = (
            await session.execute(
                select(IdempotencyKey).where(IdempotencyKey.key == "voice-reservation-0001")
            )
        ).scalar_one()
        assert receipt.endpoint == form_endpoint("voice_apply_batch", family_id)
        return await original(session, family_id, req, current, now, journal_days)

    monkeypatch.setattr(voice, "_apply_one", apply_with_reservation)
    response = await client.post(
        f"/families/{fid}/voice-intent/apply-batch",
        json={
            "actions": [
                {
                    "kind": "measurement",
                    "member_id": me,
                    "metric_type": "weight",
                    "value": 81,
                    "unit": "kg",
                },
                {
                    "kind": "measurement",
                    "member_id": me,
                    "metric_type": "weight",
                    "value": 82,
                    "unit": "kg",
                },
            ]
        },
        headers={**_auth(token), "Idempotency-Key": "voice-reservation-0001"},
    )
    assert response.status_code == 200, response.text

    assert captures == [fixed]
    assert applied_at == [fixed, fixed]


@pytest.mark.asyncio
async def test_voice_does_not_resolve_a_person_pending_erasure(client):
    from app.db import SessionLocal
    from app.models.family import FamilyMember

    token, fid, me = await _unit(client, "voice-pending-erasure@example.com")
    async with SessionLocal() as session:
        member = await session.get(FamilyMember, uuid.UUID(me))
        member.erasure_requested_at = datetime.datetime.now(datetime.UTC)
        await session.commit()
    action = {"kind": "measurement", "member_id": me, "metric_type": "weight", "value": 81}
    for endpoint, body in [
        ("voice-intent", {"text": "weight 81 kg", "member_id": me}),
        ("voice-intent/apply", action),
        ("voice-intent/apply-batch", {"actions": [action]}),
    ]:
        response = await client.post(f"/families/{fid}/{endpoint}", json=body, headers=_auth(token))
        assert response.status_code == 404, (endpoint, response.text)


@pytest.mark.parametrize(
    ("text", "fraction", "amount", "unit", "count"),
    [
        ("took 1/4 my vitamin d", 0.25, None, None, None),
        ("took 3/4 my vitamin d", 0.75, None, None, None),
        ("took 0.5 of my vitamin d", None, None, None, None),
        ("took half a pill of metformin", 0.5, None, None, None),
        ("took half a capsule of fish oil", 0.5, None, None, None),
        ("took both vitamin d", None, None, None, 2),
        ("took 3 capsules of fish oil", None, None, None, 3),
        ("took half my vitamin d 1000 iu", 0.5, None, None, None),
        ("took my vitamin d half an hour ago", None, None, None, None),
        ("took my vitamin d an hour and a half ago", None, None, None, None),
        ("took my vitamin d at half past seven", None, None, None, None),
        ("took my vitamin d at half seven", None, None, None, None),
        ("took one and a half vitamin d", None, None, None, None),
    ],
)
def test_read_intake_quantity_boundaries(text, fraction, amount, unit, count):
    q = read_intake_quantity(tokens_for(text))
    assert (q.fraction, q.amount, q.unit, q.count) == (fraction, amount, unit, count)


@pytest.mark.parametrize(
    "text", ["I didn't take half my vitamin D", "did I take half my vitamin D", "took half my meds"]
)
def test_refusals_never_carry_intake_quantity(text):
    r = parse_intent(text, supplements=_vocab("Vitamin D3"))
    assert r.kind == "unknown" and r.reason in {"negated", "question", "generic"}
    assert (r.intake_fraction, r.intake_amount, r.intake_unit, r.spoken_count) == (
        None,
        None,
        None,
        None,
    )


def test_partial_new_item_and_class_match():
    new = parse_intent("took half my zinc", supplements=[])
    assert new.kind == "supplement" and new.supplement_name == "Zinc"
    assert new.intake_fraction == 0.5
    assert new.summary == "Log Zinc · half dose"
    tracked = parse_intent("took half my thyroid pill", supplements=_vocab("Levothyroxine"))
    assert tracked.kind == "supplement" and tracked.intake_fraction == 0.5
    assert tracked.summary == "Log Levothyroxine · half dose"


@pytest.mark.asyncio
async def test_voice_half_dose_parse_apply_and_read_back(client):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    supp_id = await _add_supplement(
        client, token, fid, member_id, "Vitamin D3", dose=2000, dose_unit="IU"
    )

    parsed = await client.post(
        f"/families/{fid}/voice-intent",
        json={"text": "I took half my vitamin D dose today"},
        headers=_auth(token),
    )
    assert parsed.status_code == 200, parsed.text
    body = parsed.json()
    assert body["supplement_id"] == supp_id
    assert body["intake_dose"] == "1000 IU (half dose)"
    assert body["candidates"] == []
    assert body["actions"][0]["intake_dose"] == body["intake_dose"]
    # Parsing must not save an intake before confirmation.
    before = await client.get(f"/families/{fid}/supplement-intakes", headers=_auth(token))
    assert before.json() == []

    applied = await client.post(
        f"/families/{fid}/voice-intent/apply",
        json={
            "kind": "supplement",
            "member_id": member_id,
            "supplement_id": supp_id,
            "intake_dose": body["intake_dose"],
        },
        headers=_auth(token),
    )
    assert applied.status_code == 200, applied.text
    intakes = (await client.get(f"/families/{fid}/supplement-intakes", headers=_auth(token))).json()
    assert [i["dose"] for i in intakes] == ["1000 IU (half dose)"]
    supplements = (
        await client.get(f"/families/{fid}/supplements?member_id={member_id}", headers=_auth(token))
    ).json()
    item = next(s for s in supplements if s["id"] == supp_id)
    assert item["doses_today"] == 1


@pytest.mark.asyncio
async def test_voice_tie_candidates_carry_their_own_dose(client):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    a = await _add_supplement(
        client, token, fid, member_id, "Vitamin D3", dose=2000, dose_unit="IU"
    )
    b = await _add_supplement(
        client, token, fid, member_id, "Vitamin D2", dose=1000, dose_unit="IU"
    )
    body = (
        await client.post(
            f"/families/{fid}/voice-intent",
            json={"text": "took half my vitamin D"},
            headers=_auth(token),
        )
    ).json()
    by_id = {c["supplement_id"]: c["intake_dose"] for c in body["candidates"]}
    assert by_id == {a: "1000 IU (half dose)", b: "500 IU (half dose)"}
    assert body["intake_dose"] == body["candidates"][0]["intake_dose"]


@pytest.mark.asyncio
async def test_voice_intake_dose_ignored_off_supplement_and_bounded(client):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    ok = await client.post(
        f"/families/{fid}/voice-intent/apply",
        json={
            "kind": "water",
            "member_id": member_id,
            "metric_type": "other",
            "custom_metric": "hydration",
            "value": 250,
            "unit": "ml",
            "intake_dose": "half dose",
        },
        headers=_auth(token),
    )
    assert ok.status_code == 200, ok.text
    readings = (
        await client.get(
            f"/families/{fid}/measurements?member_id={member_id}", headers=_auth(token)
        )
    ).json()
    assert len(readings) == 1 and readings[0]["value"] == 250
    assert readings[0]["unit"] == "ml"
    intakes = await client.get(f"/families/{fid}/supplement-intakes", headers=_auth(token))
    assert intakes.json() == []
    supp_id = await _add_supplement(client, token, fid, member_id, "Fish Oil")
    too_long = await client.post(
        f"/families/{fid}/voice-intent/apply",
        json={
            "kind": "supplement",
            "member_id": member_id,
            "supplement_id": supp_id,
            "intake_dose": "x" * 121,
        },
        headers=_auth(token),
    )
    assert too_long.status_code == 422


@pytest.mark.asyncio
async def test_voice_spoken_count_returned_and_dose_untouched(client):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    await _add_supplement(client, token, fid, member_id, "Vitamin D3", dose=2000, dose_unit="IU")
    body = (
        await client.post(
            f"/families/{fid}/voice-intent",
            json={"text": "took two vitamin D"},
            headers=_auth(token),
        )
    ).json()
    assert body["spoken_count"] == 2
    assert body["intake_dose"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "dose", "count"),
    [
        ("erm so like half of that vitamin dee thing", "1000 IU (half dose)", None),
        ("erm 250 iu of that vitamin dee thing", "250 IU", None),
        ("erm three half tablets of that vitamin dee thing", "3000 IU (3 × half dose)", None),
        ("erm two of that vitamin dee thing", None, 2),
        ("erm that vitamin dee thing half an hour ago", None, None),
        ("took half my fosh oyl and my veetamin dee", None, None),
    ],
)
async def test_voice_llm_tier_match_still_reads_the_fraction(
    client, monkeypatch, text, dose, count
):
    """The real LLM parser must read quantities locally, even if the model names the item."""
    import httpx

    from app.config import get_settings
    from app.services.voice_intent import ParsedIntent

    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    supp_id = await _add_supplement(
        client, token, fid, member_id, "Vitamin D3", dose=2000, dose_unit="IU"
    )

    async def unknown_parse(hypotheses, **kwargs):
        return hypotheses[0], [ParsedIntent(kind="unknown")]

    monkeypatch.setattr("app.api.voice.parse_voice_isolated", unknown_parse)
    monkeypatch.setattr("app.api.voice._llm_egress_ok", lambda: True)
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://ai:8001")
    real_client = httpx.AsyncClient

    class RawVoiceResponse(httpx.AsyncByteStream):
        def __init__(self, data):
            self.data = data

        async def __aiter__(self):
            import json

            yield json.dumps(self.data).encode()

    def llm_response(request):
        # A model's quantity must never override what the deterministic reader hears.
        return httpx.Response(
            200,
            stream=RawVoiceResponse(
                {
                    "kind": "supplement",
                    "name": "vitamin d",
                    "fraction": 0.75,
                    "amount": 9000,
                    "unit": "mg",
                }
            ),
        )

    async def ai_client(timeout):
        return real_client(transport=httpx.MockTransport(llm_response), timeout=timeout)

    monkeypatch.setattr("app.api.voice.ai_service_client", ai_client)
    parsed = await client.post(
        f"/families/{fid}/voice-intent", json={"text": text}, headers=_auth(token)
    )
    assert parsed.status_code == 200, parsed.text
    body = parsed.json()
    assert body["tier"] == "llm" and body["supplement_id"] == supp_id
    assert body["intake_dose"] == dose
    assert body["spoken_count"] == count


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "dose"),
    [
        ("took half my fish oil", "half dose"),
        ("took 250 mg of my metformin", "250 mg"),
    ],
)
async def test_voice_intake_without_regimen_strength_and_explicit_amount(client, text, dose):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    await _add_supplement(client, token, fid, member_id, "Fish Oil")
    await _add_supplement(client, token, fid, member_id, "Metformin", dose=500, dose_unit="mg")
    parsed = await client.post(
        f"/families/{fid}/voice-intent", json={"text": text}, headers=_auth(token)
    )
    assert parsed.status_code == 200, parsed.text
    assert parsed.json()["kind"] == "supplement"
    assert parsed.json()["intake_dose"] == dose


@pytest.mark.asyncio
async def test_voice_new_item_partial_dose_and_apply_length_boundary(client):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    parsed = await client.post(
        f"/families/{fid}/voice-intent", json={"text": "took half my zinc"}, headers=_auth(token)
    )
    assert parsed.status_code == 200, parsed.text
    assert parsed.json()["intake_dose"] == "half dose"
    assert parsed.json()["supplement_id"] is None
    applied = await client.post(
        f"/families/{fid}/voice-intent/apply-batch",
        json={
            "actions": [
                {
                    "kind": "supplement",
                    "member_id": member_id,
                    "supplement_name": "Zinc",
                    "intake_dose": "x" * 120,
                }
            ]
        },
        headers=_auth(token),
    )
    assert applied.status_code == 200, applied.text
    intakes = (await client.get(f"/families/{fid}/supplement-intakes", headers=_auth(token))).json()
    assert [i["dose"] for i in intakes] == ["x" * 120]


@pytest.mark.parametrize(
    ("fraction", "word"),
    [
        (0.25, "quarter"),
        (1 / 3, "a third"),
        (0.5, "half"),
        (2 / 3, "two-thirds"),
        (0.75, "three-quarters"),
    ],
)
def test_intake_dose_text_fraction_of_explicit_amount(fraction, word):
    q = IntakeQuantity(fraction=fraction, amount=20, unit="mg")
    product = f"{round(20 * fraction, 2):g}"
    assert intake_dose_text(q, 500, "mg") == f"{product} mg ({word} of 20 mg)"


@pytest.mark.parametrize(
    "text",
    [
        "took vitamin d quarter past eight",
        "took vitamin d quarter to eight",
        "took vitamin d quarter after eight",
        "took vitamin d a quarter of an hour ago",
        "took vitamin d quarter hour ago",
        "took vitamin d on the third",
        "took vitamin d third time today",
        "took a third vitamin d",
    ],
)
def test_time_and_ordinals_are_not_intake_fractions(text):
    assert read_intake_quantity(tokens_for(text)).fraction is None


@pytest.mark.parametrize(
    "text",
    [
        "took my vitamin d on 1/2",
        "took my vitamin d the 1/4",
        "took my vitamin d april 3/4",
        "took vitamin d 3/4 hour ago",
        "took vitamin d 1/2 minutes ago",
        "took vitamin d 1/3 ago",
    ],
)
def test_slash_dates_and_times_are_not_intake_fractions(text):
    assert read_intake_quantity(tokens_for(text)).fraction is None


def test_both_in_a_coordination_is_not_an_intake_count():
    assert read_intake_quantity(tokens_for("took both vitamin d and magnesium")).count is None
    assert read_intake_quantity(tokens_for("took both tablets of metformin")).count == 2


@pytest.mark.parametrize(
    ("count", "dose", "unit", "want"),
    [
        (2, 500, "mg", None),
        (3, 500, "mg", "750 mg (3 × half dose)"),
        (3, None, None, "3 × half dose"),
        (2, None, None, None),
    ],
)
def test_intake_dose_text_count_of_fractions(count, dose, unit, want):
    assert intake_dose_text(IntakeQuantity(fraction=0.5, count=count), dose, unit) == want


def test_read_intake_quantity_mixed_numbers_and_counts():
    # A mixed number is a dose factor: spoken ("one and a half"), or typed before a count unit.
    for text, factor, want in [
        ("took one and a half metformin", 1.5, "750 mg (1.5 × dose)"),
        ("took two and a quarter metformin", 2.25, "1125 mg (2.25 × dose)"),
        ("took 1,5 tablets of vitamin d", 1.5, "750 mg (1.5 × dose)"),
        ("took 1.5 tablets of vitamin d", 1.5, "750 mg (1.5 × dose)"),
    ]:
        q = read_intake_quantity(tokens_for(text))
        assert (q.factor, q.fraction, q.amount, q.count) == (factor, None, None, None), text
        assert intake_dose_text(q, 500, "mg") == want, text

    # A whole count is a factor only when the usual dose is stated per tablet or capsule.
    q = read_intake_quantity(tokens_for("took two tablets of vitamin d"))
    assert (q.count, q.factor) == (2, None)
    assert intake_dose_text(q, 1, "tablets") == "2 tablets (2 × dose)"
    assert intake_dose_text(q, 500, "mg") is None

    # Near-misses keep their own readings and never become a dose factor.
    q = read_intake_quantity(tokens_for("took one and a half mg of metformin"))
    assert (q.factor, q.fraction, q.amount, q.unit) == (None, None, 1.5, "mg")
    q = read_intake_quantity(tokens_for("took two and a half hours ago"))
    assert (q.factor, q.fraction) == (None, None)
    q = read_intake_quantity(tokens_for("took 1.5 metformin"))
    assert (q.factor, q.fraction, q.amount) == (None, None, None)

    # With no regimen dose the summary still says what the factor is.
    q = read_intake_quantity(tokens_for("took one and a half metformin"))
    assert intake_summary_suffix(q) == " · 1.5 × dose"
    r = parse_intent("took one and a half metformin", supplements=_vocab("Metformin"))
    assert r.kind == "supplement" and r.intake_quantity.factor == 1.5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("took two half tablets of metformin", None),
        ("took three half tablets of metformin", "750 mg (3 × half dose)"),
        ("took half a 20 mg tablet of metformin", "10 mg (half of 20 mg)"),
    ],
)
async def test_voice_computed_fraction_dose(client, text, want):
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    await _add_supplement(client, token, fid, member_id, "Metformin", dose=500, dose_unit="mg")
    response = await client.post(
        f"/families/{fid}/voice-intent", json={"text": text}, headers=_auth(token)
    )
    assert response.status_code == 200, response.text
    assert response.json()["intake_dose"] == want
    assert response.json()["spoken_count"] is None


def test_intake_quantity_reuses_consumed_time_indices(monkeypatch):
    def unexpected_resolve(*args):
        raise AssertionError("The caller already resolved the time span")

    monkeypatch.setattr("app.services.voice_intent.resolve_when", unexpected_resolve)
    tokens = tokens_for("took my vitamin d half an hour ago")
    assert read_intake_quantity(tokens, consumed={4, 5, 6}) == IntakeQuantity()


@pytest.mark.asyncio
@pytest.mark.parametrize("model_enabled", [False, True])
async def test_voice_llm_runs_after_discovery_commit(client, monkeypatch, model_enabled):
    import httpx
    from sqlalchemy import event, select
    from sqlalchemy.orm import Session

    from app import db
    from app.api import voice
    from app.config import get_settings
    from app.models.audit import AuditAction, AuditLog
    from app.models.feature_flag import FeatureFlag

    token, fid, mid = await _unit(client, "voice-model-phases@example.com")
    await _add_supplement(client, token, fid, mid, "Vitamin D3")
    monkeypatch.setattr(
        get_settings(), "ai_service_url", "http://127.0.0.1:8001" if model_enabled else ""
    )
    original_vocab, original_client = voice._supplement_vocab, httpx.AsyncClient
    original_egress = voice._llm_egress_ok
    request_session = None
    egress_state, model_state, policy_locks, audited = [], [], [], []

    async def vocabulary(session, *args):
        nonlocal request_session
        request_session = session
        return await original_vocab(session, *args)

    def egress():
        egress_state.append(
            (
                request_session.in_transaction(),
                bool(request_session.info.get("family_crypto_locks")),
            )
        )
        return original_egress()

    async def model(request):
        model_state.append(
            (
                request_session.in_transaction(),
                bool(request_session.info.get("family_crypto_locks")),
            )
        )
        async with db.SessionLocal() as check:
            audited.append(
                await check.scalar(
                    select(AuditLog.id).where(
                        AuditLog.family_id == uuid.UUID(fid),
                        AuditLog.action == AuditAction.supplement_read,
                    )
                )
                is not None
            )
        assert b"Vitamin D3" not in request.content
        return httpx.Response(200, stream=httpx.ByteStream(b'{"kind":"sleep","duration_min":420}'))

    def observe(execution):
        if not egress_state or execution.session is not request_session.sync_session:
            return
        entities = {
            entry.get("entity") for entry in getattr(execution.statement, "column_descriptions", ())
        }
        if FeatureFlag in entities:
            policy_locks.append(
                uuid.UUID(fid) in execution.session.info.get("family_crypto_locks", {})
            )

    monkeypatch.setattr(voice, "_supplement_vocab", vocabulary)
    monkeypatch.setattr(voice, "_llm_egress_ok", egress)

    async def ai_client(timeout):
        return original_client(transport=httpx.MockTransport(model), timeout=timeout)

    monkeypatch.setattr(voice, "ai_service_client", ai_client)
    event.listen(Session, "do_orm_execute", observe)
    try:
        response = await client.post(
            f"/families/{fid}/voice-intent",
            headers=_auth(token),
            json={"text": "a curious turn of phrase"},
        )
    finally:
        event.remove(Session, "do_orm_execute", observe)
    assert response.status_code == 200, response.text
    assert egress_state == [(False, False)]
    assert model_state == ([(False, False)] if model_enabled else [])
    assert audited == ([True] if model_enabled else [])
    assert response.json()["tier"] == ("llm" if model_enabled else "grammar")
    assert policy_locks and all(policy_locks)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change, expected_status", [("session", 401), ("role", 403), ("person", 404)]
)
async def test_voice_llm_rechecks_access_after_preparation(
    client, monkeypatch, change, expected_status
):
    import httpx
    from sqlalchemy import select, update

    from app import db
    from app.api import voice
    from app.config import get_settings
    from app.models.family import FamilyMember, Membership, Role
    from app.models.user import User

    token, fid, mid = await _unit(client, "voice-model-access@example.com")
    await _add_supplement(client, token, fid, mid, "Vitamin D3")
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    original_client = httpx.AsyncClient

    async def model(request):
        async with db.SessionLocal() as session:
            user_id = await session.scalar(
                select(FamilyMember.user_id).where(FamilyMember.id == uuid.UUID(mid))
            )
            if change == "session":
                await session.execute(
                    update(User)
                    .where(User.id == user_id)
                    .values(token_version=User.token_version + 1)
                )
            elif change == "role":
                await session.execute(
                    update(Membership)
                    .where(Membership.family_id == uuid.UUID(fid), Membership.user_id == user_id)
                    .values(role=Role.viewer)
                )
            else:
                await session.execute(
                    update(FamilyMember)
                    .where(FamilyMember.id == uuid.UUID(mid))
                    .values(erasure_requested_at=datetime.datetime.now(datetime.UTC))
                )
            await session.commit()
        return httpx.Response(200, stream=httpx.ByteStream(b'{"kind":"sleep","duration_min":420}'))

    async def ai_client(timeout):
        return original_client(transport=httpx.MockTransport(model), timeout=timeout)

    monkeypatch.setattr(voice, "ai_service_client", ai_client)
    response = await client.post(
        f"/families/{fid}/voice-intent",
        headers=_auth(token),
        json={"text": "a curious turn of phrase"},
    )
    assert response.status_code == expected_status, response.text


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize("phase", ["resolve_voice_member_isolated", "parse_voice_isolated"])
@pytest.mark.parametrize("cut", ["role", "voice"])
async def test_voice_runner_releases_locks_and_rechecks_access(client, monkeypatch, phase, cut):
    from sqlalchemy import select, update

    from app import db
    from app.api import voice
    from app.models.family import Membership, Role
    from app.models.feature_flag import FeatureFlag

    token, fid, mid = await _unit(client, "voice-runner-access@example.com")
    original_lock = voice.require_locked_family_access
    original_parse = getattr(voice, phase)
    request_session = None
    observed = []

    async def lock(family_id, current, session):
        nonlocal request_session
        request_session = session
        return await original_lock(family_id, current, session)

    async def parse(*args, **kwargs):
        observed.append(
            (
                request_session.in_transaction(),
                bool(request_session.info.get("family_crypto_locks")),
            )
        )
        result = await original_parse(*args, **kwargs)
        async with db.SessionLocal() as session:
            if cut == "role":
                await session.execute(
                    update(Membership)
                    .where(Membership.family_id == uuid.UUID(fid))
                    .values(role=Role.viewer)
                )
            else:
                flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "voice"))
                if flag is None:
                    flag = FeatureFlag(key="voice")
                    session.add(flag)
                flag.default_enabled = False
                flag.rules = {}
            await session.commit()
        return result

    monkeypatch.setattr(voice, "require_locked_family_access", lock)
    monkeypatch.setattr(voice, phase, parse)
    response = await client.post(
        f"/families/{fid}/voice-intent",
        headers=_auth(token),
        json={"text": "weight 82 kg", "member_id": mid},
    )
    assert observed == [(False, False)]
    assert response.status_code == (403 if cut == "role" else 404), response.text


@pytest.mark.asyncio
async def test_transcribe_hints_lock_only_target_and_never_read_other_families(client, monkeypatch):
    import httpx
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.api import voice
    from app.config import get_settings
    from app.models.supplement import Supplement

    token, first, mid = await _unit(client, "voice-hint-locks@example.com")
    second_unit = await legacy_create_unit(
        client,
        "/units",
        headers=_auth(token),
        json={"name": "Second unit", "password": "correct horse battery staple"},
    )
    assert second_unit.status_code == 201, second_unit.text
    second = second_unit.json()["id"]
    second_mid = await _self_member_id(client, token, second)
    await _add_supplement(client, token, first, mid, "Vitamin D3")
    await _add_supplement(client, token, second, second_mid, "Magnesium")
    private = await client.post(
        f"/families/{first}/supplements",
        headers=_auth(token),
        json={"member_id": mid, "name": "PRIVATE-HRT", "exclude_from_processing": True},
    )
    assert private.status_code == 201, private.text
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    original_client = httpx.AsyncClient
    original_policy = voice.require_target_policy
    family_ids = [uuid.UUID(first)]
    reads, model_state, forwarded = [], [], []
    request_session = None

    async def observed_policy(session, *args, **kwargs):
        nonlocal request_session
        request_session = session
        return await original_policy(session, *args, **kwargs)

    def observe(execution):
        entities = {
            entry.get("entity") for entry in getattr(execution.statement, "column_descriptions", ())
        }
        if Supplement in entities:
            reads.append(list(execution.session.info.get("family_crypto_locks", {})))

    async def model(request):
        model_state.append(
            (
                request_session.in_transaction(),
                bool(request_session.info.get("family_crypto_locks")),
            )
        )
        forwarded.append(request.content)
        return httpx.Response(200, json={"text": "took vitamin D"})

    monkeypatch.setattr(voice, "require_target_policy", observed_policy)

    async def _model_client(timeout):
        return original_client(transport=httpx.MockTransport(model), timeout=timeout)

    monkeypatch.setattr(voice, "ai_service_client", _model_client)
    event.listen(Session, "do_orm_execute", observe)
    try:
        response = await client.post(
            f"/voice/transcribe?family_id={first}",
            headers=_auth(token),
            files={"file": ("clip.webm", b"audio", "audio/webm")},
            data={"hints": "Vitamin D3, Magnesium, PRIVATE-HRT"},
        )
    finally:
        event.remove(Session, "do_orm_execute", observe)
    assert response.status_code == 200, response.text
    assert reads and all(held == family_ids for held in reads)
    assert model_state == [(False, False)]
    assert b"Vitamin D3" in forwarded[0] and b"Magnesium" not in forwarded[0]
    assert b"PRIVATE-HRT" not in forwarded[0]


@pytest.mark.asyncio
async def test_voice_core_refusal_has_no_success_receipt_and_valid_apply_is_canonical(client):

    from sqlalchemy import select

    from app import db
    from app.models.idempotency import IdempotencyKey
    from app.models.measurement import Measurement
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, family, member = await _unit(client, "voice-canonical@example.com")
    action = {
        "kind": "measurement",
        "member_id": member,
        "metric_type": "blood_glucose",
        "value": 90.091,
        "unit": "cups",
    }
    headers = {**_auth(token), "Idempotency-Key": "voice-canonical-refused-001"}
    response = await client.post(
        f"/families/{family}/voice-intent/apply", headers=headers, json=action
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "measurement_unit_unsupported"
    assert response.headers["cache-control"].startswith("no-store")
    async with db.SessionLocal() as session:
        assert not list(
            await session.scalars(
                select(Measurement).where(Measurement.family_id == uuid.UUID(family))
            )
        )
        assert not list(await session.scalars(select(IdempotencyKey)))
    action["unit"] = "mg/dL"
    response = await client.post(
        f"/families/{family}/voice-intent/apply", headers=headers, json=action
    )
    assert response.status_code == 200, response.text
    async with db.SessionLocal() as session:
        row = await session.scalar(
            select(Measurement).where(Measurement.family_id == uuid.UUID(family))
        )
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("test"), reason="canonical voice test"
        ) as cipher:
            assert row.unit == "mg/dL"
            assert derived_pair(cipher, row) == {"value": 5, "value2": None}


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("private", [False, True])
async def test_automated_creation_conflict_rolls_back_batch(client, monkeypatch, batch, private):
    from unittest.mock import AsyncMock

    from sqlalchemy import func, select

    import app.api.voice as route
    import app.db as db
    import app.services.supplement as service
    from app.models.idempotency import IdempotencyKey
    from app.models.supplement import SupplementIntake
    from tests.regimen_creation_cases import CreationCase
    from tests.test_supplements import _context

    token, fid, mid = await _context(client, "voice-create-guard@example.com")
    case = CreationCase(client, token, fid, mid)
    sentinel = "Private collision sentinel" if private else "  Ｒａｍｉｐｒｉｌ  "
    await case.create(
        kind="supplement", supplement_class="other", name=sentinel, exclude_from_processing=private
    )
    before = await case.counts()
    real = service.decrypt_payload

    def decrypt(cipher, supp):
        assert not supp.exclude_from_processing, "automation decrypted a private regimen"
        return real(cipher, supp)

    monkeypatch.setattr(service, "decrypt_payload", decrypt)
    published = AsyncMock()
    monkeypatch.setattr(route, "publish_change", published)
    bad = {
        "kind": "supplement",
        "member_id": mid,
        "supplement_name": sentinel if private else "Ramipril",
    }
    good = {"kind": "supplement", "member_id": mid, "supplement_name": "Earlier batch vitamin"}
    response = await client.post(
        f"/families/{fid}/voice-intent/apply" + ("-batch" if batch else ""),
        json={"actions": [good, bad]} if batch else bad,
        headers=case.auth("voice-conflict-create"),
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["candidates"] == []
    assert response.json()["detail"]["review_version"] is None
    assert "Private collision sentinel" not in response.text
    assert await case.counts() == before
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(SupplementIntake)
                .where(SupplementIntake.family_id == uuid.UUID(fid))
            )
            == 0
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(IdempotencyKey)
                .where(IdempotencyKey.key == "voice-conflict-create")
            )
            == 0
        )
    published.assert_not_awaited()


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("change", ["demoted", "removed", "session_revoked"])
async def test_voice_apply_rechecks_authority_after_family_lock(client, monkeypatch, batch, change):
    from unittest.mock import AsyncMock

    from sqlalchemy import func, select

    import app.api.voice as route
    import app.db as db
    from app.models.audit import AuditLog
    from app.models.family import Membership, Role
    from app.models.idempotency import IdempotencyKey
    from app.models.supplement import SupplementIntake
    from app.models.user import User
    from tests.regimen_creation_cases import CreationCase

    token, fid, mid = await _unit(client, "voice-authority@example.com")
    case = CreationCase(client, token, fid, mid)
    before = await case.counts()
    async with db.SessionLocal() as session:
        audit_before = await session.scalar(select(func.count()).select_from(AuditLog))
    real_lock = route.acquire_family_crypto_lock
    changed = False

    async def changed_before_lock(session, family_id, **kwargs):
        nonlocal changed
        if not changed:
            changed = True
            # Keep the waiter's ORM snapshot alive while another transaction commits.
            stale = await session.scalar(
                select(Membership).where(Membership.family_id == family_id)
            )
            assert stale.role == Role.owner
            async with db.SessionLocal() as other:
                membership = await other.get(Membership, stale.id)
                if change == "removed":
                    await other.delete(membership)
                elif change == "demoted":
                    membership.role = Role.viewer
                else:
                    user = await other.get(User, stale.user_id)
                    user.token_version += 1
                await other.commit()
        return await real_lock(session, family_id, **kwargs)

    monkeypatch.setattr(route, "acquire_family_crypto_lock", changed_before_lock)
    reservation = AsyncMock(wraps=route.reserve)
    monkeypatch.setattr(route, "reserve", reservation)
    published = AsyncMock()
    monkeypatch.setattr(route, "publish_change", published)
    action = {"kind": "supplement", "member_id": mid, "supplement_name": "New vitamin"}
    response = await client.post(
        f"/families/{fid}/voice-intent/apply" + ("-batch" if batch else ""),
        json={"actions": [action]} if batch else action,
        headers=case.auth("voice-authority-key"),
    )
    assert changed
    assert response.status_code == (401 if change == "session_revoked" else 404), response.text
    if change == "session_revoked":
        assert response.json()["detail"]["code"] == "revoked"
    assert await case.counts() == before
    async with db.SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(SupplementIntake)) == 0
        assert await session.scalar(select(func.count()).select_from(AuditLog)) == audit_before
        assert (
            await session.scalar(
                select(func.count())
                .select_from(IdempotencyKey)
                .where(IdempotencyKey.key == "voice-authority-key")
            )
            == 0
        )
    reservation.assert_not_awaited()
    published.assert_not_awaited()


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "number", ["9" * 65, "9" * 310, "9" * 500, "NaN", "Inf", "infinity", "1e999", "1e309"]
)
def test_voice_numeric_refusal_before_normalization(number):
    from app.services.voice_intent import parse_actions

    actions = parse_actions(f"weight {number} kg", supplements=[])
    assert len(actions) == 1
    assert actions[0].kind == "unknown"
    assert actions[0].reason == "unavailable"


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "text,expected",
    [
        ("felt well... please...", "felt well"),
        ("felt well\u00a0please\u00a0.", "felt well"),
        ("displease...", "displease"),
        ("please please...", "please"),
        ("....\u00a0", ""),
    ],
)
def test_journal_suffix_linear_golden(text, expected):
    from app.services.voice_intent import _strip_journal_suffix

    assert _strip_journal_suffix(text) == expected


@pytest.mark.security_foundation
def test_deep_clock_modifiers_refuse_without_recursion():
    from app.services.voice_intent import parse_actions

    actions = parse_actions("weight 82 kg at " + "half " * 1500 + "8", supplements=[])
    assert [(a.kind, a.reason) for a in actions] == [("unknown", "unavailable")]


@pytest.mark.security_foundation
async def test_five_alternatives_wire_shape_parses_only_four(client, monkeypatch):
    from app.api import voice
    from app.services.voice_intent import ParsedIntent

    token, family, _ = await _unit(client, "voice-five-alternatives@example.com")
    seen = []

    async def parse(hypotheses, **kwargs):
        seen.append(hypotheses)
        return hypotheses[0], [
            ParsedIntent(
                kind="measurement", metric_type="weight", value=82, unit="kg", confidence=1
            )
        ]

    monkeypatch.setattr(voice, "parse_voice_isolated", parse)
    response = await client.post(
        f"/families/{family}/voice-intent",
        headers=_auth(token),
        json={
            "text": "weight 82 kg",
            "alternatives": [
                "weight 83 kg",
                "weight 84 kg",
                "weight 85 kg",
                "weight 86 kg",
                "weight 87 kg",
            ],
        },
    )
    assert response.status_code == 200, response.text
    assert seen == [
        ("weight 82 kg", "weight 83 kg", "weight 84 kg", "weight 85 kg", "weight 86 kg")
    ]


@pytest.mark.security_foundation
@pytest.mark.parametrize("text", ["weight 1e999kg", "I drank " + "9" * 64 + " litres"])
def test_attached_or_derived_numeric_overflow_refuses(text):
    from app.services.voice_intent import parse_actions

    assert [(a.kind, a.reason) for a in parse_actions(text, supplements=[])] == [
        ("unknown", "unavailable")
    ]


@pytest.mark.security_foundation
def test_voice_raw_utf8_and_numeric_exact_limits():
    from app.services.parser_limits import VoiceAdmissionError, finite_number, validate_hypothesis

    validate_hypothesis("é" * 8192)
    with pytest.raises(VoiceAdmissionError, match="unavailable"):
        validate_hypothesis("é" * 8192 + "x")
    assert finite_number("9" * 64) is not None
    assert finite_number("9" * 65) is None
    validate_hypothesis("9" * 64)
    with pytest.raises(VoiceAdmissionError, match="unavailable"):
        validate_hypothesis("9" * 65)


@pytest.mark.security_foundation
@pytest.mark.parametrize("sign", ["\u2013", "\u2014", "\u2212"])
def test_unicode_exponent_sign_refuses_before_suffix_reading(sign):
    from app.services.voice_intent import parse_actions

    for text in (f"weight 1e{sign}999 kg", f"I drank 1e{sign}999 ml water"):
        assert [(a.kind, a.reason) for a in parse_actions(text, supplements=[])] == [
            ("unknown", "unavailable")
        ]


@pytest.mark.security_foundation
async def test_voice_extreme_stored_dose_has_sanitized_refusal(client, monkeypatch):
    from unittest.mock import AsyncMock

    from app.api import voice

    token, family, member = await _unit(client, "voice-large-dose@example.com")
    supplement = await _add_supplement(client, token, family, member, "Vitamin D")
    monkeypatch.setattr(
        voice,
        "_supplement_vocab",
        AsyncMock(
            return_value=[
                SupplementVocab(uuid.UUID(supplement), "Vitamin D", "supplement", 1e308, "mg")
            ]
        ),
    )
    response = await client.post(
        f"/families/{family}/voice-intent",
        headers=_auth(token),
        json={"text": "took half my vitamin D"},
    )
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "parser_unavailable"
    assert "Vitamin" not in response.text and "1e" not in response.text


@pytest.mark.security_foundation
async def test_voice_private_regimen_never_decrypted_or_sent_to_runner(client, monkeypatch):
    from app.api import voice
    from app.security.envelope import FamilyCipher

    token, family, member = await _unit(client, "voice-private-vocab@example.com")
    private_contexts = set()
    public_ids = set()
    for kind in ("supplement", "medication"):
        for private in (False, True):
            response = await client.post(
                f"/families/{family}/supplements",
                headers=_auth(token),
                json={
                    "member_id": member,
                    "kind": kind,
                    "name": f"{'SECRET' if private else 'Public'} {kind}",
                    "dose": 123 if private else 2,
                    "dose_unit": "mg",
                    "exclude_from_processing": private,
                },
            )
            assert response.status_code == 201, response.text
            if private:
                private_contexts.add(f"supplement:{response.json()['id']}".encode())
            else:
                public_ids.add(uuid.UUID(response.json()["id"]))

    decrypted = []
    decrypt = FamilyCipher.decrypt_str

    def observed_decrypt(self, data, *, context):
        decrypted.append(row_of(context))
        return decrypt(self, data, context=context)

    payloads = []
    parse = voice.parse_voice_isolated

    async def observed_parse(hypotheses, **kwargs):
        payloads.extend(kwargs["supplements"])
        return await parse(hypotheses, **kwargs)

    monkeypatch.setattr(FamilyCipher, "decrypt_str", observed_decrypt)
    monkeypatch.setattr(voice, "parse_voice_isolated", observed_parse)
    response = await client.post(
        f"/families/{family}/voice-intent",
        headers=_auth(token),
        json={"text": "weight 82 kg"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["value"] == 82
    assert {row.id for row in payloads} == public_ids
    assert all(row.dose == 2 and row.dose_unit == "mg" for row in payloads)
    assert not private_contexts.intersection(decrypted)
    assert "SECRET" not in response.text


@pytest.mark.security_foundation
@pytest.mark.parametrize("number", ["100" + "0" * 62, "100e999", "NaN", "infinity"])
async def test_voice_raw_alternative_numeric_refusal_survives_character_cap(
    client, monkeypatch, number
):
    from unittest.mock import AsyncMock

    from app.api import voice

    token, family, _ = await _unit(client, "voice-raw-alternative@example.com")
    llm = AsyncMock(return_value=None)
    member_parser = AsyncMock(return_value=None)
    monkeypatch.setattr(voice, "_llm_egress_ok", lambda: True)
    monkeypatch.setattr(voice, "_llm_parse", llm)
    monkeypatch.setattr(voice, "resolve_voice_member_isolated", member_parser)
    response = await client.post(
        f"/families/{family}/voice-intent",
        headers=_auth(token),
        json={"text": "hello", "alternatives": [" " * 490 + "weight " + number + " kg"]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [(action["kind"], action["reason"]) for action in body["actions"]] == [
        ("unknown", "unavailable")
    ]
    assert body["transcript"] == ""
    member_parser.assert_not_awaited()
    llm.assert_not_awaited()


@pytest.mark.security_foundation
async def test_voice_admitted_alternative_keeps_character_cap(client, monkeypatch):
    from app.api import voice

    token, family, _ = await _unit(client, "voice-alternative-cap@example.com")
    parse = voice.parse_voice_isolated
    seen = []

    async def observed_parse(hypotheses, **kwargs):
        seen.append(hypotheses)
        return await parse(hypotheses, **kwargs)

    monkeypatch.setattr(voice, "parse_voice_isolated", observed_parse)
    alternative = "weight 82 kg" + " " * 500
    response = await client.post(
        f"/families/{family}/voice-intent",
        headers=_auth(token),
        json={"text": "hello", "alternatives": [alternative]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["value"] == 82
    assert seen == [("hello", alternative[:500])]


@pytest.mark.security_foundation
@pytest.mark.parametrize("dose", [float("inf"), float("-inf"), float("nan")])
async def test_voice_legacy_nonfinite_dose_has_sanitized_refusal(client, monkeypatch, dose):
    import json
    from unittest.mock import AsyncMock

    from app import db
    from app.api import voice
    from app.models.supplement import Supplement
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    token, family, member = await _unit(client, "voice-nonfinite-dose@example.com")
    supplement = await _add_supplement(
        client, token, family, member, "SECRET legacy regimen", dose=2, dose_unit="mg"
    )
    async with db.SessionLocal() as session:
        row = await session.get(Supplement, uuid.UUID(supplement))
        async with open_family_cipher(
            session, uuid.UUID(family), Principal.worker("test"), reason="legacy dose fixture"
        ) as cipher:
            payload = json.loads(
                cipher.decrypt_str(
                    row.payload_ciphertext, context=row.aad_context("payload_ciphertext")
                )
            )
            payload["dose"] = dose
            row.payload_ciphertext = cipher.encrypt(
                json.dumps(payload).encode(), context=row.aad_context("payload_ciphertext")
            )
        await session.commit()
    llm = AsyncMock(return_value=None)
    monkeypatch.setattr(voice, "_llm_egress_ok", lambda: True)
    monkeypatch.setattr(voice, "_llm_parse", llm)
    response = await client.post(
        f"/families/{family}/voice-intent",
        headers=_auth(token),
        json={"text": "weight 82 kg"},
    )
    assert response.status_code == 503, response.text
    assert response.json()["detail"] == {
        "code": "parser_unavailable",
        "message": "Document processing is unavailable. Please try again.",
    }
    assert response.headers["cache-control"].startswith("no-store")
    assert "SECRET" not in response.text
    llm.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize("batch", [False, True])
async def test_voice_private_selected_source_refused_before_decrypt(client, monkeypatch, batch):
    from sqlalchemy import func, select

    from app import db
    from app.models.supplement import SupplementIntake
    from app.security.envelope import FamilyCipher

    token, fid, mid = await _unit(client, "private-selected-voice@example.com")
    response = await client.post(
        f"/families/{fid}/supplements",
        headers=_auth(token),
        json={"member_id": mid, "name": "PRIVATE-VOICE", "exclude_from_processing": True},
    )
    assert response.status_code == 201, response.text
    sid = response.json()["id"]
    original = FamilyCipher.decrypt
    opened = []

    def decrypt(cipher, *args, **kwargs):
        opened.append(kwargs.get("context"))
        return original(cipher, *args, **kwargs)

    # The first request that carries the family's keys seals the names the sign-up left.
    await client.get(f"/families/{fid}/members", headers=_auth(token))
    monkeypatch.setattr(FamilyCipher, "decrypt", decrypt)
    action = {"kind": "supplement", "member_id": mid, "supplement_id": sid}
    response = await client.post(
        f"/families/{fid}/voice-intent/{'apply-batch' if batch else 'apply'}",
        headers=_auth(token),
        json={"actions": [action]} if batch else action,
    )
    assert response.status_code == 404, response.text
    assert [c for c in opened if not c.startswith(b"member:")] == []  # people's names only
    async with db.SessionLocal() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(SupplementIntake)
                .where(SupplementIntake.supplement_id == uuid.UUID(sid))
            )
            == 0
        )
    # Ordinary deliberate logging keeps its existing private-access contract.
    response = await client.post(
        f"/families/{fid}/supplements/{sid}/log", headers=_auth(token), json={}
    )
    assert response.status_code == 201, response.text


@pytest.mark.asyncio
@pytest.mark.security_foundation
async def test_voice_vocabulary_privacy_flip_during_parser_refuses_result(client, monkeypatch):
    from sqlalchemy import update

    from app import db
    from app.api import voice
    from app.models.supplement import Supplement

    token, fid, mid = await _unit(client, "private-vocabulary-flip@example.com")
    sid = await _add_supplement(client, token, fid, mid, "Vitamin D3")
    original = voice.parse_voice_isolated

    async def parse(*args, **kwargs):
        result = await original(*args, **kwargs)
        async with db.SessionLocal() as session:
            await session.execute(
                update(Supplement)
                .where(Supplement.id == uuid.UUID(sid))
                .values(exclude_from_processing=True)
            )
            await session.commit()
        return result

    monkeypatch.setattr(voice, "parse_voice_isolated", parse)
    response = await client.post(
        f"/families/{fid}/voice-intent",
        headers=_auth(token),
        json={"text": "I took my vitamin D", "member_id": mid},
    )
    assert response.status_code == 404, response.text
    assert "Vitamin D3" not in response.text


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize("phase", ["before_transport", "after_transport"])
async def test_voice_hint_sources_rechecked_at_vendor_boundaries(client, monkeypatch, phase):
    import httpx
    from sqlalchemy import update

    from app import db
    from app.api import voice
    from app.config import get_settings
    from app.models.supplement import Supplement

    token, fid, mid = await _unit(client, "private-hint-flip@example.com")
    sid = await _add_supplement(client, token, fid, mid, "Vitamin D3")
    monkeypatch.setattr(get_settings(), "ai_service_url", "http://127.0.0.1:8001")
    monkeypatch.setattr(voice, "_is_external_host", lambda _: False)
    policy = voice.require_target_policy
    calls = 0
    transports = []

    async def privatize():
        async with db.SessionLocal() as session:
            await session.execute(
                update(Supplement)
                .where(Supplement.id == uuid.UUID(sid))
                .values(exclude_from_processing=True)
            )
            await session.commit()

    async def check(*args, **kwargs):
        nonlocal calls
        calls += 1
        if phase == "before_transport" and calls == 3:
            await privatize()
        return await policy(*args, **kwargs)

    async def transport(request):
        transports.append(request.content)
        if phase == "after_transport":
            await privatize()
        return httpx.Response(
            200, json={"text": "Vitamin D3" if phase == "after_transport" else "Synthetic capture"}
        )

    original_client = httpx.AsyncClient
    monkeypatch.setattr(voice, "require_target_policy", check)

    async def _transport_client(timeout):
        return original_client(transport=httpx.MockTransport(transport), timeout=timeout)

    monkeypatch.setattr(voice, "ai_service_client", _transport_client)
    response = await client.post(
        f"/voice/transcribe?family_id={fid}",
        headers=_auth(token),
        files={"file": ("clip.webm", b"synthetic-audio", "audio/webm")},
        data={"hints": "Vitamin D3"},
    )
    assert response.status_code == (200 if phase == "before_transport" else 404), response.text
    assert len(transports) == 1
    assert "Vitamin D3" not in response.text
    if phase == "before_transport":
        assert b"Vitamin D3" not in transports[0]


@pytest.mark.asyncio
async def test_voice_dose_on_a_zoneless_schedule_is_dated_on_the_speakers_day(client, monkeypatch):
    """A zoneless (legacy) schedule is counted on the viewer's day by every client, so a spoken
    dose with no date is filed on the speaker's local day, not the UTC date of the instant."""
    import app.api.voice as voice_api

    now = datetime.datetime(2026, 9, 7, 20, 0, tzinfo=datetime.UTC)  # 09-08 in Auckland
    monkeypatch.setattr(voice_api, "_now", lambda: now)
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    supp_id = await _add_supplement(client, token, fid, member_id, "Vitamin D3")
    applied = await client.post(
        f"/families/{fid}/voice-intent/apply",
        json={
            "kind": "supplement",
            "member_id": member_id,
            "supplement_id": supp_id,
            "tz": "Pacific/Auckland",
        },
        headers=_auth(token),
    )
    assert applied.status_code == 200, applied.text
    window = "start=2026-09-01&end=2026-09-30"
    intakes = (
        await client.get(f"/families/{fid}/supplement-intakes?{window}", headers=_auth(token))
    ).json()
    assert [i["taken_on"] for i in intakes] == ["2026-09-08"]


@pytest.mark.asyncio
async def test_a_voice_created_item_starts_on_the_day_its_first_dose_is_filed(client, monkeypatch):
    """20:00 in Los Angeles is already tomorrow in UTC: an item created by voice started on the
    UTC date, the day after the dose it was created for."""
    import app.api.voice as voice_api

    now = datetime.datetime(2026, 9, 8, 3, 0, tzinfo=datetime.UTC)  # 09-07 20:00 in Los Angeles
    monkeypatch.setattr(voice_api, "_now", lambda: now)
    reg = await _register(client)
    token = reg["access_token"]
    fid = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    member_id = await _self_member_id(client, token, fid)
    applied = await client.post(
        f"/families/{fid}/voice-intent/apply",
        json={
            "kind": "supplement",
            "member_id": member_id,
            "supplement_name": "Magnesium",
            "tz": "America/Los_Angeles",
        },
        headers=_auth(token),
    )
    assert applied.status_code == 200, applied.text
    window = "start=2026-09-01&end=2026-09-30"
    intakes = (
        await client.get(f"/families/{fid}/supplement-intakes?{window}", headers=_auth(token))
    ).json()
    assert [i["taken_on"] for i in intakes] == ["2026-09-07"]
    rows = (
        await client.get(f"/families/{fid}/supplements?include_inactive=true", headers=_auth(token))
    ).json()
    assert [r["started_on"] for r in rows if r["name"] == "Magnesium"] == ["2026-09-07"]
