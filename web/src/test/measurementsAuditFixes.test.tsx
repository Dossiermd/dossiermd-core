import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AddMeasurementDialog } from "@/components/AddMeasurementDialog";
import { BodyComposition } from "@/components/BodyComposition";
import { EditMeasurementDialog } from "@/components/EditMeasurementDialog";
import { measurementSoftPrompt, SWAP_PROMPT } from "@/components/MeasurementReadingFields";
import { MetricAnalyticsPanel } from "@/components/MetricAnalyticsPanel";
import { WeightGoalCard } from "@/components/WeightGoalCard";
import { api } from "@/lib/api";
import { indexBounds } from "@/lib/measurementBounds";
import type { Measurement, Member, MetricRange, SeriesSummary } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";

const adult: Member = {
  ...demoMembers[0],
  id: "m-adult",
  display_name: "Margaret Patel",
  birth_date: "1954-03-14",
  is_deceased: false,
  deceased_on: null,
};

const deceased: Member = {
  ...demoMembers[0],
  id: "m-dec",
  display_name: "Arthur Patel",
  birth_date: "1941-05-10",
  is_deceased: true,
  deceased_on: "2024-06-15",
};

const child: Member = {
  ...demoMembers[0],
  id: "m-child",
  display_name: "Leo Patel",
  birth_date: "2018-09-01",
  is_deceased: false,
  deceased_on: null,
};

function wrap(ui: React.ReactElement, qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })) {
  return {
    qc,
    ...render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthContext.Provider
            value={{
              user: demoMe,
              loading: false,
              sessionUnverified: false,
              login: async () => null,
              completeTwofa: async () => {},
              loginWithPasskey: async () => {},
              logout: () => {},
              refreshUser: async () => {},
            }}
          >
            <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
              {ui}
            </UnitContext.Provider>
          </AuthContext.Provider>
        </MemoryRouter>
      </QueryClientProvider>,
    ),
  };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("measurements audit regression fixes", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-10-19T12:00:00Z"));
  });
  afterEach(() => vi.useRealTimers());

  it("recognises swapped normal BP (72/118) before low-systolic unusual while keeping 220/220 as unusual", () => {
    const bounds = indexBounds(undefined);
    expect(
      measurementSoftPrompt({
        bounds,
        metric: "blood_pressure",
        unit: "mmHg",
        value: "72",
        numeric: 72,
        numeric2: 118,
        paired: true,
        prev: null,
        atMs: Date.now(),
      }),
    ).toBe(SWAP_PROMPT);

    const urgent = measurementSoftPrompt({
      bounds,
      metric: "blood_pressure",
      unit: "mmHg",
      value: "220",
      numeric: 220,
      numeric2: 220,
      paired: true,
      prev: null,
      atMs: Date.now(),
    });
    expect(urgent).toMatch(/^220 mmHg is outside/);
  });

  it("WeightGoalCard keeps the start in kg and the person's own low and high, read fresh", async () => {
    vi.spyOn(api, "getWeightGoal").mockResolvedValue(null);
    const putGoal = vi.spyOn(api, "putWeightGoal").mockResolvedValue({
      member_id: adult.id,
      target_value: 150,
      unit: "lb",
      start_value: 170,
      start_date: "2026-10-19",
      target_date: null,
      active: true,
      updated_at: "2026-10-19T12:00:00Z",
    });
    const setRange = vi.spyOn(api, "setMetricRange").mockResolvedValue({
      id: "r1",
      member_id: adult.id,
      metric_type: "weight",
      custom_metric: null,
      unit: "lb",
      low: 132.277,
      high: 176.37,
      target: 150,
      favorite: false,
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const existingRange: MetricRange = {
      id: "r1",
      member_id: adult.id,
      metric_type: "weight",
      custom_metric: null,
      unit: "kg",
      low: 60,
      high: 80,
      target: null,
      favorite: false,
    };
    // Nothing is cached: the save itself reads the range it is about to replace.
    vi.spyOn(api, "listMetricRanges").mockResolvedValue([existingRange]);

    const latestReading: Measurement = {
      id: "w1",
      member_id: adult.id,
      metric_type: "weight",
      custom_metric: null,
      measured_at: "2026-10-18T08:00:00Z",
      value: 170,
      value2: null,
      unit: "lb",
      canonical_value: 77.1107,
      canonical_value2: null,
      canonical_unit: "kg",
      canonical_status: "ready",
      canonical_version: 1,
      notes: null,
      source: "manual",
    };

    wrap(<WeightGoalCard familyId="fam1" member={adult} series={[latestReading]} seriesUnit="lb" />, qc);

    fireEvent.click(await screen.findByRole("button", { name: /Set a goal/ }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Unit"), { target: { value: "lb" } });
    fireEvent.change(within(dialog).getByLabelText("Target weight"), { target: { value: "150" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save goal" }));

    await waitFor(() => expect(putGoal).toHaveBeenCalledTimes(1));
    expect(putGoal.mock.calls[0][2].unit).toBe("lb");
    expect(putGoal.mock.calls[0][2].start_value).toBeCloseTo(77.11, 2);

    await waitFor(() => expect(setRange).toHaveBeenCalledTimes(1));
    const rangeBody = setRange.mock.calls[0][1];
    expect(rangeBody).toMatchObject({ unit: "kg", low: 60, high: 80 });
    expect(rangeBody.target).toBeCloseTo(68.04, 2);
  });

  it("reads a goal's start as kg whatever the goal's unit, as the phones save it", async () => {
    vi.spyOn(api, "getWeightGoal").mockResolvedValue({
      member_id: adult.id, target_value: 160, unit: "lb", start_value: 80, start_date: null,
      target_date: null, active: true, updated_at: "2026-10-19T12:00:00Z",
    });
    wrap(<WeightGoalCard familyId="fam1" member={adult} series={[]} seriesUnit="kg" />);
    expect(await screen.findByText(/Started at 176\.4 lb/)).toBeTruthy();
  });

  it("saves no goal when the person's range can't be read, so nothing is erased", async () => {
    vi.spyOn(api, "getWeightGoal").mockResolvedValue({
      member_id: adult.id, target_value: 70, unit: "kg", start_value: 80, start_date: null,
      target_date: null, active: true, updated_at: "2026-10-19T12:00:00Z",
    });
    const read = vi.spyOn(api, "listMetricRanges").mockRejectedValue(new Error("offline"));
    const putGoal = vi.spyOn(api, "putWeightGoal");
    const setRange = vi.spyOn(api, "setMetricRange");
    wrap(<WeightGoalCard familyId="fam1" member={adult} series={[]} seriesUnit="kg" />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit goal" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Save goal" }));
    await waitFor(() => expect(read).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByRole<HTMLButtonElement>("button", { name: "Save goal" }).disabled).toBe(false));
    expect(putGoal).not.toHaveBeenCalled();
    expect(setRange).not.toHaveBeenCalled();
  });

  it("keeps an open goal form when a refresh of the goal fails", async () => {
    const read = vi.spyOn(api, "getWeightGoal").mockResolvedValue(null);
    const { qc } = wrap(<WeightGoalCard familyId="fam1" member={adult} seriesUnit="kg" series={[{
      id: "w", member_id: adult.id, metric_type: "weight", measured_at: "2026-10-18T08:00:00Z", value: 80, unit: "kg",
      canonical_value: 80, canonical_unit: "kg", canonical_status: "ready", canonical_version: 1, source: "manual",
    } as Measurement]} />);
    fireEvent.click(await screen.findByRole("button", { name: /Set a goal/ }));
    fireEvent.change(await screen.findByLabelText("Target weight"), { target: { value: "70" } });
    read.mockRejectedValue(new Error("offline"));
    await qc.refetchQueries({ queryKey: ["weight-goal"] });
    expect(screen.getByLabelText<HTMLInputElement>("Target weight").value).toBe("70");
  });

  it("asks for the measurement that is missing, never one already logged", () => {
    const row = (metric_type: string, value: number, unit: string) => ({
      id: metric_type, member_id: adult.id, metric_type, measured_at: "2026-10-01T08:00:00Z", value, unit,
      canonical_value: value, canonical_unit: unit, canonical_status: "ready", canonical_version: 1, source: "manual",
    } as Measurement);
    wrap(<BodyComposition member={adult} measurements={[row("waist", 85, "cm"), row("hip", 100, "cm")]} />);
    expect(screen.getByText("Log height for waist-to-height ratio.")).toBeTruthy();
  });

  it("a new custom series never starts in the last custom series' unit", async () => {
    localStorage.setItem("mm.unit.other", "mmol/L");
    wrap(<AddMeasurementDialog familyId="fam1" member={adult} defaultMetric="other" open />);
    expect(within(await screen.findByRole("dialog")).getByLabelText<HTMLInputElement>("Unit").value).toBe("");
  });

  it("says a deceased person's goal couldn't be read instead of showing nothing", async () => {
    vi.spyOn(api, "getWeightGoal").mockRejectedValue(new Error("offline"));
    wrap(<WeightGoalCard familyId="fam1" member={deceased} series={[]} seriesUnit="kg" />);
    expect(await screen.findByText("Couldn't load the weight goal.")).toBeTruthy();
  });

  it("hides empty-state WeightGoalCard and BodyComposition waist/hip nudge for deceased members and minors", async () => {
    vi.spyOn(api, "getWeightGoal").mockResolvedValue(null);
    const { container } = wrap(
      <>
        <WeightGoalCard familyId="fam1" member={deceased} series={[]} seriesUnit="kg" />
        <BodyComposition
          member={deceased}
          measurements={[
            {
              id: "w1", member_id: deceased.id, metric_type: "weight", custom_metric: null,
              measured_at: "2024-01-01T08:00:00Z", value: 75, value2: null, unit: "kg",
              canonical_value: 75, canonical_value2: null, canonical_unit: "kg", canonical_status: "ready", canonical_version: 1,
              notes: null, source: "manual",
            },
            {
              id: "h1", member_id: deceased.id, metric_type: "height", custom_metric: null,
              measured_at: "2024-01-01T08:00:00Z", value: 175, value2: null, unit: "cm",
              canonical_value: 175, canonical_value2: null, canonical_unit: "cm", canonical_status: "ready", canonical_version: 1,
              notes: null, source: "manual",
            },
          ]}
        />
        <BodyComposition
          member={child}
          measurements={[
            {
              id: "w2", member_id: child.id, metric_type: "weight", custom_metric: null,
              measured_at: "2026-10-01T08:00:00Z", value: 26, value2: null, unit: "kg",
              canonical_value: 26, canonical_value2: null, canonical_unit: "kg", canonical_status: "ready", canonical_version: 1,
              notes: null, source: "manual",
            },
            {
              id: "h2", member_id: child.id, metric_type: "height", custom_metric: null,
              measured_at: "2026-10-01T08:00:00Z", value: 128, value2: null, unit: "cm",
              canonical_value: 128, canonical_value2: null, canonical_unit: "cm", canonical_status: "ready", canonical_version: 1,
              notes: null, source: "manual",
            },
          ]}
        />
      </>,
    );
    await waitFor(() => expect(container.textContent).toContain("Body composition"));
    expect(screen.queryByRole("button", { name: /Set a goal/ })).toBeNull();
    expect(screen.queryByText(/Log waist/)).toBeNull();
  });

  it("a deceased person's reading needs its own date, up to the date of passing", async () => {
    const create = vi.spyOn(api, "createMeasurement").mockResolvedValue({} as never);
    wrap(<AddMeasurementDialog familyId="fam1" member={deceased} defaultMetric="weight" open />);
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/is marked deceased/)).toBeTruthy();
    expect(within(dialog).queryByRole("button", { name: "Now" })).toBeNull();
    const date = within(dialog).getByLabelText<HTMLInputElement>("Date");
    expect(date.max).toBe("2024-06-15");

    fireEvent.change(within(dialog).getByLabelText("Value"), { target: { value: "74" } });
    const form = dialog.querySelector("form")!;
    fireEvent.submit(form);
    expect((await within(dialog).findByRole("alert")).textContent).toBe("Enter the date of this reading.");
    fireEvent.change(date, { target: { value: "2026-01-02" } });
    fireEvent.submit(form);
    expect((await within(dialog).findByRole("alert")).textContent).toBe("This date is after the date of passing.");
    fireEvent.change(date, { target: { value: "2026-12-01" } });
    fireEvent.submit(form);
    expect((await within(dialog).findByRole("alert")).textContent).toBe("Measurement time can't be in the future.");
    expect(create).not.toHaveBeenCalled();
    fireEvent.change(date, { target: { value: "2024-06-01" } });
    fireEvent.submit(form);
    await waitFor(() => expect(create).toHaveBeenCalledOnce());
    expect(String(create.mock.calls[0][1].measured_at).slice(0, 10)).toBe("2024-06-01");
  });

  it("EditMeasurementDialog supports form submission via Enter and shows metric + member context", async () => {
    const update = vi.spyOn(api, "updateMeasurement").mockResolvedValue({} as Measurement);
    const onSaved = vi.fn();
    wrap(
      <EditMeasurementDialog
        familyId="fam1"
        member={adult}
        measurement={{
          id: "m1",
          member_id: adult.id,
          metric_type: "weight",
          custom_metric: null,
          measured_at: "2026-10-18T08:00:00Z",
          value: 70,
          value2: null,
          unit: "kg",
          notes: null,
          source: "manual",
        }}
        onClose={() => {}}
        onSaved={onSaved}
      />,
    );
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Weight for Margaret Patel.")).toBeTruthy();
    const form = dialog.querySelector("form");
    expect(form).not.toBeNull();
    fireEvent.change(within(dialog).getByLabelText("Value"), { target: { value: "71" } });
    fireEvent.submit(form!);
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1));
  });

  it("MetricAnalyticsPanel never renders literal 'undefined' for missing days_logged and uses neutral tone for weight Net change", () => {
    const baseSummary = {
      member_id: adult.id,
      custom_metric: null,
      start: "2026-10-05T00:00:00Z",
      end: "2026-10-19T00:00:00Z",
      window_start: "2026-10-05T00:00:00Z",
      window_end_exclusive: "2026-10-20T00:00:00Z",
      tz: "UTC",
      assumed_utc: false,
      generated_at: "2026-10-19T12:00:00Z",
      policy_version: 1,
      canonical_version: 1,
      complete: true,
      mixed_units: false,
      excluded_unconvertible: 0,
      latest_observation_excluded: false,
      histogram_basis: "per_reading" as const,
      patterns_basis: "per_reading" as const,
      prompts: [],
      urgency: null,
      suppressed: [],
      verdicts: [],
      histogram: [],
      by_hour: [],
      by_weekday: [],
      profile: [],
      covered_seconds: 0,
      range_method: "per_reading" as const,
      analytics_tier: "full" as const,
    };

    const stepsSummary: SeriesSummary = {
      ...baseSummary,
      metric_type: "steps",
      unit: "steps",
      n: 10,
      n_total: 10,
      analytics_count: 10,
      mean: 6000,
      min: 3000,
      max: 9000,
      daily_totals: { total: 60000, mean: 6000, max: 9000 } as SeriesSummary["daily_totals"],
    };
    const { unmount } = wrap(
      <MetricAnalyticsPanel
        summaryState={{ status: "ready", summary: stepsSummary }}
        displayUnit="steps"
        metric="steps"
        unit="steps"
        cumulative
      />,
    );
    expect(document.body.textContent).not.toContain("undefined");
    unmount();

    const weightSummary: SeriesSummary = {
      ...baseSummary,
      metric_type: "weight",
      unit: "kg",
      n: 6,
      n_total: 6,
      analytics_count: 6,
      mean: 70,
      min: 69,
      max: 71,
      first: 69,
      last: 71,
    };
    wrap(
      <MetricAnalyticsPanel
        summaryState={{ status: "ready", summary: weightSummary }}
        displayUnit="kg"
        metric="weight"
        unit="kg"
        cumulative={false}
      />,
    );
    const netChangeVal = screen.getByText("+2 kg");
    expect(netChangeVal.className).not.toContain("text-ochre");
    expect(netChangeVal.className).not.toContain("text-success");
  });
});
