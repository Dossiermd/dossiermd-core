import { describe, expect, it } from "vitest";
import {
  CATEGORY_LABELS,
  SEVERITY_RANK,
  allAnswered,
  audienceHint,
  bandForScore,
  canStartQuestionnaire,
  categoryLabel,
  filterQuestionnaires,
  firedFlags,
  groupByCategory,
  previewScore,
  severityBadgeClass,
  needsCrisisResources,
  severeAdvice,
  severityWithFlags,
  suggestedFor,
} from "./questionnaires";
import type { QuestionnaireDef } from "./types";

/** A minimal PHQ-9-shaped definition with the item-9 flag the catalog now ships. */
function phq9(): QuestionnaireDef {
  const freq = [
    { label: "Not at all", value: 0 },
    { label: "Several days", value: 1 },
    { label: "More than half the days", value: 2 },
    { label: "Nearly every day", value: 3 },
  ];
  return {
    key: "phq9",
    name: "Patient Health Questionnaire (PHQ-9)",
    short_name: "PHQ-9",
    category: "mental_health",
    description: "A nine-item screen for depression.",
    instructions: "Over the last 2 weeks…",
    sex: null,
    min_age: 12,
    max_age: null,
    higher_is_worse: true,
    disclaimer: "Screening, not a diagnosis.",
    citation: "Kroenke et al.",
    max_score: 27,
    questions: Array.from({ length: 9 }, (_, i) => ({
      id: `q${i + 1}`,
      text: `Item ${i + 1}`,
      options: freq,
      input: "options",
      count_min: 0,
      count_max: 0,
    })),
    item_flags: [
      {
        question_id: "q9",
        min_value: 1,
        severity: "high",
        label: "You mentioned thoughts of self-harm",
        advice: "Please talk to someone today.",
        crisis: true,
      },
    ],
    bands: [
      { min: 0, max: 4, label: "Minimal depression", severity: "none", advice: null },
      { min: 5, max: 9, label: "Mild depression", severity: "low", advice: null },
      { min: 10, max: 14, label: "Moderate depression", severity: "moderate", advice: null },
      { min: 15, max: 19, label: "Moderately severe depression", severity: "high", advice: null },
      { min: 20, max: 27, label: "Severe depression", severity: "severe", advice: null },
    ],
  } as QuestionnaireDef;
}

function def(over: Partial<QuestionnaireDef>): QuestionnaireDef {
  return { ...phq9(), item_flags: [], ...over } as QuestionnaireDef;
}

// --- existing helpers (previously untested) -------------------------------------------

describe("scoring preview", () => {
  it("sums the selected option values and knows when it is complete", () => {
    const d = phq9();
    const partial = { q1: 2, q2: 1 };
    expect(previewScore(partial)).toBe(3);
    expect(allAnswered(d, partial)).toBe(false);
    const full = Object.fromEntries(d.questions.map((q) => [q.id, 1]));
    expect(previewScore(full)).toBe(9);
    expect(allAnswered(d, full)).toBe(true);
  });

  it("maps a score to its inclusive band", () => {
    const d = phq9();
    expect(bandForScore(d, 0)?.label).toBe("Minimal depression");
    expect(bandForScore(d, 4)?.label).toBe("Minimal depression");
    expect(bandForScore(d, 5)?.label).toBe("Mild depression");
    expect(bandForScore(d, 27)?.label).toBe("Severe depression");
    expect(bandForScore(d, 99)).toBeNull();
  });

  it("colours by concern, and falls back for an unknown severity", () => {
    expect(severityBadgeClass("none")).toContain("emerald");
    expect(severityBadgeClass("severe")).toContain("red");
    expect(severityBadgeClass(null)).toContain("muted");
  });

  it("builds an audience hint from the surfacing metadata", () => {
    expect(audienceHint(def({ sex: "male", min_age: 40, max_age: null }))).toBe("Male · ages 40+");
    expect(audienceHint(def({ sex: null, min_age: 18, max_age: 65 }))).toBe("ages 18–65");
    expect(audienceHint(def({ sex: null, min_age: null, max_age: 5 }))).toBe("up to age 5");
    expect(audienceHint(def({ sex: null, min_age: null, max_age: null }))).toBeNull();
  });
});

// --- Item flags + severity escalation (TWIN of the backend) ---------------------

describe("item flags", () => {
  it("fires on any positive answer to a flagged item, regardless of the total", () => {
    const d = phq9();
    const clean = Object.fromEntries(d.questions.map((q) => [q.id, 0]));
    expect(firedFlags(d, clean)).toEqual([]);

    // The audit's headline reproduction: 3/27 — the lowest, greenest band.
    const answers = { ...clean, q9: 3 };
    expect(previewScore(answers)).toBe(3);
    expect(bandForScore(d, 3)?.severity).toBe("none");
    const fired = firedFlags(d, answers);
    expect(fired).toHaveLength(1);
    expect(fired[0].crisis).toBe(true);
  });

  it("fires at the boundary value and not below it", () => {
    const d = phq9();
    const clean = Object.fromEntries(d.questions.map((q) => [q.id, 0]));
    expect(firedFlags(d, { ...clean, q9: 0 })).toEqual([]);
    expect(firedFlags(d, { ...clean, q9: 1 })).toHaveLength(1);
  });

  it("ignores a flagged item that has not been answered yet", () => {
    // Mid-form, before q9 is reached: no premature crisis callout.
    const d = phq9();
    expect(firedFlags(d, { q1: 3, q2: 3 })).toEqual([]);
  });

  it("raises the severity but never lowers it", () => {
    const flags = [{ question_id: "q9", severity: "high", label: "L", advice: "A", crisis: true }];
    expect(severityWithFlags("none", flags)).toBe("high");
    expect(severityWithFlags("low", flags)).toBe("high");
    expect(severityWithFlags("severe", flags)).toBe("severe"); // never pulled down
    expect(severityWithFlags("none", [])).toBe("none");
    expect(severityWithFlags(null, [])).toBeNull();
    expect(severityWithFlags(null, flags)).toBe("high");
  });

  it("shows crisis lines for a crisis answer, or a severe total on a questionnaire they fit", () => {
    expect(needsCrisisResources([{ crisis: true }], "none", "respiratory")).toBe(true);
    expect(needsCrisisResources([], "severe", "mental_health")).toBe(true);
    expect(needsCrisisResources([], "severe", "substance_use")).toBe(true);
    expect(needsCrisisResources([], "severe", "respiratory")).toBe(false);
    expect(needsCrisisResources([], "severe", undefined)).toBe(true);
    expect(needsCrisisResources([], "high", "mental_health")).toBe(false);
    expect(needsCrisisResources([], null, "mental_health")).toBe(false);
  });

  it("gives the advice of a severe band only", () => {
    const d = def({ bands: [
      { min: 1, max: 4, label: "Grade 4", severity: "high", advice: "Not this" },
      { min: 5, max: 5, label: "Grade 5", severity: "severe", advice: "See your doctor promptly." },
    ] });
    expect(severeAdvice(d, 5)).toBe("See your doctor promptly.");
    expect(severeAdvice(d, 4)).toBeNull();
    expect(severeAdvice(undefined, 5)).toBeNull();
  });

  it("orders the ladder the way the backend does", () => {
    expect(SEVERITY_RANK).toEqual({ none: 0, low: 1, moderate: 2, high: 3, severe: 4 });
  });
});

// --- Grouping, filtering and relevance -----------------------------------------

describe("instrument picker helpers", () => {
  it("only excludes definitions explicitly unavailable for new takes", () => {
    expect(canStartQuestionnaire(def({ key: "ad8", available_for_new: false }))).toBe(false);
    expect(canStartQuestionnaire(def({ key: "dast10", available_for_new: true }))).toBe(true);
    expect(canStartQuestionnaire(def({ key: "phq9" }))).toBe(true);
  });

  it("does not suggest an unavailable instrument even when demographics match", () => {
    const ad8 = def({ key: "ad8", min_age: 60, available_for_new: false });
    expect(suggestedFor([ad8], { sex: "female", age: 70 })).toEqual([]);
  });

  const defs = [
    def({ key: "phq9", name: "PHQ-9", short_name: "PHQ-9", category: "mental_health" }),
    def({ key: "gad7", name: "GAD-7", short_name: "GAD-7", category: "mental_health" }),
    def({
      key: "auditc",
      name: "Alcohol Use Screen (AUDIT-C)",
      short_name: "AUDIT-C",
      category: "substance_use",
      description: "A three-question screen for risky drinking.",
    }),
    def({
      key: "ipss",
      name: "International Prostate Symptom Score (IPSS)",
      short_name: "IPSS",
      category: "urology",
      sex: "male",
      min_age: 40,
    }),
    def({ key: "epds", name: "EPDS", short_name: "EPDS", category: "mental_health", sex: "female" }),
  ];

  it("groups in a stable, curated section order", () => {
    const groups = groupByCategory(defs);
    expect(groups.map((g) => g.category)).toEqual(["mental_health", "substance_use", "urology"]);
    expect(groups[0].defs.map((d) => d.key)).toEqual(["phq9", "gad7", "epds"]);
  });

  it("labels every category the catalog can emit", () => {
    for (const category of [
      "mental_health",
      "substance_use",
      "urology",
      "cognition",
      "function",
      "falls",
      "respiratory",
      "digestive",
      "risk",
      "fitness",
    ]) {
      expect(CATEGORY_LABELS[category]).toBeTruthy();
    }
    // An unknown category still renders something rather than blanking the section.
    expect(categoryLabel("something_new")).toBe("Something new");
  });

  it("filters on name, short name and description", () => {
    expect(filterQuestionnaires(defs, "alc").map((d) => d.key)).toEqual(["auditc"]);
    expect(filterQuestionnaires(defs, "PHQ").map((d) => d.key)).toEqual(["phq9"]);
    expect(filterQuestionnaires(defs, "risky drinking").map((d) => d.key)).toEqual(["auditc"]);
    expect(filterQuestionnaires(defs, "  ").map((d) => d.key)).toHaveLength(defs.length);
    expect(filterQuestionnaires(defs, "zzz")).toEqual([]);
  });

  it("suggests by sex and age without ever gating", () => {
    // A 45-year-old man: IPSS is suggested, EPDS is not — but both stay in the catalog.
    const man = suggestedFor(defs, { sex: "male", age: 45 });
    expect(man.map((d) => d.key)).toContain("ipss");
    expect(man.map((d) => d.key)).not.toContain("epds");
    // A 30-year-old woman: EPDS suggested, IPSS not.
    const woman = suggestedFor(defs, { sex: "female", age: 30 });
    expect(woman.map((d) => d.key)).toContain("epds");
    expect(woman.map((d) => d.key)).not.toContain("ipss");
    // Too young for the prostate screen even though the sex matches.
    expect(suggestedFor(defs, { sex: "male", age: 20 }).map((d) => d.key)).not.toContain("ipss");
    // Unknown demographics suggest nothing rather than guessing.
    expect(suggestedFor(defs, { sex: null, age: null })).toEqual([]);
  });
});
