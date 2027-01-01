import { MEDICATION_CLASS_LABELS, SUPPLEMENT_CLASS_LABELS, regimenClassLabel, regimenVocabulary, classifySupplement } from "./supplements";
import { describe, expect, it } from "vitest";
import type { DoseSchedule } from "./doseSchedule";
import * as supplements from "./supplements";
import { adherenceOver, doseTargetLabel, inForce, rowSchedule, adherenceDayLevel, derivedSupplementNutrient, doseChipLabel, removeDoseLabel, FREQUENCY_LABELS, supplementSummary, TREATMENT_CYCLES_POINTER } from "./supplements";
import type { Supplement } from "./types";
import { addDaysIso, formatClock } from "./utils";

// Twin of the backend `derive_supplement_nutrients` (app/services/supplement.py) — keep the
// cases in sync with tests/test_nutrient_targets.py so the live hint matches what's stored.
describe("derivedSupplementNutrient (single-ingredient name + dose → nutrient)", () => {
  it("uses the same strict decimal dose as the real regimen save", () => {
    for (const raw of ["6,2", "6.2", " 6,2 "])
      expect(derivedSupplementNutrient("Vitamin C", raw, "mg")).toEqual({ key: "vitamin_c_mg", amount: 6.2 });
    expect(derivedSupplementNutrient("Vitamin C", "1,234", "mg")).toEqual({ key: "vitamin_c_mg", amount: 1.234 });
    for (const raw of ["1e3", "1,234,567", "1.234,5", "6,,2"])
      expect(derivedSupplementNutrient("Vitamin C", raw, "mg")).toBeNull();
  });
  it("recognises a plain 'Vitamin C 500 mg' (the reported bug)", () => {
    expect(derivedSupplementNutrient("Vitamin C", 500, "mg")).toEqual({
      key: "vitamin_c_mg",
      amount: 500,
    });
  });

  it("converts a mass vitamin-D dose to IU (1 µg = 40 IU)", () => {
    expect(derivedSupplementNutrient("Vitamin D3", 25, "mcg")).toEqual({
      key: "vitamin_d_iu",
      amount: 1000,
    });
    expect(derivedSupplementNutrient("Vitamin D", 1000, "IU")).toEqual({
      key: "vitamin_d_iu",
      amount: 1000,
    });
  });

  it("handles mg/µg/g minerals", () => {
    expect(derivedSupplementNutrient("Iron", 18, "mg")).toEqual({ key: "iron_mg", amount: 18 });
    expect(derivedSupplementNutrient("Vitamin B12", 500, "mcg")).toEqual({
      key: "vitamin_b12_ug",
      amount: 500,
    });
  });

  it("does not guess for a non-mass/IU dose unit or an unrecognised name", () => {
    expect(derivedSupplementNutrient("Vitamin C gummies", 1, "gummy")).toBeNull();
    expect(derivedSupplementNutrient("Magnesium", 1, "tablet")).toBeNull();
    expect(derivedSupplementNutrient("Fish oil", 1000, "mg")).toBeNull();
    expect(derivedSupplementNutrient("Vitamin C", 0, "mg")).toBeNull();
    expect(derivedSupplementNutrient("Vitamin C", null, "mg")).toBeNull();
  });
});

describe("adherenceDayLevel (intake-history heatmap day colour)", () => {
  const base = { asNeeded: false, target: 1, effStart: "2026-01-01", endedOn: null, today: "2026-06-01" };

  it("a PAST once-daily day with no dose is INCOMPLETE (orange), not off — the reported bug", () => {
    expect(adherenceDayLevel("2026-03-15", 0, base)).toBe("incomplete");
  });
  it("a met once-daily day is full", () => {
    expect(adherenceDayLevel("2026-03-15", 1, base)).toBe("full");
  });
  it("a twice-daily day with one of two doses is incomplete; two is full", () => {
    const opts = { ...base, target: 2 };
    expect(adherenceDayLevel("2026-03-15", 1, opts)).toBe("incomplete");
    expect(adherenceDayLevel("2026-03-15", 2, opts)).toBe("full");
  });
  it("days before the regimen started (or after it ended) are off, never missed", () => {
    expect(adherenceDayLevel("2025-12-31", 0, base)).toBe("off");
    expect(adherenceDayLevel("2026-05-02", 0, { ...base, endedOn: "2026-05-01" })).toBe("off");
  });
  it("today's shortfall is off (in progress), but a completed today is full", () => {
    expect(adherenceDayLevel("2026-06-01", 0, base)).toBe("off");
    expect(adherenceDayLevel("2026-06-01", 1, base)).toBe("full");
  });
  it("as-needed: any dose is full, no dose is off (never missed)", () => {
    const opts = { ...base, asNeeded: true };
    expect(adherenceDayLevel("2026-03-15", 1, opts)).toBe("full");
    expect(adherenceDayLevel("2026-03-15", 0, opts)).toBe("off");
  });
  it("a non-dose day (target 0 — e.g. a Tuesday for a Mondays-only schedule) is never a miss", () => {
    const opts = { ...base, target: 0 };
    expect(adherenceDayLevel("2026-03-15", 0, opts)).toBe("off");
    expect(adherenceDayLevel("2026-03-15", 1, opts)).toBe("full");
    expect(adherenceDayLevel("2025-12-31", 1, opts)).toBe("off"); // still bounded by the regimen
  });
});

describe("TREATMENT_CYCLES_POINTER", () => {
  it("keeps the wording shared with Android and iOS", () => {
    expect(TREATMENT_CYCLES_POINTER).toBe(
      "On a repeating course of chemo, biologics or infusions? Track it in Treatment cycles.",
    );
  });
});

describe("FREQUENCY_LABELS", () => {
  it("labels the derived `custom` frequency a richer schedule reports", () => {
    expect(FREQUENCY_LABELS.custom).toBe("Custom schedule");
  });
});

// The frequency-keyed slot/dose helpers were a second definition of "how many doses, when" next
// to lib/doseSchedule (`expectedDoses`, the editor's slots), and the server map `dosesPerDay`
// mirrored (`_DOSES_PER_DAY`) is gone. Nothing may bring them back beside the schedule.
describe("frequency-keyed dose helpers", () => {
  it.each([
    "reminderSlots",
    "defaultReminderTimes",
    "fitReminderTimes",
    "dosesPerDay",
    "SUPPLEMENT_FREQUENCIES",
  ])("%s is no longer exported — the dose schedule is the one definition", (name) => {
    expect(supplements).not.toHaveProperty(name);
  });
});

// ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift
describe("doseChipLabel", () => {
  it("appends the recorded dose", () => {
    expect(doseChipLabel("08:10", "1000 IU (half dose)")).toBe("08:10 · 1000 IU (half dose)");
  });
  it("leaves a usual dose alone", () => {
    expect(doseChipLabel("08:10", null)).toBe("08:10");
    expect(doseChipLabel("08:10", undefined)).toBe("08:10");
    expect(doseChipLabel("logged", "  ")).toBe("logged");
  });
  it("trims the dose", () => {
    expect(doseChipLabel("08:10", " 500 mg ")).toBe("08:10 · 500 mg");
    expect(doseChipLabel("08:10", null, true)).toBe("Skipped · 08:10");
    expect(doseChipLabel("logged", null, true)).toBe("Skipped");
  });
});


describe("removeDoseLabel", () => {
  it("identifies the logged time or falls back to earlier", () => {
    expect(removeDoseLabel("08:10")).toBe("Remove dose logged 08:10");
    expect(removeDoseLabel("09:45")).toBe("Remove dose logged 09:45");
    expect(removeDoseLabel("09:45", true)).toBe("Remove dose skipped 09:45");
    expect(removeDoseLabel("logged")).toBe("Remove dose logged earlier");
  });
});

// The line under a regimen's name on its own page. Every web surface that shows it reads this
// one helper — the Inbox's medication picker included — so none can drift.
describe("supplementSummary", () => {
  const TODAY = "2026-10-16";
  const daily: DoseSchedule = {
    pattern: "daily",
    every: 1,
    weekdays: [],
    month_day: null,
    cycle_on: null,
    cycle_off: null,
    anchor_date: "2026-09-07",
    slots: [{ time: null, label: null }],
    remind: false,
    tz: null,
  };
  const regimen = (over: Partial<Supplement>): Supplement =>
    ({
      frequency: "daily",
      started_on: "2026-09-07",
      schedule: daily,
      dose: null,
      dose_unit: null,
      timing: null,
      intake_timing: null,
      ...over,
    }) as Supplement;

  it("reads dose · schedule · intake, with no old time of day once a dose says when", () => {
    const timed = { ...daily, slots: [{ time: "08:00", label: null }] };
    expect(
      supplementSummary(
        regimen({ dose: 500, dose_unit: "mg", timing: "evening", intake_timing: "with_food", schedule: timed }),
        TODAY,
      ),
    ).toBe(`500 mg · Every day · ${formatClock("08:00")} · With food`);
  });

  it("names an old time of day in the app's words while no dose says when", () => {
    expect(supplementSummary(regimen({ timing: "morning" }), TODAY)).toBe("Every day · once a day · Morning");
    // A stored value the app has no word for shows as stored.
    expect(supplementSummary(regimen({ timing: "dawn" }), TODAY)).toBe("Every day · once a day · dawn");
  });

  it("lets a dose's own label say when, too", () => {
    const labelled: DoseSchedule = { ...daily, slots: [{ time: null, label: "with_dinner" }] };
    expect(supplementSummary(regimen({ timing: "morning", schedule: labelled }), TODAY)).toBe(
      "Every day · with dinner",
    );
  });

  it("reads a row from before schedules through its frequency", () => {
    expect(
      supplementSummary(regimen({ schedule: undefined, frequency: "as_needed", dose: 200, dose_unit: "mg" }), TODAY),
    ).toBe("200 mg · As needed");
  });
});

describe("adherenceOver (server compute_adherence over a window)", () => {
  const daily = rowSchedule({ frequency: "daily", started_on: "2026-09-01", schedule: null }, "2026-09-10");

  it("is logged / expected over the regimen's days inside the window", () => {
    const taken = ["2026-09-01", "2026-09-02", "2026-09-03", "2026-09-05"];
    expect(adherenceOver(daily, { started_on: "2026-09-01" }, taken, null, "2026-09-10", "2026-09-20")).toEqual({ ratio: 0.4, days: 10 });
  });

  it("starts at the window when the regimen began earlier", () => {
    const taken = ["2026-09-06", "2026-09-07"];
    expect(adherenceOver(daily, { started_on: "2026-09-01" }, taken, "2026-09-06", "2026-09-10", "2026-09-20")).toEqual({ ratio: 0.4, days: 5 });
  });

  it("clamps an over-logged window at 1 and refuses what can't be measured", () => {
    const taken = ["2026-09-01", "2026-09-01", "2026-09-01", "2026-09-02"];
    expect(adherenceOver(daily, { started_on: "2026-09-01" }, taken, null, "2026-09-03", "2026-09-20")?.ratio).toBe(1);
    const asNeeded = rowSchedule({ frequency: "as_needed", started_on: "2026-09-01", schedule: null }, "2026-09-10");
    expect(adherenceOver(asNeeded, { started_on: "2026-09-01" }, [], null, "2026-09-10", "2026-09-20")).toBeNull();
    expect(adherenceOver(daily, { started_on: null }, [], null, "2026-09-10", "2026-09-20")).toBeNull();
    expect(adherenceOver(daily, { started_on: "2026-09-01", ended_on: "2026-08-01" }, [], null, "2026-09-10", "2026-09-20")).toBeNull();
  });
});

// TWIN: tests/test_adherence_scored_days.py, Android RegimenPresentationTest.kt.
describe("the days adherence is scored on", () => {
  const today = "2026-10-30";
  const ago = (n: number) => addDaysIso(today, -n);
  const from = (first: number, last: number) => Array.from({ length: first - last + 1 }, (_, i) => ago(last + i));
  const daily = rowSchedule({ frequency: "daily", started_on: ago(40), schedule: null }, today);
  const over = (schedule: DoseSchedule, item: Parameters<typeof adherenceOver>[1], taken: string[], on: string = today) =>
    adherenceOver(schedule, item, taken, ago(29), today, on)?.ratio ?? null;

  it("leaves out a pause, and doses logged during it", () => {
    const paused = { started_on: ago(29), spans: [{ started_on: ago(29), ended_on: ago(25) }, { started_on: ago(10), ended_on: null }] };
    expect(adherenceOver(daily, paused, [...from(29, 25), ...from(10, 0)], ago(29), today, today)).toEqual({ ratio: 1, days: 16 });
    expect(over(daily, paused, [...from(29, 25), ...from(9, 0), ago(15)])).toBeCloseTo(15 / 16);
  });

  it("gives a day in a pause or under an older schedule no dose target", () => {
    const item = { spans: [{ started_on: ago(29), ended_on: ago(25) }, { started_on: ago(10) }], schedule_from: ago(27) };
    expect([28, 27, 25, 24, 11, 10, 0].map((n) => inForce(item, ago(n)))).toEqual([false, true, true, false, false, true, true]);
    expect(inForce({}, ago(40))).toBe(true);
    const schedule = rowSchedule({ frequency: "daily", started_on: ago(40) } as Parameters<typeof rowSchedule>[0], ago(0));
    expect([28, 25, 11].map((n) => doseTargetLabel(item, schedule, ago(n)))).toEqual(["earlier schedule", "1 expected", "not scheduled"]);
  });

  it("starts at the last change of the schedule", () => {
    const twice = rowSchedule({ frequency: "twice_daily", started_on: ago(40), schedule: null }, today);
    const changed = { started_on: ago(40), schedule_from: ago(9) };
    expect(over(twice, changed, [...from(29, 0), ...from(9, 0)])).toBe(1);
    // Daily, then weekly two weeks ago, and both weekly doses missed: no figure, never 100%.
    const weekly = rowSchedule({ frequency: "weekly", started_on: ago(43), schedule: null }, today);
    expect(over(weekly, { started_on: ago(40), schedule_from: ago(13) }, from(29, 14))).toBeNull();
  });

  it("does not count a dose still due today as missed", () => {
    expect(over(daily, { started_on: ago(2) }, [ago(2), ago(1)])).toBeNull();
    expect(over(daily, { started_on: ago(2) }, from(2, 0))).toBe(1);
    expect(over(daily, { started_on: ago(3) }, [ago(3), ago(2)])).toBeCloseTo(2 / 3);
    // A window that is over has no dose left to take.
    expect(over(daily, { started_on: ago(3) }, [ago(3), ago(2)], ago(-1))).toBe(0.5);
  });
});

it("withholds adherence below the server's evidence floors", () => {
  const daily = rowSchedule({ frequency: "daily", started_on: "2026-09-01" }, "2026-09-02");
  expect(adherenceOver(daily, { started_on: "2026-09-01" }, [], null, "2026-09-02", "2026-09-20")).toBeNull();
  const weekly = rowSchedule({ frequency: "weekly", started_on: "2026-09-01" }, "2026-09-10");
  expect(adherenceOver(weekly, { started_on: "2026-09-01" }, [], null, "2026-09-10", "2026-09-20")).toBeNull();
});

describe("kind vocabulary and classes", () => {
  it("declares all classes and keeps nutritional classification separate", () => {
    expect(MEDICATION_CLASS_LABELS).toEqual({"analgesic": "Pain relief", "nsaid": "Anti-inflammatory medicine", "antiplatelet": "Antiplatelet", "antibiotic": "Antibiotic", "ace_inhibitor": "ACE inhibitor", "arb": "Angiotensin receptor blocker", "calcium_channel_blocker": "Calcium channel blocker", "beta_blocker": "Beta blocker", "statin": "Statin", "antidiabetic": "Diabetes medicine", "insulin": "Insulin", "thyroid": "Thyroid medicine", "ppi": "Proton pump inhibitor", "h2_antagonist": "H2 blocker", "bronchodilator": "Bronchodilator", "corticosteroid": "Corticosteroid", "leukotriene_antagonist": "Leukotriene blocker", "antihistamine": "Antihistamine", "ssri": "SSRI antidepressant", "antidepressant": "Antidepressant", "anticonvulsant": "Anticonvulsant", "benzodiazepine": "Benzodiazepine", "anticoagulant": "Anticoagulant", "diuretic": "Diuretic", "supplement_rx": "Prescribed vitamin or mineral", "other": "Other medicine"});
    expect(SUPPLEMENT_CLASS_LABELS).toEqual({"vitamin": "Vitamin", "mineral": "Mineral", "botanical": "Botanical / herb", "enzyme": "Enzyme", "probiotic": "Probiotic", "amino_acid": "Amino acid", "fatty_acid": "Fatty acid", "protein": "Protein", "other": "Other"});
    for (const [code, label] of Object.entries(MEDICATION_CLASS_LABELS))
      expect(regimenClassLabel("medication", code)).toBe(label);
    for (const [code, label] of Object.entries(SUPPLEMENT_CLASS_LABELS))
      expect(regimenClassLabel("supplement", code)).toBe(label);
    expect(regimenClassLabel("medication", "vitamin")).toBe("Other medicine");
    expect(regimenClassLabel("medication", "future_code")).toBe("Other medicine");
    expect(regimenClassLabel("supplement", "future_code")).toBe("Other supplement");
    expect(regimenClassLabel("medication", null)).toBe("Other medicine");
    expect(regimenClassLabel("supplement", null)).toBe("Other supplement");
    expect(classifySupplement("Vitamin D")).toBe("vitamin");
    expect(classifySupplement("Xylanase")).toBe("enzyme");
  });
  it.each(["medication", "supplement"] as const)("uses exact %s copy", (kind) => {
    const title = kind === "medication" ? "Medication" : "Supplement";
    const v = regimenVocabulary(kind);
    expect([v.add, v.added, v.actions, v.reminder, v.stop, v.start, v.stopped,
      v.deleteDescription, v.keepTaking, v.stopConfirmation("Example")]).toEqual([
      `Add ${kind}`, `${title} added`, `${title} actions`, `${title} reminder`,
      "Stop taking", "Start taking again", "Stopped taking",
      `This removes the ${kind} and its dose history.`, "Keep taking",
      "Stop taking Example? Reminders will stop. Your dose history will be kept.",
    ]);
    expect(doseChipLabel("08:10", "1000 IU (half dose)")).toBe("08:10 · 1000 IU (half dose)");
    expect(removeDoseLabel("logged")).toBe("Remove dose logged earlier");
  });
});
