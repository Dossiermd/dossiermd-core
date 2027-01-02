import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { BodyComposition } from "@/components/BodyComposition";
import { api } from "@/lib/api";
import { addDaysIso, setUserTimeZone, today } from "@/lib/utils";
import type { Measurement, Member } from "@/lib/types";
import { EpisodesPage } from "@/pages/EpisodesPage";
import { ExercisePage } from "@/pages/ExercisePage";
import { GrowthPage } from "@/pages/GrowthPage";
import { NutritionTrendsPage } from "@/pages/NutritionTrendsPage";
import { historyPageOf } from "@/lib/historyPage";

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", role: "owner" } }),
}));
// Partial: the regimen display reads the real AuthContext (null outside a provider).
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: { id: "u1", is_demo: false } }),
}));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m1" }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true }) }));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api,
    listMembers: vi.fn(), listMeasurements: vi.fn(), listWorkouts: vi.fn(),
    searchExerciseCatalog: vi.fn(), getWorkoutGoal: vi.fn(), listRoutines: vi.fn(),
    listConnections: vi.fn(), listPlans: vi.fn(), listEvents: vi.fn(),
    listEpisodes: vi.fn(), listSleep: vi.fn(), listFoodEntries: vi.fn(),
    getNutritionGoal: vi.fn(), unitUsage: vi.fn(),
  } };
});

const member = {
  id: "m1", user_id: "u1", is_self: true, display_name: "Jane", sex: "female",
  birth_date: "2024-10-01", birth_year: 2024,
} as Member;
const reading = (over: Partial<Measurement>): Measurement => ({
  id: "r", member_id: "m1", metric_type: "weight", measured_at: "2026-10-15T12:00:00Z",
  value: 70, value2: null, unit: "kg", notes: null, source: "device", source_id: null,
  source_label: null, custom_metric: null, canonical_value: 70, canonical_value2: null,
  canonical_unit: "kg", canonical_status: "ready", canonical_version: 1, ...over,
});
const custom = (name: string, unit: string, value: number, measured_at: string) => reading({
  metric_type: "other", custom_metric: name, unit, value, measured_at,
  canonical_value: null, canonical_unit: null, canonical_status: "custom",
});
function mount(element: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={client}><MemoryRouter>{element}</MemoryRouter></QueryClientProvider>,
  );
}
beforeEach(() => {
  vi.clearAllMocks();
  // These canonical-consumer fixtures share one calendar with the pages. Freeze only
  // Date so query timers still run, including near local/UTC day and week boundaries.
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  setUserTimeZone("UTC");
  vi.mocked(api.listMembers).mockResolvedValue([member]);
  for (const name of [
    "listMeasurements", "listWorkouts", "searchExerciseCatalog", "listRoutines",
    "listConnections", "listPlans", "listEvents", "listEpisodes", "listSleep", "listFoodEntries",
  ] as const) vi.mocked(api[name]).mockResolvedValue([] as never);
  vi.mocked(api.getNutritionGoal).mockResolvedValue(null as never);
  vi.mocked(api.unitUsage).mockResolvedValue({ nutrition_units: "metric" } as never);
  vi.mocked(api.getWorkoutGoal).mockResolvedValue({ max_hr_override: 100 } as never);
});
afterEach(() => { cleanup(); setUserTimeZone(null); vi.useRealTimers(); vi.restoreAllMocks(); });

it("body_growth_and_weight_goal_use_canonical_inputs: ratios and excluded newest readings", () => {
  const rows = [
    reading({}),
    reading({ metric_type: "height", value: 175, unit: "cm", canonical_value: 175, canonical_unit: "cm" }),
    reading({ metric_type: "waist", value: 80, unit: "cm", canonical_value: 80, canonical_unit: "cm" }),
    reading({ metric_type: "hip", value: 100, unit: "cm", canonical_value: 100, canonical_unit: "cm" }),
  ];
  const view = render(<BodyComposition measurements={rows} member={member} />);
  const values = () => ["BMI", "Waist-to-height", "Waist-to-hip", "Body roundness"].map(
    (label) => screen.getByText(label).nextElementSibling?.textContent,
  );
  const baseline = values();
  // The existing body helpers round BMI/BRI to 1 dp and ratios to 2 dp for rendering.
  expect(Number(baseline[0])).toBe(22.9);
  expect(Number(baseline[1])).toBe(0.46);
  expect(Number(baseline[2])).toBe(0.8);
  view.rerender(<BodyComposition member={member} measurements={rows.map((m) => ({
    ...m, value: m.metric_type === "weight" ? 154.3235835294143 : m.value / 2.54,
    unit: m.metric_type === "weight" ? "lb" : "in",
  }))} />);
  expect(values()).toEqual(baseline);
  const excluded = (["weight", "waist"] as const).map((metric_type) => reading({
    metric_type, id: metric_type, measured_at: "2026-10-16T12:00:00Z", value: 99999,
    canonical_value: null, canonical_unit: null, canonical_status: "unconvertible",
  }));
  view.rerender(<BodyComposition member={member} measurements={[...rows, ...excluded]} />);
  expect(screen.queryByText("BMI")).toBeNull();
  expect(screen.queryByText("Waist-to-height")).toBeNull();
  expect(screen.getByText(/2 excluded from calculations/)).toBeTruthy();
});

it("body composition gives a known child the Growth note, never an adult BMI category", () => {
  // 30 kg at 120 cm is BMI 20.8 — "Healthy weight" on adult bands; Jane is 2.
  const rows = [
    reading({ value: 30, canonical_value: 30 }),
    reading({ metric_type: "height", value: 120, unit: "cm", canonical_value: 120, canonical_unit: "cm" }),
  ];
  const view = mount(<BodyComposition measurements={rows} member={member} growthHref="/growth/m1" />);
  expect(screen.queryByText("Healthy weight")).toBeNull();
  const link = screen.getByRole("link", { name: "Adult BMI bands don't apply under 18 — see Growth for centiles" });
  expect(link.getAttribute("href")).toBe("/growth/m1");
  view.unmount();
  mount(<BodyComposition measurements={rows} member={{ ...member, birth_date: "1986-01-01", birth_year: 1986 }} />);
  expect(screen.getByText("Healthy weight")).toBeTruthy();
  expect(screen.queryByRole("note")).toBeNull();
});

it("body composition gives a known child's shape figures no adult category", () => {
  // 60 cm waist and hip at 120 cm: on adult bands "Increased risk", "High risk" and "Very lean".
  const rows = (["height", "waist", "hip"] as const).map((metric_type) => {
    const value = metric_type === "height" ? 120 : 60;
    return reading({ metric_type, value, unit: "cm", canonical_value: value, canonical_unit: "cm" });
  });
  const note = "Adult waist and body-shape categories don't apply under 18.";
  const category = /^(Healthy|Increased risk|Abdominal obesity|High risk|Very lean|Elevated)$/;
  const view = mount(<BodyComposition measurements={rows} member={member} growthHref="/growth/m1" />);
  expect(screen.getByText("Waist-to-height").nextElementSibling?.textContent).toBe("0.5");
  expect(screen.queryByText(category)).toBeNull();
  expect(screen.getAllByText(note)).toHaveLength(1);
  expect(screen.queryByRole("link")).toBeNull();
  // A stale adult birth date, or a death with no date, leaves them a child.
  for (const child of [
    { ...member, birth_date: "1990-01-01", birth_year: 2020 },
    { ...member, birth_date: null, birth_year: 2020, is_deceased: true, deceased_on: null },
  ]) {
    view.rerender(<BodyComposition measurements={rows} member={child} />);
    expect(screen.queryByText(category)).toBeNull();
    expect(screen.getAllByText(note)).toHaveLength(1);
  }
  view.unmount();
  mount(<BodyComposition measurements={rows} member={{ ...member, birth_date: "1986-01-01", birth_year: 1986 }} />);
  expect(screen.getAllByText(category)).toHaveLength(3);
  expect(screen.queryByText(note)).toBeNull();
});

it("body composition stays hidden without a computable pair or excluded body readings", () => {
  const bp = reading({ metric_type: "blood_pressure", value: 128, value2: 82,
    unit: "mmHg", canonical_value: 128, canonical_value2: 82, canonical_unit: "mmHg" });
  const excludedBp = { ...bp, canonical_status: "unconvertible" as const, canonical_value: null };
  const view = render(<BodyComposition member={member} measurements={[bp]} />);
  expect(screen.queryByText(/Body composition/)).toBeNull();
  view.rerender(<BodyComposition member={member} measurements={[reading({}), excludedBp]} />);
  expect(screen.queryByText(/Body composition/)).toBeNull();
  expect(screen.queryByText(/excluded from calculations/)).toBeNull();
  view.rerender(<BodyComposition member={member} measurements={[
    reading({ canonical_status: "unconvertible", canonical_value: null }), excludedBp,
  ]} />);
  expect(screen.getByText("Body composition unavailable.")).toBeTruthy();
  expect(screen.getByText("1 excluded from calculations — Unit needs review.")).toBeTruthy();
  view.rerender(<BodyComposition member={member} measurements={[
    reading({}), reading({ metric_type: "height", value: 175, unit: "cm", canonical_value: 175, canonical_unit: "cm" }), excludedBp,
  ]} />);
  expect(screen.getByText("22.9")).toBeTruthy();
  expect(screen.queryByText(/excluded from calculations/)).toBeNull();
});

it("body_growth_and_weight_goal_use_canonical_inputs: growth does not plot exclusion-only readings", async () => {
  // The page reads one metric at a time.
  const delivers = (row: Measurement) => async (_family: string, params?: { metric_type?: string }) =>
    [row].filter((r) => r.metric_type === params?.metric_type);
  vi.mocked(api.listMeasurements).mockImplementation(delivers(reading({})));
  mount(<GrowthPage />);
  const metricChart = await screen.findByRole("img", { name: /Weight-for-age for female/ });
  const metricY = Number(metricChart.querySelector("circle")?.getAttribute("cy"));
  cleanup();
  vi.mocked(api.listMeasurements).mockImplementation(delivers(reading({ value: 154.3235835294143, unit: "lb" })));
  mount(<GrowthPage />);
  expect(await screen.findByText("70.0 kg")).toBeTruthy();
  expect(Number(screen.getByRole("img", { name: /Weight-for-age for female/ }).querySelector("circle")?.getAttribute("cy"))).toBeCloseTo(metricY, 10);
  cleanup();
  vi.mocked(api.listMeasurements).mockImplementation(delivers(reading({
    value: 99999, canonical_value: null, canonical_unit: null, canonical_status: "unconvertible",
  })));
  mount(<GrowthPage />);
  expect(await screen.findByText(/1 excluded from calculations/)).toBeTruthy();
  expect(screen.queryByText("99999.0 kg")).toBeNull();
  expect(screen.getByText(/Weight-for-age readings unavailable/)).toBeTruthy();
  cleanup();
  vi.mocked(api.listMeasurements).mockResolvedValue([]);
  mount(<GrowthPage />);
  expect(await screen.findByText("No BMI-for-age readings in range yet.")).toBeTruthy();
  expect(screen.getByText("No weight-for-age readings in range yet.")).toBeTruthy();
});

it("wearable_totals_and_hr_zones_use_checked_subseries", async () => {
  const now = new Date().toISOString();
  const hr = (value: number, unit: string, canonical: number | null) => reading({
    metric_type: "heart_rate", measured_at: now, value, unit, canonical_value: canonical,
    canonical_unit: canonical == null ? null : "bpm",
    canonical_status: canonical == null ? "unconvertible" : "ready",
  });
  const badSteps = reading({
    metric_type: "steps", measured_at: now, value: 999, unit: "cups",
    canonical_value: null, canonical_unit: null, canonical_status: "unconvertible",
  });
  vi.mocked(api.listMeasurements).mockResolvedValue([
    hr(60, "bpm", 60), hr(80, "beats/min", 80), hr(999, "Hz", null),
    {...hr(999, "bpm", 999), measured_at: "2026-10-17T00:00:00Z"},
    ...[100, 200].map((value) => reading({
      metric_type: "steps", measured_at: now, value, unit: "steps",
      canonical_value: value, canonical_unit: "steps",
    })),
    badSteps, custom("calories_burned", "kcal", 100, now), custom("calories_burned", "kJ", 400, now),
  ]);
  mount(<ExercisePage />);
  fireEvent.click(await screen.findByRole("tab", { name: "Cardio" }));
  expect(await screen.findByText("70 bpm")).toBeTruthy();
  expect(screen.getByText("Steps").nextElementSibling?.textContent).toBe("300");
  expect(screen.getByText("Active kcal").nextElementSibling?.textContent).toBe("100");
  expect(screen.getByText(/Across 2\s+heart-rate readings/)).toBeTruthy();
  for (const [, params] of vi.mocked(api.listMeasurements).mock.calls) {
    expect(params?.max_points).toBeUndefined();
    expect(params?.start).toBeTruthy();
    expect(params?.end).toBeTruthy();
    expect(params?.start).toMatch(/Z$/);
    expect(params?.end).toMatch(/Z$/);
    expect(params?.tz).toBe("UTC");
  }
  cleanup();
  vi.mocked(api.listMeasurements).mockResolvedValue([hr(999, "Hz", null), badSteps]);
  mount(<ExercisePage />);
  fireEvent.click(await screen.findByRole("tab", { name: "Cardio" }));
  await waitFor(() => expect(screen.getByText("Steps").nextElementSibling?.textContent).toBe("—"));
  expect(screen.getByText("Avg heart rate").nextElementSibling?.textContent).toBe("—");
  expect(screen.queryByRole("img", { name: /heart rate distribution/ })).toBeNull();
});

it("wearable total calories stay separate when active calories are also present", async () => {
  const now = new Date().toISOString();
  vi.mocked(api.listMeasurements).mockResolvedValue([
    reading({ metric_type: "calories_burned", value: 2000, unit: "kcal", canonical_value: 2000, canonical_unit: "kcal", measured_at: now }),
    reading({ metric_type: "active_calories", value: 500, unit: "kcal", canonical_value: 500, canonical_unit: "kcal", measured_at: now }),
  ]);
  mount(<ExercisePage />);
  fireEvent.click(await screen.findByRole("tab", { name: "Cardio" }));
  expect(await screen.findByText("Active kcal")).toBeTruthy();
  expect(screen.getByText("Active kcal").nextElementSibling?.textContent).toBe("2,000");
});

it("a newer height cannot resurface an excluded logged BMI as latest", async () => {
  vi.mocked(api.listMeasurements).mockResolvedValue([
    reading({ metric_type: "bmi", value: 18, unit: "kg/m²", canonical_value: 18, canonical_unit: "kg/m²", measured_at: "2026-10-14T08:00:00Z" }),
    reading({ metric_type: "bmi", value: 999, unit: "cups", canonical_value: null, canonical_unit: null, canonical_status: "unconvertible", measured_at: "2026-10-15T08:00:00Z" }),
    reading({ metric_type: "height", value: 90, unit: "cm", canonical_value: 90, canonical_unit: "cm", measured_at: "2026-10-16T08:00:00Z" }),
  ]);
  mount(<GrowthPage />);
  expect(await screen.findByRole("img", { name: /BMI-for-age for female: latest reading unavailable/ })).toBeTruthy();
  expect(screen.queryByText("18.0 kg/m²")).toBeNull();
});

it("episode_factors_partition_units_and_exclude_review_rows", async () => {
  setUserTimeZone("Asia/Kathmandu");
  const rows = Array.from({ length: 8 }, (_, i) => {
    const measured_at = `2026-10-${String(i + 1).padStart(2, "0")}T08:00:00Z`;
    const value = 5 + i;
    return [
      reading({ metric_type: "blood_glucose", measured_at, value, unit: "mmol/L", canonical_value: value, canonical_unit: "mmol/L" }),
      reading({ metric_type: "blood_glucose", measured_at, value: value * 18.0182, unit: "mg/dL", canonical_value: value, canonical_unit: "mmol/L" }),
      custom("Custom factor", "A", value, measured_at), custom("Custom factor", "B", 20 - value, measured_at),
    ];
  }).flat();
  rows.push(reading({
    metric_type: "blood_glucose", measured_at: "2026-10-09T08:00:00Z", value: 99999, unit: "cups",
    canonical_value: null, canonical_unit: null, canonical_status: "unconvertible",
  }));
  rows.push(reading({
    metric_type: "blood_glucose", measured_at: "2026-10-16T18:15:00Z", value: 99999, unit: "cups",
    canonical_value: null, canonical_unit: null, canonical_status: "unconvertible",
  }));
  vi.mocked(api.listMeasurements).mockResolvedValue(rows);
  vi.mocked(api.listEpisodes).mockResolvedValue(historyPageOf([2, 4, 6].map((n) => ({
    id: `e${n}`, member_id: "m1", kind: "migraine", severity: 3,
    started_at: `2026-10-0${n}T12:00:00Z`, ended_at: `2026-10-0${n}T13:00:00Z`,
  })) as never));
  mount(<EpisodesPage />);
  expect(await screen.findByText("Custom factor (A) the day before")).toBeTruthy();
  expect(screen.getByText("Custom factor (B) the day before")).toBeTruthy();
  expect(screen.getAllByText(/8 days observed/)).toHaveLength(3);
  expect(screen.getByText(/1 excluded from calculations/)).toBeTruthy();
  expect(api.listMeasurements).toHaveBeenCalledWith("f1", {
    member_id: "m1", start: "2026-07-17T18:15:00.000Z",
    end: "2026-10-16T18:15:00.000Z", tz: "Asia/Kathmandu",
  });
});

it("hydration_and_expended_energy_keep_custom_scales_separate: rendered trends", async () => {
  const now = new Date().toISOString();
  const rows = [custom("hydration", "ml", 500, now), custom("hydration", "l", 0.5, `${addDaysIso(today(), -1)}T12:00:00Z`)];
  vi.mocked(api.listMeasurements).mockResolvedValue(rows);
  mount(<NutritionTrendsPage />);
  // The litre reading's day is a gap: one bar, never a zero or a converted amount.
  expect(await screen.findByRole("img", { name: /Water over time.* 1 point,.*: 500 ml\./ })).toBeTruthy();
  expect(screen.getByText(/1 excluded from calculations for ml/)).toBeTruthy();
  cleanup();
  vi.mocked(api.listMeasurements).mockResolvedValue([rows[1]]);
  mount(<NutritionTrendsPage />);
  expect(await screen.findByText("Water total unavailable for ml.")).toBeTruthy();
  expect(screen.queryByRole("img", { name: /Water over time/ })).toBeNull();
});

it("growth keeps historical points while withholding an excluded latest percentile", async () => {
  vi.mocked(api.listMeasurements).mockResolvedValue([reading({}), reading({
    id:"latest", measured_at:"2026-10-16T12:00:00Z", value:99999, canonical_value:null,
    canonical_unit:null, canonical_status:"unconvertible",
  })]);
  mount(<GrowthPage />);
  expect(await screen.findByRole("img", {name:/Weight-for-age for female: latest reading unavailable/})).toBeTruthy();
  expect(screen.queryByText("70.0 kg")).toBeNull();
});
