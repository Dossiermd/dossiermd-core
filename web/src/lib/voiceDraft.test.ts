import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { VoiceReviewCard } from "@/components/VoiceReviewCard";
import type { VoiceApplyRequest } from "./voice";
import { DECIMAL_HINT } from "./utils";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { unit_system: "metric" } }) }));
afterEach(cleanup);
import type { VoiceAction } from "./voice";
import {
  draftFromAction,
  draftProblems,
  draftToApply,
  personLocked,
  rescaleFoodItem,
  selectSupplement,
  spokenCountNote,
  draftToAction,
  switchKind,
} from "./voiceDraft";

const base: VoiceAction = {
  kind: "unknown",
  confidence: 0.9,
  summary: "",
  member_id: "m1",
  member_name: "Alice",
  candidates: [],
  journal_tags: [],
  food_items: [],
};
const a = (over: Partial<VoiceAction>): VoiceAction => ({ ...base, ...over });
const NOW = Date.parse("2026-09-28T12:00:00Z");
const TODAY = "2026-09-28";
const toIso = (d: string, t: string) => new Date(`${d}T${t}:00Z`).toISOString();
const opts = { tz: "Europe/London", system: "metric" as const, nowMs: NOW, toIso, todayIso: TODAY };
const blankWhen = { date: "", time: "" };

// ↔ Android VoiceCardTest.kt ↔ iOS VoiceCardTests.swift: measurement entry vectors.
describe("voice measurement entry", () => {
  it.each([
    ["blood_glucose", "6,2", "", "mmol/L", null, 6.2],
    ["blood_glucose", "1.234,5", "", "mmol/L", DECIMAL_HINT, null],
    ["blood_glucose", "6e0", "", "mmol/L", DECIMAL_HINT, null],
    ["blood_glucose", "6,2", "", "cups", "Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.", 6.2],
    ["blood_glucose", "1081.0920001", "", "mg/dL", "Enter Blood glucose between 5.40546 and 1081.092 mg/dL.", 1081.0920001],
    ["blood_pressure", "120,5", "80,5", "mmHg", null, 120.5],
    ["blood_pressure", "120", "1.234,5", "mmHg", DECIMAL_HINT, 120],
    ["blood_glucose", "6,2", "", "", null, 6.2],
    ["blood_glucose", "90,091", "", "MG/DL", null, 90.091],
    ["inr", "1,2", "", "", null, 1.2],
    ["temperature", "41,5", "", "°C", null, 41.5],
  ] as const)("%s %s %s %s", (metric, value, value2, unit, problem, numeric) => {
    const d = { ...draftFromAction(a({ kind: "measurement", metric_type: metric }), 0, blankWhen, "metric"), value, value2, unit };
    expect(draftProblems(d, NOW, toIso, TODAY)).toEqual(problem ? [problem] : []);
    expect(draftToApply(d, opts).value).toBe(numeric);
    if (metric === "blood_pressure" && !problem) expect(draftToApply(d, opts).value2).toBe(80.5);
  });
  function mount(metric: "blood_glucose" | "temperature" = "blood_glucose", unit = "mmol/L") {
    const action = a({ kind: "measurement", metric_type: metric, value: 6.2, unit });
    const saved = vi.fn();
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(createElement(QueryClientProvider, { client: qc }, createElement(VoiceReviewCard, {
      intent: { ...action, tier: "grammar", transcript: "reading", actions: [action] },
      familyId: "f1", members: [], applying: false,
      onConfirm: saved, onRetry: () => {}, onReread: () => {},
    })));
    return saved;
  }
  it("keeps comma text visible and confirms 6.2 through DecimalInput", () => {
    const saved = mount();
    const field = screen.getByLabelText("Blood glucose");
    fireEvent.change(field, { target: { value: "6,2" } });
    expect(field).toHaveProperty("value", "6,2");
    expect(field.getAttribute("type")).toBe("text");
    fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
    expect(saved.mock.calls[0][0][0]).toMatchObject({ value: 6.2, unit: "mmol/L" });
  });
  it("refuses hard bounds before apply and retains the draft", () => {
    const saved = mount("blood_glucose", "mg/dL");
    fireEvent.change(screen.getByLabelText("Blood glucose"), { target: { value: "1081.0920001" } });
    expect(screen.getByText("Enter Blood glucose between 5.40546 and 1081.092 mg/dL.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
    expect(saved).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Blood glucose")).toHaveProperty("value", "1081.0920001");
  });
  it("retains an unsupported unit visibly until corrected to a registry choice", () => {
    const saved = mount("blood_glucose", "cups");
    const picker = screen.getByRole("combobox", { name: "Unit" }) as HTMLSelectElement;
    expect([...picker.options].map((o) => [o.value, o.disabled])).toEqual([["cups", true], ["mmol/L", false], ["mg/dL", false]]);
    expect(screen.getByText("Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
    expect(saved).not.toHaveBeenCalled();
    fireEvent.change(picker, { target: { value: "mmol/L" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
    expect(saved.mock.calls[0][0][0]).toMatchObject({ value: 6.2, unit: "mmol/L" });
  });
  it("keeps the typed spelling in the exact voice confirmation", () => {
    const saved = mount("temperature", "°C");
    fireEvent.change(screen.getByLabelText("Temperature"), { target: { value: "41,5" } });
    expect(screen.getByText("41,5 °C is outside the usual entry range of 35–40 °C. Check the value and unit before saving.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
    expect(saved).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Save anyway" }));
    expect(saved.mock.calls[0][0][0]).toMatchObject({ value: 41.5 });
  });
});

describe("draftFromAction", () => {
  it("ticks loggable actions and leaves unknown ones out", () => {
    expect(draftFromAction(a({ kind: "water", value: 250 }), 0, blankWhen, "metric").include).toBe(true);
    expect(draftFromAction(a({ kind: "unknown" }), 1, blankWhen, "metric").include).toBe(false);
  });

  it("splits sleep minutes and converts distance to the user's system", () => {
    const s = draftFromAction(a({ kind: "sleep", duration_min: 450 }), 0, blankWhen, "metric");
    expect([s.hours, s.minutes]).toEqual(["7", "30"]);
    const e = draftFromAction(a({ kind: "exercise", distance_m: 1609.344 }), 0, blankWhen, "imperial");
    expect(e.distance).toBe("1");
  });
});

describe("switchKind", () => {
  it("keeps person and time, blanks the kind-specific fields", () => {
    const d = { ...draftFromAction(a({ kind: "supplement", supplement_id: "s1", supplement_name: "D3" }), 0, { date: "2026-09-27", time: "08:00" }, "metric"), memberId: "m2" };
    const w = switchKind(d, "water");
    expect(w.kind).toBe("water");
    expect([w.memberId, w.date, w.time]).toEqual(["m2", "2026-09-27", "08:00"]);
    expect(w.supplementId).toBeNull();
    expect([w.metric, w.customName, w.unit, w.value]).toEqual(["other", "hydration", "ml", ""]);
  });
});

describe("personLocked", () => {
  it("locks only a regimen-bound supplement", () => {
    expect(personLocked(draftFromAction(a({ kind: "supplement", supplement_id: "s1" }), 0, blankWhen, "metric"))).toBe(true);
    expect(personLocked(draftFromAction(a({ kind: "supplement", supplement_name: "New" }), 0, blankWhen, "metric"))).toBe(false);
    expect(personLocked(draftFromAction(a({ kind: "water", value: 1 }), 0, blankWhen, "metric"))).toBe(false);
  });
});

describe("draftProblems", () => {
  it("needs the fields each kind writes", () => {
    const m = draftFromAction(a({ kind: "measurement", metric_type: "blood_pressure", value: 120 }), 0, blankWhen, "metric");
    expect(draftProblems(m, NOW, toIso, TODAY)).toEqual(["Enter the diastolic value."]);
    const j = draftFromAction(a({ kind: "journal" }), 0, blankWhen, "metric");
    expect(draftProblems(j, NOW, toIso, TODAY)).toEqual(["Pick a mood or write a note."]);
    const e = draftFromAction(a({ kind: "exercise", activity_type: "yoga" }), 0, blankWhen, "metric");
    expect(draftProblems(e, NOW, toIso, TODAY)).toEqual(["Enter a duration or a distance."]);
  });

  it("blocks a food line that wasn't found", () => {
    const f = draftFromAction(
      a({ kind: "food", food_items: [{ name: "Zorblax", raw_text: "zorblax", quantity: 1, nutrients: null }] }),
      0,
      blankWhen,
      "metric",
    );
    expect(draftProblems(f, NOW, toIso, TODAY)).toContain(
      "Remove the foods that weren't found, or add them from the food diary.",
    );
  });

  it("validates water with the parser the apply body uses", () => {
    const w = draftFromAction(a({ kind: "water", value: 250 }), 0, blankWhen, "metric");
    // "1e3" used to pass validation and then serialise as value: null, failing the whole batch.
    expect(draftProblems({ ...w, value: "1e3" }, NOW, toIso, TODAY)).toEqual(["Enter how much water."]);
    expect(draftProblems({ ...w, value: "250,5" }, NOW, toIso, TODAY)).toEqual([]);
    expect(draftToApply({ ...w, value: "250,5" }, opts).value).toBe(250.5);
  });

  it("needs a dose amount above zero, or none", () => {
    const d = draftFromAction(a({ kind: "dose", dose_name: "Ibuprofen", dose_amount: 0 }), 0, blankWhen, "metric");
    expect(draftProblems(d, NOW, toIso, TODAY)).toEqual(["Enter a positive amount."]);
    expect(draftProblems({ ...d, doseAmount: "-1" }, NOW, toIso, TODAY)).toEqual(["Enter a positive amount."]);
    expect(draftProblems({ ...d, doseAmount: "0,5" }, NOW, toIso, TODAY)).toEqual([]);
    expect(draftProblems({ ...d, doseAmount: " " }, NOW, toIso, TODAY)).toEqual([]);
    expect(draftToApply({ ...d, doseAmount: " " }, opts).dose_amount).toBeNull();
  });

  it("an unticked row never blocks", () => {
    const d = { ...draftFromAction(a({ kind: "journal" }), 0, blankWhen, "metric"), include: false };
    expect(draftProblems(d, NOW, toIso, TODAY)).toEqual([]);
  });

  it("blocks a future time", () => {
    const d = draftFromAction(a({ kind: "water", value: 250 }), 0, { date: TODAY, time: "13:00" }, "metric");
    expect(draftProblems(d, NOW, toIso, TODAY)).toEqual(["That time is in the future."]);
  });
});

describe("draftToApply", () => {
  it("sends occurred_at only when a time was set, and always the zone", () => {
    const now = draftToApply(draftFromAction(a({ kind: "water", value: 250 }), 0, blankWhen, "metric"), opts);
    expect(now).toEqual({
      kind: "water",
      member_id: "m1",
      tz: "Europe/London",
      metric_type: "other",
      custom_metric: "hydration",
      value: 250,
      value2: null,
      unit: "ml",
    });
    const then = draftToApply(
      draftFromAction(a({ kind: "water", value: 250 }), 0, { date: "2026-09-27", time: "08:00" }, "metric"),
      opts,
    );
    expect(then.occurred_at).toBe("2026-09-27T08:00:00.000Z");
  });

  it("sends a new supplement by name, an existing one by id only", () => {
    const fresh = draftToApply(
      draftFromAction(a({ kind: "supplement", supplement_name: " Ashwagandha " }), 0, blankWhen, "metric"),
      opts,
    );
    expect(fresh).toMatchObject({ supplement_id: null, supplement_name: "Ashwagandha" });
    const known = draftToApply(
      draftFromAction(a({ kind: "supplement", supplement_id: "s1", supplement_name: "D3" }), 0, blankWhen, "metric"),
      opts,
    );
    expect(known).toMatchObject({ supplement_id: "s1", supplement_name: null });
  });

  it("converts exercise distance to metres and keeps the kcal edit", () => {
    const ex = draftToApply(
      { ...draftFromAction(a({ kind: "exercise", activity_type: "running" }), 0, blankWhen, "imperial"), distance: "3", durationMin: "30" },
      { ...opts, system: "imperial" },
    );
    expect(ex).toMatchObject({ activity_type: "running", duration_min: 30, distance_m: 4828.032 });

    const food = draftFromAction(
      a({ kind: "food", meal: "lunch", food_items: [{ name: "Soup", raw_text: "soup", quantity: 1, nutrients: { calories: 200, protein: 8 } }] }),
      0,
      blankWhen,
      "metric",
    );
    food.items[0] = { ...food.items[0], kcal: "250" };
    const body = draftToApply(food, opts);
    expect(body.meal).toBe("lunch");
    expect(body.food_items?.[0].nutrients).toEqual({ calories: 250, protein: 8 });
  });

  it("sends sleep as minutes + night, never occurred_at", () => {
    const s = draftToApply(
      { ...draftFromAction(a({ kind: "sleep", duration_min: 420 }), 0, blankWhen, "metric"), nightOf: "2026-09-27" },
      opts,
    );
    expect(s).toEqual({ kind: "sleep", member_id: "m1", tz: "Europe/London", duration_min: 420, night_of: "2026-09-27" });
  });
});

describe("rescaleFoodItem", () => {
  // ↔ Android VoiceCardTest.kt ↔ iOS VoiceCardTests.swift.
  it.each(["1e3", "", "0"])("retains the nutrient basis through an unusable quantity: %s", raw => {
    const item = { key: "f0", name: "Rice", quantity: "1", servingUnit: "cup", kcal: "100",
      nutrients: { calories: 100, protein_g: 10, fat_g: null }, confidence: null };
    const invalid = rescaleFoodItem(item, raw);
    expect(invalid.quantity).toBe(raw);
    expect(invalid.nutrients).toEqual(item.nutrients);
    const corrected = rescaleFoodItem(invalid, "2,5");
    expect(corrected.nutrients).toEqual({ calories: 250, protein_g: 25, fat_g: null });
    expect(corrected.kcal).toBe("250");
    expect(rescaleFoodItem(corrected, "3").nutrients).toEqual({ calories: 300, protein_g: 30, fat_g: null });
  });
  it("scales nutrients and kcal with the quantity", () => {
    const item = { key: "f0", name: "Rice", quantity: "1", servingUnit: "cup", kcal: "200", nutrients: { calories: 200, fat: null }, confidence: null };
    const r = rescaleFoodItem(item, "2");
    expect(r.nutrients).toEqual({ calories: 400, fat: null });
    expect(r.kcal).toBe("400");
    // A blank quantity mid-edit leaves the numbers alone.
    expect(rescaleFoodItem(item, "").nutrients).toEqual(item.nutrients);
  });
});

// ↔ Android VoiceCardTest.kt ↔ iOS VoiceCardTests.swift
describe("partial doses", () => {
  const partial = a({
    kind: "supplement", supplement_id: "a", intake_dose: "1000 IU (half dose)",
    candidates: [
      { supplement_id: "a", name: "Vitamin D3", intake_dose: "1000 IU (half dose)" },
      { supplement_id: "b", name: "Vitamin D2", intake_dose: "500 IU (half dose)" },
      { supplement_id: "c", name: "Fish Oil" },
    ],
  });
  const row = () => draftFromAction(partial, 0, blankWhen, "metric");

  it("prefills the dose from the action", () => {
    expect(row().dose).toBe("1000 IU (half dose)");
  });
  it("switching candidate replaces even a manual edit with that item's dose", () => {
    const d = selectSupplement({ ...row(), dose: "750 IU" }, "b");
    expect(d.supplementId).toBe("b");
    expect(d.dose).toBe("500 IU (half dose)");
    expect(selectSupplement(d, "c").dose).toBe("");
  });
  it("a manual edit is sent as typed; blank is omitted", () => {
    const d = { ...row(), dose: " 750 IU " };
    expect(draftToApply(d, opts).intake_dose).toBe("750 IU");
    expect(draftToAction(d, "Alex", "metric").intake_dose).toBe("750 IU");
    expect("intake_dose" in draftToApply({ ...d, dose: "  " }, opts)).toBe(false);
  });
  it("no dose text means a blank field and nothing sent", () => {
    const d = draftFromAction(a({ kind: "supplement", supplement_id: "a" }), 0, blankWhen, "metric");
    expect(d.dose).toBe("");
    expect("intake_dose" in draftToApply(d, opts)).toBe(false);
  });
  it("count note copy", () => {
    expect(spokenCountNote(2)).toBe("You said two — this logs one dose. Log it again if you took both.");
    expect(spokenCountNote(3)).toBe("You said three — this logs one dose. Log it again for each one you took.");
    expect(spokenCountNote(4)).toBe("You said 4 — this logs one dose. Log it again for each one you took.");
    expect(spokenCountNote(1)).toBeNull();
    expect(spokenCountNote(null)).toBeNull();
    expect(spokenCountNote(undefined)).toBeNull();
  });
  it("a type switch clears the dose and non-supplements never send it", () => {
    const d = switchKind(row(), "water");
    expect(d.dose).toBe("");
    expect("intake_dose" in draftToApply({ ...d, dose: "half dose" }, opts)).toBe(false);
  });
});

describe("partial dose card", () => {
  const partial = a({
    kind: "supplement", member_name: "Alex", supplement_id: "a", supplement_name: "Vitamin D3",
    intake_dose: "1000 IU (half dose)", spoken_count: 2,
    candidates: [
      { supplement_id: "a", name: "Vitamin D3", intake_dose: "1000 IU (half dose)" },
      { supplement_id: "b", name: "Vitamin D2", intake_dose: "500 IU (half dose)" },
    ],
  });
  function mount(applying = false) {
    const saved: VoiceApplyRequest[][] = [];
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(["measurement-bounds"], []);
    render(createElement(QueryClientProvider, { client: qc }, createElement(VoiceReviewCard, {
      intent: { ...partial, tier: "grammar", transcript: "took half my vitamin D", actions: [partial] },
      familyId: "f1", members: [], applying,
      onConfirm: (bodies) => { saved.push(bodies); }, onRetry: () => {}, onReread: () => {},
    })));
    return saved;
  }
  it("shows the dose, count note and current headline; confirms the edited dose", () => {
    const saved = mount();
    const dose = screen.getByRole("textbox", { name: "Dose" }) as HTMLInputElement;
    expect(dose.value).toBe("1000 IU (half dose)");
    expect(dose.getAttribute("placeholder")).toBe("Usual dose");
    expect(screen.getByText("You said two — this logs one dose. Log it again if you took both.")).not.toBeNull();
    expect(screen.getByText("Log Vitamin D3 · 1000 IU (half dose) for Alex")).not.toBeNull();
    fireEvent.change(dose, { target: { value: "750 IU" } });
    fireEvent.change(screen.getByRole("combobox", { name: "Which one?" }), { target: { value: "b" } });
    expect(dose.value).toBe("500 IU (half dose)");
    expect(screen.getByText("Log Vitamin D2 · 500 IU (half dose) for Alex")).not.toBeNull();
    fireEvent.change(dose, { target: { value: " 750 IU " } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
    expect(saved[0][0]).toMatchObject({ supplement_id: "b", intake_dose: "750 IU" });
  });
  it("disables dose and candidate edits while saving", () => {
    mount(true);
    expect(screen.getByRole("textbox", { name: "Dose" }).matches(":disabled")).toBe(true);
    expect(screen.getByRole("combobox", { name: "Which one?" }).matches(":disabled")).toBe(true);
  });
});
