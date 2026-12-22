"""Built-in condition-hub templates + the condition matcher.

The server is the one definition: clients read the templates through the API.
Privacy (unchanged from the client design): the matcher runs over records decrypted in the
SAME request — nothing is ever queried BY concept, and no template key reaches a URL, a
query string, a log line or a Tier-0 column (a hub's template_key is inside its payload).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Any

from pydantic import TypeAdapter

from app.schemas.hubs import HubTemplateOut, Tile
from app.services import questionnaire_catalog


@dataclass(frozen=True)
class HubTemplateDef:
    key: str
    label: str
    title_matches: tuple[str, ...]  # lowercase substrings of the decrypted title
    code_prefixes: tuple[str, ...]  # ICD-10 prefixes of the decrypted concept code
    pinned_metrics: tuple[str, ...]  # measurement series keys (metric or "other:<name>")
    analytes: tuple[str, ...]
    questionnaires: tuple[str, ...]
    episode_kinds: tuple[str, ...]
    screenings: tuple[str, ...] = ()
    rich_panels: tuple[str, ...] = ()


CONDITION_HUBS: tuple[HubTemplateDef, ...] = (
    HubTemplateDef(
        key="diabetes",
        label="Diabetes",
        title_matches=("diabetes", "t1d", "t2d"),
        code_prefixes=("E10", "E11", "E13"),
        pinned_metrics=("blood_glucose", "weight", "blood_pressure"),
        analytes=("hba1c", "egfr", "creatinine"),
        questionnaires=(),
        episode_kinds=("hypo",),
        screenings=("diabetic_eye_screening", "diabetic_foot_check", "urine_acr"),
        rich_panels=("glucose", "insulin", "carbs"),
    ),
    HubTemplateDef(
        key="hypertension",
        label="Blood pressure",
        title_matches=("hypertension", "high blood pressure"),
        code_prefixes=("I10", "I11", "I12", "I13", "I15"),
        pinned_metrics=("blood_pressure", "heart_rate", "weight"),
        analytes=("total_cholesterol", "egfr", "creatinine"),
        questionnaires=(),
        episode_kinds=(),
    ),
    HubTemplateDef(
        key="asthma",
        label="Asthma",
        title_matches=("asthma",),
        code_prefixes=("J45", "J46"),
        pinned_metrics=("peak_flow",),
        analytes=(),
        questionnaires=("mrc",),
        episode_kinds=("asthma_attack",),
    ),
    HubTemplateDef(
        key="copd",
        label="COPD",
        title_matches=("copd", "chronic obstructive"),
        code_prefixes=("J44",),
        pinned_metrics=("peak_flow", "oxygen_saturation"),
        analytes=(),
        questionnaires=("mrc",),
        episode_kinds=("asthma_attack",),
    ),
    HubTemplateDef(
        key="migraine",
        label="Migraine",
        title_matches=("migraine",),
        code_prefixes=("G43",),
        pinned_metrics=("other:mood", "other:stress"),
        analytes=(),
        questionnaires=(),
        episode_kinds=("migraine", "headache"),
        rich_panels=("triggers",),
    ),
    HubTemplateDef(
        key="ibd",
        label="IBD",
        title_matches=("crohn", "ulcerative colitis", "ibd", "inflammatory bowel"),
        code_prefixes=("K50", "K51"),
        pinned_metrics=("weight",),
        analytes=(
            "calprotectin",
            "crp",
            "hemoglobin",
            "ferritin",
            "albumin",
            "vitamin_b12",
        ),
        questionnaires=("hbi", "phq9", "gad7"),
        episode_kinds=("ibd_flare",),
        screenings=("ibd_surveillance_colonoscopy", "bone_density_scan"),
        rich_panels=("triggers",),
    ),
    HubTemplateDef(
        key="perimenopause",
        label="Perimenopause",
        title_matches=("perimenopause", "menopause", "menopausal"),
        code_prefixes=("N95",),
        # First-class metric keys, NOT `other:hrv` (promoted out of the custom namespace).
        pinned_metrics=("hrv", "resting_heart_rate"),
        analytes=(),
        questionnaires=(),
        episode_kinds=("hot_flush", "night_sweat"),
        rich_panels=("triggers",),
    ),
    HubTemplateDef(
        key="chronic_pain",
        label="Chronic pain",
        title_matches=("chronic pain", "fibromyalgia", "arthritis", "osteoarthritis", "back pain"),
        code_prefixes=("M79", "M25", "M15", "M16", "M17", "M06", "M05", "M54"),
        pinned_metrics=("steps",),
        analytes=(),
        questionnaires=(),
        episode_kinds=("pain_flare",),
        rich_panels=("triggers",),
    ),
    HubTemplateDef(
        key="ibs",
        label="IBS / gut",
        title_matches=("ibs", "irritable bowel"),
        code_prefixes=("K58",),
        pinned_metrics=("weight",),
        analytes=(),
        questionnaires=(),
        episode_kinds=("gut_flare",),
        rich_panels=("triggers",),
    ),
    HubTemplateDef(
        key="pots",
        label="POTS / dysautonomia",
        title_matches=("pots", "dysautonomia", "postural tachycardia", "postural orthostatic"),
        code_prefixes=("G90", "I49"),
        pinned_metrics=("heart_rate",),
        analytes=(),
        questionnaires=(),
        episode_kinds=("pots_flare",),
        rich_panels=("stand_test", "triggers"),
    ),
    HubTemplateDef(
        key="ckd",
        label="Kidney health",
        title_matches=("chronic kidney", "ckd", "renal failure", "nephropathy"),
        code_prefixes=("N18",),
        pinned_metrics=("blood_pressure", "weight"),
        analytes=("egfr", "creatinine", "urea", "potassium"),
        questionnaires=(),
        episode_kinds=(),
    ),
    HubTemplateDef(
        key="anticoagulation",
        label="Anticoagulation",
        title_matches=(
            "atrial fibrillation",
            "warfarin",
            "anticoagul",
            "dvt",
            "pulmonary embolism",
        ),
        code_prefixes=("I48", "I26", "I80", "I82"),
        pinned_metrics=("inr", "heart_rate"),
        analytes=("inr",),
        questionnaires=(),
        episode_kinds=(),
    ),
    HubTemplateDef(
        key="mental_health",
        label="Mood & anxiety",
        title_matches=("depression", "anxiety", "depressive"),
        code_prefixes=("F32", "F33", "F41"),
        pinned_metrics=("other:mood", "other:stress", "other:energy"),
        analytes=(),
        questionnaires=("phq9", "gad7", "phq15"),
        episode_kinds=("panic_attack",),
    ),
    HubTemplateDef(
        key="epilepsy",
        label="Epilepsy",
        title_matches=("epilepsy", "seizure disorder"),
        code_prefixes=("G40",),
        pinned_metrics=(),
        analytes=(),
        questionnaires=(),
        episode_kinds=("seizure",),
    ),
)

TEMPLATES_BY_KEY: dict[str, HubTemplateDef] = {t.key: t for t in CONDITION_HUBS}


@dataclass(frozen=True)
class RecordFacts:
    """The decrypted facts the matcher needs — built in-request, never stored."""

    record_type: str
    title: str
    code: str | None = None
    ended_on: datetime.date | None = None


def hub_seed_title(t: HubTemplateDef) -> str:
    """A condition title that re-matches ``t`` (the gallery's "Enable dashboard" seed)."""
    label = t.label.lower()
    if any(m in label for m in t.title_matches):
        return t.label
    first = t.title_matches[0] if t.title_matches else t.label
    return first[:1].upper() + first[1:]


def hub_for_condition(record: RecordFacts) -> HubTemplateDef | None:
    """ICD-10 prefix first (precise), then title substring. Conditions only."""
    if record.record_type != "condition":
        return None
    code = (record.code or "").upper()
    if code:
        for t in CONDITION_HUBS:
            if any(code.startswith(p) for p in t.code_prefixes):
                return t
    title = record.title.lower()
    for t in CONDITION_HUBS:
        if any(m in title for m in t.title_matches):
            return t
    return None


def match_hubs(records: list[RecordFacts]) -> dict[str, list[RecordFacts]]:
    """Ongoing (no ``ended_on``) conditions grouped by the template they match."""
    out: dict[str, list[RecordFacts]] = {}
    for r in records:
        if r.ended_on is not None:
            continue
        t = hub_for_condition(r)
        if t is not None:
            out.setdefault(t.key, []).append(r)
    return out


_TILES = TypeAdapter(list[Tile])

# The page's FIXED rich-panel order (ConditionHubPage renders these in this order whatever
# order a definition lists them in).
RICH_PANEL_ORDER: tuple[str, ...] = ("glucose", "insulin", "carbs", "stand_test", "triggers")


def default_tiles(t: HubTemplateDef) -> list[Tile]:
    """Expand a template into the tile list that reproduces today's fixed hub page."""
    raw: list[dict[str, Any]] = []
    for key in t.pinned_metrics:
        raw.append(
            {
                "kind": "chart",
                "ref": {"domain": "measurement", "key": key, "field": "value"},
                "width": "half",
                "height": "tall",
                "annotations": False,
            }
        )
    for panel in RICH_PANEL_ORDER:
        if panel in t.rich_panels:
            tile: dict[str, Any] = {"kind": panel, "width": "full", "height": "tall"}
            if panel == "triggers":
                tile["pack"] = t.key
            raw.append(tile)
    raw.append({"kind": "medications", "width": "half", "height": "tall"})
    if t.episode_kinds:
        raw.append({"kind": "episodes", "kinds": list(t.episode_kinds)})
    # The template's own core instruments, then any catalog instrument that names this
    # template (an extension may supply one).
    extra = (
        q.key
        for q in questionnaire_catalog.CATALOG.values()
        if t.key in q.hub_templates and q.key not in t.questionnaires
    )
    for q in (*t.questionnaires, *extra):
        raw.append({"kind": "assessment", "questionnaire_key": q})
    for a in t.analytes:
        raw.append({"kind": "lab_trend", "analyte": a})
    if t.screenings:
        raw.append({"kind": "screening", "keys": list(t.screenings)})
    raw.append({"kind": "documents"})
    raw.append({"kind": "appointments", "days_ahead": 90})
    for i, tile in enumerate(raw):
        tile["id"] = f"t{i}"
    return _TILES.validate_python(raw)


def template_out(t: HubTemplateDef) -> HubTemplateOut:
    # `title` = the title a hub created from this template starts with — the
    # seed title, which also re-matches the template if the gallery seeds a condition with it.
    return HubTemplateOut(key=t.key, label=t.label, title=hub_seed_title(t), tiles=default_tiles(t))
