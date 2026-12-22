import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { VoiceAction } from "@/lib/voice";
import { DECIMAL_HINT } from "@/lib/utils";
import { INVALID_DECIMAL_FORMS, VALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { VoiceReviewCard } from "./VoiceReviewCard";
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { country: "GB", unit_system: "metric" } }) }));
vi.mock("@/lib/api", () => ({ sessionEpoch: () => 1, api: { listMeasurements: vi.fn(async () => []), getMeasurementsSummary: vi.fn(async () => []) } }));
afterEach(cleanup);
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-19T08:05:00Z"));
});

const action = (kind: VoiceAction["kind"]): VoiceAction => ({ kind, member_id: "m1", member_name: "Alex",
  confidence: 0.9, summary: "", candidates: [], journal_tags: [], food_items: [],
  metric_type: kind === "water" ? "other" : "blood_glucose", value: 6.2,
  custom_metric: kind === "water" ? "hydration" : null, unit: kind === "water" ? "ml" : "mmol/L",
  dose_name: "Synthetic dose", activity_type: "walking", duration_min: 30,
  ...(kind === "food" ? { food_items: [{ name: "Synthetic food", raw_text: "Synthetic food", quantity: 1, serving_unit: "serving", nutrients: { calories: 100 }, confidence: 1 }] } : {}),
});
function mount(kind: VoiceAction["kind"]) {
  const a = action(kind), confirm = vi.fn();
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <VoiceReviewCard intent={{ ...a, actions: [a], tier: "grammar", transcript: "synthetic" }} familyId="f1" members={[]}
      applying={false} onConfirm={confirm} onRetry={() => {}} onReread={() => {}} />
  </QueryClientProvider>);
  return confirm;
}
// DECIMAL_FORM_CASE D05.value
// DECIMAL_FORM_CASE D05.value2
// DECIMAL_FORM_CASE D05.water
// DECIMAL_FORM_CASE D05.doseAmount
// DECIMAL_FORM_CASE D05.quantity
// DECIMAL_FORM_CASE D05.kcal
// DECIMAL_FORM_CASE D05.distance
const fields = [
  ["measurement", "Blood glucose", "value"], ["water", "Amount (ml)", "value"],
  ["dose", "Amount", "dose_amount"], ["food", "Qty", "quantity"], ["food", "kcal", "calories"],
  ["exercise", "Distance (km)", "distance_m"],
] as const;
describe.each(fields)("voice %s %s", (kind, label, key) => {
  it.each(VALID_DECIMAL_FORMS)("commaAndDotReachTheRealSave %s", (raw, expected) => {
    const confirm = mount(kind), field = screen.getByLabelText(label);
    fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
    expect(field).toHaveProperty("value", raw);
    fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
    const anyway = screen.queryByRole("button", { name: "Save anyway" }); if (anyway) fireEvent.click(anyway);
    expect(confirm).toHaveBeenCalledTimes(1);
    const body = confirm.mock.calls[0][0][0];
    const value = key === "quantity" ? body.food_items[0].quantity : key === "calories" ? body.food_items[0].nutrients.calories : body[key];
    expect(value).toBe(key === "distance_m" ? expected * 1000 : expected);
  });
  it.each(INVALID_DECIMAL_FORMS)("malformedNonblankBlocksTheRealSave %s", raw => {
    const confirm = mount(kind), field = screen.getByLabelText(label);
    fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
    expect(field).toHaveProperty("value", raw);
    fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
    expect(confirm).not.toHaveBeenCalled();
    expect(field.getAttribute("aria-invalid")).toBe("true");
    fireEvent.change(field, { target: { value: "6,2" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
    expect(confirm).toHaveBeenCalledTimes(1);
  });
});

it("paired voice corrections save both decimal values after the existing swap confirmation", () => {
  const a = { ...action("measurement"), metric_type: "blood_pressure" as const, value: 80.5, value2: 120.5, unit: "mmHg" };
  const confirm = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}><VoiceReviewCard intent={{ ...a, actions: [a], tier: "grammar", transcript: "synthetic" }}
    familyId="f1" members={[]} applying={false} onConfirm={confirm} onRetry={() => {}} onReread={() => {}} /></QueryClientProvider>);
  fireEvent.change(screen.getByLabelText("Systolic"), { target: { value: "80,5" } });
  fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "120,5" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm & save" })); expect(confirm).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Save anyway" }));
  expect(confirm.mock.calls[0][0][0]).toMatchObject({ value: 80.5, value2: 120.5, unit: "mmHg" });
});

it("unchecked malformed rows do not block selected valid rows", () => {
  const a = action("water"), bad = action("dose"), confirm = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}><VoiceReviewCard intent={{ ...a, actions: [a, bad], tier: "grammar", transcript: "synthetic" }}
    familyId="f1" members={[]} applying={false} onConfirm={confirm} onRetry={() => {}} onReread={() => {}} /></QueryClientProvider>);
  fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "1e3" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm & save" })); expect(confirm).not.toHaveBeenCalled();
  fireEvent.click(screen.getAllByRole("checkbox")[1]);
  fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
  expect(confirm.mock.calls[0][0]).toEqual([expect.objectContaining({ kind: "water", value: 6.2 })]);
});

it.each(["1e3", "1,234,567"])("shows a malformed dose amount message once: %s", raw => {
  const confirm = mount("dose"), field = screen.getByLabelText("Amount");
  fireEvent.change(field, { target: { value: raw } });
  expect(screen.getAllByText(DECIMAL_HINT)).toHaveLength(1);
  expect(field.getAttribute("aria-invalid")).toBe("true");
  const descriptions = (field.getAttribute("aria-describedby") ?? "").split(/\s+/).filter(Boolean);
  expect(descriptions.map(id => document.getElementById(id)?.textContent)).toEqual([DECIMAL_HINT]);
  fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
  expect(confirm).not.toHaveBeenCalled();
  fireEvent.change(field, { target: { value: "2,5" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
  expect(confirm.mock.calls[0][0][0]).toMatchObject({ dose_amount: 2.5 });
});

it.each(["0", "-2,5"])("refuses a dose amount of zero or less, and saves a blank one: %s", raw => {
  const confirm = mount("dose"), field = screen.getByLabelText("Amount");
  fireEvent.change(field, { target: { value: raw } });
  expect(screen.getAllByText("Enter a positive amount.")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
  expect(confirm).not.toHaveBeenCalled();
  fireEvent.change(field, { target: { value: "" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
  expect(confirm.mock.calls[0][0][0]).toMatchObject({ dose_amount: null });
});

it("prefillRoundTripsWithoutExponent for a large distance", () => {
  const a = { ...action("exercise"), distance_m: 1e25 }, confirm = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}><VoiceReviewCard intent={{ ...a, actions: [a], tier: "grammar", transcript: "synthetic" }}
    familyId="f1" members={[]} applying={false} onConfirm={confirm} onRetry={() => {}} onReread={() => {}} /></QueryClientProvider>);
  expect(screen.getByLabelText("Distance (km)")).toHaveProperty("value", "10000000000000000000000");
  fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
  expect(confirm.mock.calls[0][0][0]).toMatchObject({ distance_m: 1e25 });
});

afterEach(() => vi.useRealTimers());

it("correcting malformed quantity preserves the last valid nutrient basis", () => {
  const confirm = mount("food"), field = screen.getByLabelText("Qty");
  fireEvent.change(field, { target: { value: "1e3" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm & save" })); expect(confirm).not.toHaveBeenCalled();
  fireEvent.change(field, { target: { value: "2,5" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
  expect(confirm.mock.calls[0][0][0].food_items[0]).toMatchObject({ quantity: 2.5, nutrients: { calories: 250 } });
});

// DECIMAL_FORM_CASE D26.voiceHours
// DECIMAL_FORM_CASE D26.voiceMinutes
it.each(["Hours", "Minutes"])("voice sleep %s keeps raw decimals through the real save", label => {
  const confirm = mount("sleep");
  fireEvent.change(screen.getByLabelText("Hours"),{target:{value:"0"}});
  fireEvent.change(screen.getByLabelText("Minutes"),{target:{value:"0"}});
  for (const raw of INVALID_DECIMAL_FORMS) {
    fireEvent.change(screen.getByLabelText(label),{target:{value:raw}});
    expect(screen.getByLabelText(label)).toHaveProperty("value",raw);
    fireEvent.click(screen.getByRole("button",{name:"Confirm & save"})); expect(confirm).not.toHaveBeenCalled();
  }
  fireEvent.change(screen.getByLabelText(label),{target:{value:"6,2"}});
  fireEvent.click(screen.getByRole("button",{name:"Confirm & save"}));
  expect(confirm.mock.calls[0][0][0].duration_min).toBe(label === "Hours" ? 372 : 6);
});

// The spoken value against the delivered server policy (CaptureRangeContext); the
// comparison is informational and never holds Confirm.
it("compares a spoken reading with the delivered target and still confirms at once", async () => {
  const { api } = await import("@/lib/api");
  const { resolvedBand, summaryResponseFor } = await import("@/test/measurementSummaryFixtures");
  vi.mocked(api.getMeasurementsSummary).mockImplementation(async (_family, opts) => {
    const url = new URL("http://test/measurements/summary");
    for (const [k, v] of Object.entries(opts ?? {})) if (v != null) url.searchParams.set(k, String(v));
    return summaryResponseFor(url, { blood_glucose: resolvedBand("mmol/L", { low: 3.9, high: 10 }, "Condition-based target") });
  });
  const confirm = mount("measurement");
  fireEvent.click(screen.getByRole("button", { name: "Confirm & save" }));
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(await screen.findByText("Within your range")).toBeTruthy();
  expect(screen.getByText("Condition-based target 3.9–10 mmol/L")).toBeTruthy();
});
