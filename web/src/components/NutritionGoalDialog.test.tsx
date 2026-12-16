import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MICRONUTRIENT_KEYS, SECONDARY_MACRO_KEYS, NUTRIENT_LABELS, waterFromDisplay, waterToDisplay, waterUnit } from "@/lib/nutrition";
import type { NutritionGoal, NutritionUnits } from "@/lib/types";
import { DECIMAL_HINT, formatDecimalInput } from "@/lib/utils";
import { INVALID_DECIMAL_FORMS, VALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { NutritionGoalDialog } from "./NutritionGoalDialog";

const save = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ ApiError: class extends Error {}, api: { setNutritionGoal: save } }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { country: "GB" } }) }));
const keys = [...SECONDARY_MACRO_KEYS, ...MICRONUTRIENT_KEYS];
const saved = vi.fn();
async function open(tab: "macros" | "micros" = "micros", units: NutritionUnits = "metric", targets: Record<string, number> = {}) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const goal = { calorie_target: 2000, protein_g: 100, carbs_g: 250, fat_g: 67, water_target_ml: 2000, nutrient_targets: targets, dri_preset: "us" } as NutritionGoal;
  render(<QueryClientProvider client={client}><NutritionGoalDialog familyId="family-1" memberId="person-1" goal={goal} defaultTab={tab} units={units} onSaved={saved} /></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Targets" }));
}
function field(label: string) { return screen.getByLabelText(label) as HTMLInputElement; }
function enter(label: string, raw: string) {
  fireEvent.change(field(label), { target: { value: raw } }); fireEvent.blur(field(label));
  expect(field(label).value).toBe(raw);
}
function submit() { fireEvent.click(screen.getByRole("button", { name: "Save targets" })); }
beforeEach(() => { save.mockReset().mockResolvedValue({}); saved.mockClear(); vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-19T08:05:00Z")); });
afterEach(() => { cleanup(); vi.useRealTimers(); });

it("decimal target cases cover every non-primary nutrient", () => {
  expect(new Set(keys)).toEqual(new Set(Object.keys(NUTRIENT_LABELS).filter((key) => !["calories", "protein_g", "carbs_g", "fat_g"].includes(key))));
});

// DECIMAL_FORM_CASE D14.nutrientTargets
describe("nutrient overrides", () => {
  it.each(keys)("commaAndDotReachTheRealSave: %s", async (key) => {
    for (const [raw, expected] of VALID_DECIMAL_FORMS) {
      await open(); enter(`${NUTRIENT_LABELS[key]} target`, raw);
      expect(document.getElementById(field(`${NUTRIENT_LABELS[key]} target`).getAttribute("aria-describedby")!)?.textContent).toBe(DECIMAL_HINT);
      submit(); await waitFor(() => expect(save).toHaveBeenCalledOnce());
      expect(save.mock.calls[0]).toEqual(["family-1", "person-1", expect.objectContaining({ nutrient_targets: { [key]: expected }, calorie_target: 2000 })]);
      expect(saved).toHaveBeenCalledOnce(); cleanup(); save.mockClear(); saved.mockClear();
    }
  });
  it.each(keys)("malformedNonblankBlocksTheRealSave, including a hidden tab: %s", async (key) => {
    await open();
    for (const raw of [...INVALID_DECIMAL_FORMS, "-1"]) {
      enter(`${NUTRIENT_LABELS[key]} target`, raw); expect(field(`${NUTRIENT_LABELS[key]} target`).getAttribute("aria-invalid")).toBe("true");
      submit(); expect(save).not.toHaveBeenCalled(); expect(saved).not.toHaveBeenCalled();
    }
    await userEvent.setup().click(screen.getByRole("tab", { name: "Calories & macros" }));
    submit(); expect(save).not.toHaveBeenCalled();
    await userEvent.setup().click(screen.getByRole("tab", { name: "Micronutrients" }));
    enter(`${NUTRIENT_LABELS[key]} target`, "6,2"); submit(); await waitFor(() => expect(save).toHaveBeenCalledOnce());
  });
  it.each([0, -0, 0.0001, 1e-7, 6.2, 1e20])("prefillRoundTripsWithoutExponent: %s", async (number) => {
    const targets = Object.fromEntries(keys.map((key) => [key, number])); await open("micros", "metric", targets);
    for (const key of keys) expect(field(`${NUTRIENT_LABELS[key]} target`).value).toBe(formatDecimalInput(number));
    submit(); await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][2].nutrient_targets).toEqual(targets);
  });
  it.each(keys)("blankKeepsExistingMeaning: removes only %s", async (key) => {
    const targets = Object.fromEntries(keys.map((k) => [k, 6.2])); await open("micros", "metric", targets);
    enter(`${NUTRIENT_LABELS[key]} target`, ""); submit(); await waitFor(() => expect(save).toHaveBeenCalledOnce());
    delete targets[key]; expect(save.mock.calls[0][2].nutrient_targets).toEqual(targets);
  });
  it("keeps a focused override mounted between keystrokes", async () => {
    await open(); const input = field("Iron target"); act(() => input.focus());
    fireEvent.change(input, { target: { value: "6," } });
    expect(field("Iron target")).toBe(input); expect(document.activeElement).toBe(input);
    fireEvent.change(input, { target: { value: "6,2" } }); expect(input.value).toBe("6,2");
  });
});

// DECIMAL_FORM_CASE D14.water
describe.each(["metric", "imperial"] as const)("water target %s", (units) => {
  it.each(VALID_DECIMAL_FORMS)("commaAndDotReachTheRealSave: %s", async (raw, expected) => {
    await open("macros", units); const label = `Water target (${waterUnit(units)})`;
    expect(field(label).value).toBe(formatDecimalInput(waterToDisplay(2000, units)));
    enter(label, raw); submit(); await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][2].water_target_ml).toBe(waterFromDisplay(expected, units));
    expect(Number.isInteger(save.mock.calls[0][2].water_target_ml)).toBe(true);
  });
  it("malformedNonblankBlocksTheRealSave and blankKeepsExistingMeaning", async () => {
    await open("macros", units);
    for (const raw of [...INVALID_DECIMAL_FORMS, "-1"]) {
      enter(`Water target (${waterUnit(units)})`, raw); submit(); expect(save).not.toHaveBeenCalled();
    }
    enter(`Water target (${waterUnit(units)})`, ""); submit(); await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][2].water_target_ml).toBe(0);
  });
});

// Twins: Android DecimalNutritionFormsTest.kt ↔ iOS DecimalNutritionFormsTests.swift.
it.each(["Calorie target (kcal)", "Protein (g)", "Carbs (g)", "Fat (g)"])("integer target excludes fractions with an accessible error: %s", async (label) => {
  await open("macros"); expect(field(label).type).toBe("number");
  enter(label, "6.2"); submit(); expect(save).not.toHaveBeenCalled();
  expect(field(label).getAttribute("aria-invalid")).toBe("true");
  expect(document.getElementById(field(label).getAttribute("aria-describedby")!)).toBe(screen.getByRole("alert"));
  expect(screen.getByRole("alert").textContent).toBe("Enter a whole number, zero or greater.");
  enter(label, "-1"); submit(); expect(save).not.toHaveBeenCalled();
  for (const raw of ["", "6"]) {
    enter(label, raw);
    expect(field(label).getAttribute("aria-invalid")).toBe("false");
    expect(field(label).hasAttribute("aria-describedby")).toBe(false);
    expect(screen.queryByRole("alert")).toBeNull();
    expect((screen.getByRole("button", { name: "Save targets" }) as HTMLButtonElement).disabled).toBe(false);
  }
  submit(); await waitFor(() => expect(save).toHaveBeenCalledOnce());
});
