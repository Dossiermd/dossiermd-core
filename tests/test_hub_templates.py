"""Server-side hub templates + matcher."""

from __future__ import annotations

import datetime

import pytest

from app.services import questionnaire_catalog as qcatalog
from app.services.hubs.templates import (
    CONDITION_HUBS,
    TEMPLATES_BY_KEY,
    RecordFacts,
    default_tiles,
    hub_for_condition,
    hub_seed_title,
    match_hubs,
    template_out,
)
from tests.hub_helpers import auth, ctx


def rec(title: str, code: str | None = None, ended_on: datetime.date | None = None) -> RecordFacts:
    return RecordFacts(record_type="condition", title=title, code=code, ended_on=ended_on)


def test_matches_by_icd10_prefix_first():
    assert hub_for_condition(rec("Some diagnosis", "E11.9")).key == "diabetes"
    assert hub_for_condition(rec("Something", "I48")).key == "anticoagulation"


def test_falls_back_to_title_substrings():
    assert hub_for_condition(rec("Type 2 diabetes")).key == "diabetes"
    assert hub_for_condition(rec("Crohn's disease")).key == "ibd"
    assert hub_for_condition(rec("Chronic migraine")).key == "migraine"


def test_only_conditions_match_and_unknown_gets_none():
    assert hub_for_condition(RecordFacts(record_type="note", title="diabetes diary")) is None
    assert hub_for_condition(rec("Broken toe")) is None


def test_catalog_sanity():
    assert len(CONDITION_HUBS) == 14
    assert [h.key for h in CONDITION_HUBS] == [
        "diabetes",
        "hypertension",
        "asthma",
        "copd",
        "migraine",
        "ibd",
        "perimenopause",
        "chronic_pain",
        "ibs",
        "pots",
        "ckd",
        "anticoagulation",
        "mental_health",
        "epilepsy",
    ]
    for h in CONDITION_HUBS:
        assert len(h.title_matches) + len(h.code_prefixes) > 0
        assert (
            len(h.pinned_metrics)
            + len(h.analytes)
            + len(h.questionnaires)
            + len(h.episode_kinds)
            + len(h.rich_panels)
        ) > 0


def test_diabetes_carries_its_panels():
    dia = TEMPLATES_BY_KEY["diabetes"]
    assert dia.rich_panels == ("glucose", "insulin", "carbs")
    # The template names only core instruments; an extension's diabetes screener names the
    # template itself (``Questionnaire.hub_templates``).
    assert dia.questionnaires == ()
    assert "blood_pressure" in dia.pinned_metrics


def test_match_hubs_groups_ongoing_conditions():
    m = match_hubs([rec("Type 2 diabetes"), rec("Essential hypertension", "I10")])
    assert sorted(m) == ["diabetes", "hypertension"]
    assert len(m["diabetes"]) == 1


def test_match_hubs_excludes_ended_and_non_conditions():
    m = match_hubs(
        [
            rec("Type 2 diabetes", ended_on=datetime.date(2024, 1, 1)),
            RecordFacts(record_type="note", title="diabetes diary"),
            rec("Broken toe"),
        ]
    )
    assert m == {}


def test_match_hubs_collects_several_under_one_key():
    assert len(match_hubs([rec("Type 1 diabetes"), rec("T2D")])["diabetes"]) == 2


def test_every_seed_title_rematches_its_hub():
    for h in CONDITION_HUBS:
        seeded = hub_for_condition(rec(hub_seed_title(h)))
        assert seeded is not None and seeded.key == h.key, h.key


def test_seed_title_prefers_label_else_capitalised_term():
    assert hub_seed_title(TEMPLATES_BY_KEY["diabetes"]) == "Diabetes"
    assert hub_seed_title(TEMPLATES_BY_KEY["hypertension"]) == "Hypertension"


def test_pins_never_use_a_stale_promoted_key():
    promoted = {
        "hrv",
        "hrv_rmssd",
        "hrv_sdnn",
        "resting_heart_rate",
        "vo2max",
        "vo2_max",
        "calories_burned",
        "active_calories",
    }
    stale = [
        f"{h.key} pins {k}"
        for h in CONDITION_HUBS
        for k in h.pinned_metrics
        if k.startswith("other:") and k[6:].lower() in promoted
    ]
    assert stale == []
    assert "other:mood" in {k for h in CONDITION_HUBS for k in h.pinned_metrics}


# (kind, distinguishing key) for every tile, in order — today's fixed ConditionHubPage.
EXPECTED: dict[str, list[tuple[str, str | None]]] = {
    "diabetes": [
        ("chart", "blood_glucose"),
        ("chart", "weight"),
        ("chart", "blood_pressure"),
        ("glucose", None),
        ("insulin", None),
        ("carbs", None),
        ("medications", None),
        ("episodes", "hypo"),
        # An instrument the catalog ties to this template (an extension may supply one).
        *[
            ("assessment", q.key)
            for q in qcatalog.CATALOG.values()
            if "diabetes" in q.hub_templates
        ],
        ("lab_trend", "hba1c"),
        ("lab_trend", "egfr"),
        ("lab_trend", "creatinine"),
        ("screening", "diabetic_eye_screening,diabetic_foot_check,urine_acr"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "hypertension": [
        ("chart", "blood_pressure"),
        ("chart", "heart_rate"),
        ("chart", "weight"),
        ("medications", None),
        ("lab_trend", "total_cholesterol"),
        ("lab_trend", "egfr"),
        ("lab_trend", "creatinine"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "asthma": [
        ("chart", "peak_flow"),
        ("medications", None),
        ("episodes", "asthma_attack"),
        ("assessment", "mrc"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "copd": [
        ("chart", "peak_flow"),
        ("chart", "oxygen_saturation"),
        ("medications", None),
        ("episodes", "asthma_attack"),
        ("assessment", "mrc"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "migraine": [
        ("chart", "other:mood"),
        ("chart", "other:stress"),
        ("triggers", "migraine"),
        ("medications", None),
        ("episodes", "migraine,headache"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "ibd": [
        ("chart", "weight"),
        ("triggers", "ibd"),
        ("medications", None),
        ("episodes", "ibd_flare"),
        ("assessment", "hbi"),
        ("assessment", "phq9"),
        ("assessment", "gad7"),
        ("lab_trend", "calprotectin"),
        ("lab_trend", "crp"),
        ("lab_trend", "hemoglobin"),
        ("lab_trend", "ferritin"),
        ("lab_trend", "albumin"),
        ("lab_trend", "vitamin_b12"),
        ("screening", "ibd_surveillance_colonoscopy,bone_density_scan"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "perimenopause": [
        ("chart", "hrv"),
        ("chart", "resting_heart_rate"),
        ("triggers", "perimenopause"),
        ("medications", None),
        ("episodes", "hot_flush,night_sweat"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "chronic_pain": [
        ("chart", "steps"),
        ("triggers", "chronic_pain"),
        ("medications", None),
        ("episodes", "pain_flare"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "ibs": [
        ("chart", "weight"),
        ("triggers", "ibs"),
        ("medications", None),
        ("episodes", "gut_flare"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "pots": [
        ("chart", "heart_rate"),
        ("stand_test", None),
        ("triggers", "pots"),
        ("medications", None),
        ("episodes", "pots_flare"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "ckd": [
        ("chart", "blood_pressure"),
        ("chart", "weight"),
        ("medications", None),
        ("lab_trend", "egfr"),
        ("lab_trend", "creatinine"),
        ("lab_trend", "urea"),
        ("lab_trend", "potassium"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "anticoagulation": [
        ("chart", "inr"),
        ("chart", "heart_rate"),
        ("medications", None),
        ("lab_trend", "inr"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "mental_health": [
        ("chart", "other:mood"),
        ("chart", "other:stress"),
        ("chart", "other:energy"),
        ("medications", None),
        ("episodes", "panic_attack"),
        ("assessment", "phq9"),
        ("assessment", "gad7"),
        ("assessment", "phq15"),
        ("documents", None),
        ("appointments", "90"),
    ],
    "epilepsy": [
        ("medications", None),
        ("episodes", "seizure"),
        ("documents", None),
        ("appointments", "90"),
    ],
}


def _shape(tile) -> tuple[str, str | None]:
    k = tile.kind
    if k == "chart":
        return k, tile.ref.key
    if k == "triggers":
        return k, tile.pack
    if k == "episodes":
        return k, ",".join(tile.kinds)
    if k == "assessment":
        return k, tile.questionnaire_key
    if k == "lab_trend":
        return k, tile.analyte
    if k == "screening":
        return k, ",".join(tile.keys)
    if k == "appointments":
        return k, str(tile.days_ahead)
    return k, None


@pytest.mark.parametrize("key", sorted(EXPECTED))
def test_default_tiles_reproduce_todays_fixed_page(key):
    from app.services.hubs.templates import TEMPLATES_BY_KEY

    tiles = default_tiles(TEMPLATES_BY_KEY[key])
    assert [_shape(t) for t in tiles] == EXPECTED[key]
    assert [t.id for t in tiles] == [f"t{i}" for i in range(len(tiles))]
    charts = [t for t in tiles if t.kind == "chart"]
    assert all(t.ref.domain == "measurement" and t.width == "half" for t in charts)
    # CURRENT ConditionHubPage passes only data: chart notes are not wired there.
    assert all(t.annotations is False for t in charts)
    assert all(t.width == "full" for t in tiles if t.kind in {"glucose", "triggers"})


def test_every_template_is_expanded():
    from app.services.hubs.templates import CONDITION_HUBS

    assert set(EXPECTED) == {t.key for t in CONDITION_HUBS}
    assert template_out(CONDITION_HUBS[0]).label == "Diabetes"
    assert template_out(CONDITION_HUBS[0]).title == "Diabetes"
    assert (
        template_out(CONDITION_HUBS[1]).title == "Hypertension"
    )  # label "Blood pressure" doesn't re-match


@pytest.mark.asyncio
async def test_template_catalog_endpoint(client):
    token, fid, _m = await ctx(client, "hub-tpl@example.com")
    r = await client.get(f"/families/{fid}/hub-templates", headers=auth(token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert [t["key"] for t in body][:2] == ["diabetes", "hypertension"]
    assert body[0]["tiles"][0]["kind"] == "chart"
    assert (body[0]["title"], body[1]["title"]) == ("Diabetes", "Hypertension")


def test_templates_name_only_instruments_the_catalog_holds():
    # Templates name instruments by key; an instrument an edition may lack must instead
    # name the template from its own definition, so no tile ever points at nothing.
    for t in CONDITION_HUBS:
        for key in t.questionnaires:
            assert qcatalog.get(key) is not None, (t.key, key)


def test_a_catalog_instrument_naming_a_template_gets_its_tile(monkeypatch):
    import dataclasses

    extra = dataclasses.replace(qcatalog.get("phq9"), key="screen_x", hub_templates=("asthma",))
    monkeypatch.setitem(qcatalog.CATALOG, "screen_x", extra)
    tiles = default_tiles(TEMPLATES_BY_KEY["asthma"])
    keys = [t.questionnaire_key for t in tiles if t.kind == "assessment"]
    assert keys[-1] == "screen_x"
    assert "screen_x" not in [
        t.questionnaire_key
        for t in default_tiles(TEMPLATES_BY_KEY["hypertension"])
        if t.kind == "assessment"
    ]


def test_template_references_name_real_catalog_entries():
    """A template key that names no catalogue entry draws a tile that never fills: the IBD hub
    once asked for "haemoglobin" while lab results are stored as "hemoglobin"."""
    from app.services import condition_pack_catalog, lab_catalog
    from app.services.hubs.screening import SCREENINGS

    for h in CONDITION_HUBS:
        for analyte in h.analytes:
            assert analyte in lab_catalog.CATALOG, f"{h.key}: {analyte}"
        for q in h.questionnaires:
            assert qcatalog.get(q) is not None, f"{h.key}: {q}"
        for s in h.screenings:
            assert s in SCREENINGS, f"{h.key}: {s}"
        if "triggers" in h.rich_panels:
            assert condition_pack_catalog.get_pack(h.key) is not None, h.key
