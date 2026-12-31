import { measurementFetchBounds } from "@/lib/timeRange";
import { api, sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
  useNavigate,
  type NavigateFunction,
} from "react-router-dom";
import { toast } from "sonner";

// Records the current URL search string so a test can assert on query params the page writes
// (e.g. the ?metric= latch on delete).
let lastSearch = "";
function LocationRecorder() {
  lastSearch = useLocation().search;
  return null;
}
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { demoMe, demoMeasurements, demoMembers, demoUnit } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { handleFamilyEvent, setRealtimeStreamLive } from "@/lib/realtime";
import { watchOneRefetch } from "@/test/ownEcho";
import type { Measurement, MeasurementAnnotation, Member, Unit } from "@/lib/types";
import { metricDefinition, metricValueOrNull } from "@/lib/units";
import { clearUserFormatPreferences, formatDate, localDaysAgo, setUserFormatPreferences, setUserTimeZone, today, zonedHhmm } from "@/lib/utils";
import { readingWhen } from "@/lib/schedule";
import { MeasurementsPage, weightGoalGate } from "./MeasurementsPage";
import type { ResolvedRange } from "@/lib/measurementSummary";
import { resolvedBand, summaryCase, summaryResponseFor } from "@/test/measurementSummaryFixtures";
import type { SeriesSummary } from "@/lib/types";

// The delivered server policies the summaries carry.
const GENERAL_BP = resolvedBand("mmHg", { low: 90, high: 120, value2_low: 60, value2_high: 80 });
const GENERAL_GLUCOSE = resolvedBand("mmol/L", { low: 3.9, high: 7.8 });
const GENERAL_HR = resolvedBand("bpm", { low: 60, high: 100 });

// The props the page hands the shared chart, render by render — for wiring the DOM can't show
// (the chart itself also ignores a cumulative count). A pass-through: the real chart renders.
const chartProps = vi.hoisted(() => ({ calls: [] as Record<string, unknown>[] }));
vi.mock("@/components/MeasurementChart", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/components/MeasurementChart")>();
  const Real = actual.MeasurementChart;
  return {
    ...actual,
    MeasurementChart: (props: Parameters<typeof Real>[0]) => {
      chartProps.calls.push(props as Record<string, unknown>);
      return <Real {...props} />;
    },
  };
});

// Holds this page's own writes until a test releases them (null = no hold, the default), so a
// test can look at the page WHILE a write is in flight — the harness's mocked api answers at
// once. Everything else is the real module, sharing its echo state with handleFamilyEvent.
const writeGate = vi.hoisted(() => ({ hold: null as Promise<void> | null }));
vi.mock("@/lib/realtime", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/realtime")>();
  const ownWrite: typeof actual.ownWrite = (qc, familyId, resource, send) =>
    actual.ownWrite(qc, familyId, resource, async () => {
      if (writeGate.hold) await writeGate.hold;
      return send();
    });
  return { ...actual, ownWrite };
});

// By the owner's decision, the weight goal is adults-only, and an unknown age must never be
// read as "adult" for a relative — only a login's own birth-less row keeps today's behaviour.
const TODAY = "2026-09-25";

function member(over: Partial<Member> = {}): Member {
  return {
    id: "m1",
    display_name: "Nora Rivera",
    relationship_label: null,
    sex: null,
    birth_year: null,
    birth_date: null,
    is_deceased: false,
    deceased_on: null,
    deceased_on_approximate: false,
    blood_type: null,
    is_self: false,
    user_id: null,
    has_photo: false,
    linked_unit_name: null,
    ...over,
  };
}

describe("weightGoalGate", () => {
  it("shows the weight goal for an adult", () => {
    expect(weightGoalGate(member({ birth_date: "1990-03-22" }), TODAY)).toBe("show");
    expect(weightGoalGate(member({ birth_year: 1949 }), TODAY)).toBe("show");
  });

  it("hides it for a child", () => {
    expect(weightGoalGate(member({ birth_date: "2018-05-10" }), TODAY)).toBe("hide");
  });

  it("says the age is unknown for a managed relative with no birth, instead of inventing an adult", () => {
    expect(weightGoalGate(member(), TODAY)).toBe("age-unknown");
  });

  it("keeps the weight goal for a login's own birth-less row", () => {
    expect(weightGoalGate(member({ user_id: "usr_1", is_self: true }), TODAY)).toBe("show");
  });

  it("guard: a deceased adult (age at death >= 18) keeps it, as before", () => {
    expect(
      weightGoalGate(
        member({ birth_year: 1938, is_deceased: true, deceased_on: "2020-05-01" }),
        TODAY,
      ),
    ).toBe("show");
  });

  it("hides it for a deceased relative with no date of death, never asking for a birth that is already recorded", () => {
    // ageInYears is null for lack of a death date, not a birth — the "add a date of birth" note
    // would be wrong here, and a new weight goal for someone who has died means nothing.
    expect(
      weightGoalGate(member({ birth_year: 1938, is_deceased: true, deceased_on: null }), TODAY),
    ).toBe("hide");
    expect(weightGoalGate(member({ is_deceased: true }), TODAY)).toBe("hide");
  });
});

// The page wiring of the gate: the card renders only on "show", and "age-unknown" renders the
// age note as a passive notice (G12 role="note") in its place. Rendered directly — this test does not
// own MeasurementsPage.stories. jest-dom is not registered here, so assertions are plain.
const NOTE = "Age unknown — add a date of birth or birth year to set a weight goal.";

const relative = member({ id: "mem_nora", display_name: "Nora Rivera" });
const deceasedNoDate = member({
  id: "mem_iris",
  display_name: "Iris Rivera",
  birth_year: 1938,
  is_deceased: true,
});

/** A current server receipt; original fields remain the editor/detail input. */
function serverReading(m: Measurement): Measurement {
  if (m.metric_type === "other") {
    return {
      ...m,
      canonical_value: null,
      canonical_value2: null,
      canonical_unit: null,
      canonical_status: "custom",
      canonical_version: 1,
    };
  }
  const unit = metricDefinition(m.metric_type)?.canonical_unit ?? null;
  const value = metricValueOrNull(m.metric_type, m.value, m.unit, unit);
  const value2 = m.value2 == null ? null : metricValueOrNull(m.metric_type, m.value2, m.unit, unit);
  return {
    ...m,
    canonical_value: value,
    canonical_value2: value2,
    canonical_unit: value == null ? null : unit,
    canonical_status: value == null ? "unconvertible" : "ready",
    canonical_version: 1,
  };
}

function renderPage(
  memberId: string,
  opts: { seed?: (qc: QueryClient) => void; probe?: ReactNode } = {},
) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  qc.setQueryData(["members", "fam_demo"], [...demoMembers, relative, deceasedNoDate]);
  // A weight series for whoever is shown, so the page renders its body rather than the
  // first-run "Track your first measurement" setup (which hides the weight-goal branch).
  qc.setQueryData(
    ["measurements", "fam_demo", memberId],
    { complete: true, readings: demoMeasurements.map((m) => serverReading({ ...m, member_id: memberId })) },
  );
  qc.setQueryData(["metric-ranges", "fam_demo", memberId], []);
  qc.setQueryData(["measurement-annotations", "fam_demo", memberId], []);
  qc.setQueryData(["weight-goal", "fam_demo", memberId], null);
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  opts.seed?.(qc);
  return mount(qc, `/measurements/${memberId}?metric=weight`, demoUnit, opts.probe);
}

/** Render the page at `url`; `probe` mounts beside the routes (inside the router), e.g. to
 *  capture `useNavigate`. */
function mount(
  qc: QueryClient,
  url: string,
  unit: Unit = demoUnit,
  probe?: ReactNode,
  onboarding = demoMe.onboarding,
  userOver: Partial<typeof demoMe> = {},
) {
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>
        <AuthContext.Provider
          value={{
            user: { ...demoMe, onboarding, ...userOver },
            loading: false,
            sessionUnverified: false,
            login: async () => null,
            completeTwofa: async () => {},
            loginWithPasskey: async () => {},
            logout: () => {},
            refreshUser: async () => {},
          }}
        >
          <UnitContext.Provider
            value={{ units: [unit], activeUnit: unit, setActiveUnitId: () => {} }}
          ><FeatureFlagProvider>
            <ActiveMemberProvider>
              <LocationRecorder />
              {probe}
              <Routes>
                <Route path="/measurements" element={<MeasurementsPage />} />
                <Route path="/measurements/:memberId" element={<MeasurementsPage />} />
              </Routes>
            </ActiveMemberProvider>
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("MeasurementsPage weight goal", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  // Every read this test does not seed stays pending: the weight-goal branch depends only on
  // the seeded member, so nothing here may reach (or wait on) the network.
  function stubNetwork() {
    vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise<Response>(() => {}));
  }

  // The metric tablist renders only in the page body (never in the first-run setup), so waiting
  // on it proves the weight-goal branch was reached before any absence is asserted.
  const bodyRendered = () => screen.findByRole("tablist", { name: "Metric" });

  it("control: the login's own adult row gets the weight-goal card and no note", async () => {
    stubNetwork();
    renderPage("mem_self");
    await bodyRendered();
    expect(await screen.findByText("Weight goal")).toBeTruthy();
    expect(screen.queryByText(NOTE)).toBeNull();
  });

  it("a relative with no birth gets the Age-unknown note as a passive notice, not the card", async () => {
    stubNetwork();
    renderPage("mem_nora");
    await bodyRendered();
    const note = await screen.findByText(NOTE);
    expect(note.getAttribute("role")).toBe("note");
    expect(screen.queryByText("Weight goal")).toBeNull();
  });

  it("a deceased relative with no date of death gets neither the card nor the note", async () => {
    stubNetwork();
    renderPage("mem_iris");
    await bodyRendered();
    expect(screen.queryByText(NOTE)).toBeNull();
    expect(screen.queryByText("Weight goal")).toBeNull();
  });
});

// The quick-add reading toast's "View"
// link navigates to `/measurements/<id>?metric=<series>`. The route does not remount, so the page
// must follow a changed `?metric=` even after the user picked a tab (which set its local state).
describe("MeasurementsPage follows a changed ?metric=", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  let go: NavigateFunction = () => {};
  function NavProbe() {
    go = useNavigate();
    return null;
  }

  // What AddMeasurementDialog's "View" action builds for a reading of "keytones".
  const VIEW_KEYTONES = `/measurements/mem_self?${new URLSearchParams({ metric: "other:keytones" })}`;

  const readingsFor = (memberId: string): Measurement[] => [
    ...demoMeasurements.map((m) => serverReading({ ...m, member_id: memberId })),
    serverReading({
      ...demoMeasurements[0],
      id: "meas_keytones",
      member_id: memberId,
      metric_type: "other",
      custom_metric: "keytones",
      unit: "mmol/L",
      value: 1.2,
    }),
  ];

  function seedSelf(qc: QueryClient) {
    qc.setQueryData(["measurements", "fam_demo", "mem_self"], { complete: true, readings: readingsFor("mem_self") });
    qc.setQueryData(["metric-ranges", "fam_demo", "mem_self"], []);
    qc.setQueryData(["measurement-annotations", "fam_demo", "mem_self"], []);
    qc.setQueryData(["weight-goal", "fam_demo", "mem_self"], null);
  }

  const tab = (name: string) => screen.getByRole("tab", { name });
  const selected = (name: string) => tab(name).getAttribute("aria-selected");

  it("switches series when the View link lands on the page after a tab was clicked", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise<Response>(() => {}));
    renderPage("mem_self", { seed: seedSelf, probe: <NavProbe /> });
    await screen.findByRole("tablist", { name: "Metric" });
    fireEvent.click(tab("Weight"));
    expect(selected("Weight")).toBe("true");

    act(() => void go(VIEW_KEYTONES));

    expect(selected("Keytones")).toBe("true");
    expect(selected("Weight")).toBe("false");
  });

  it("switches series when the View link is for another person than the one shown", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise<Response>(() => {}));
    renderPage("mem_nora", { seed: seedSelf, probe: <NavProbe /> });
    await screen.findByRole("tablist", { name: "Metric" });
    fireEvent.click(tab("Weight"));

    act(() => void go(VIEW_KEYTONES));

    expect(selected("Keytones")).toBe("true");
  });
});

// ---------------------------------------------------------------------------------------------
// Sparse series. The
// reproducing case: ONE mood reading, logged 32 days ago, no unit.

const DAY = 86_400_000;
const COMPLETE = { complete: true, rebuilding: false, truncated: false, version: 1 };

function reading(i: number, daysAgo: number, over: Partial<Measurement> = {}): Measurement {
  const original: Measurement = {
    id: `r${i}`,
    member_id: "mem_self",
    metric_type: "other",
    custom_metric: "mood",
    measured_at: new Date(Date.now() - daysAgo * DAY).toISOString(),
    value: 4,
    value2: null,
    unit: null,
    notes: null,
    source: "manual",
    ...over,
  };
  // Explicit overrides also allow intentional raw-only vault and review fixtures.
  return { ...serverReading(original), ...over };
}

function json(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body } as unknown as Response;
}

/**
 * Serve the page's reads from `readings` (the person's whole history of this series): the
 * limit-only all-time probe gets `probe` (default: all of them, newest first), every windowed
 * read gets the readings at/after its `start`, and each reading is one bucket of `count`
 * readings on the rollup endpoint. Anything else stays pending.
 */
function serve(
  readings: Measurement[],
  {
    probe,
    coverage = COMPLETE,
    count = 1,
    summaryN,
    failure,
    bucketReadings = readings,
    policies,
    summaryExtra = {},
  }: {
    probe?: Measurement[];
    coverage?: typeof COMPLETE;
    count?: number;
    /** Answer the summary endpoint with a summary of `summaryN` readings for the asked series. */
    summaryN?: number;
    failure?: "raw" | "summary" | "index" | "probe";
    bucketReadings?: Measurement[];
    /** Answer every summary request completely, carrying these resolved policies. */
    policies?: Partial<Record<string, ResolvedRange>>;
    summaryExtra?: Partial<SeriesSummary>;
  } = {},
) {
  const urls: URL[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = fetchUrl(input);
    urls.push(url);
    if (
      failure &&
      (failure === "probe"
        ? url.pathname.endsWith("/measurements") && url.searchParams.has("limit") &&
          !url.searchParams.has("start")
        : failure === "index"
        ? url.pathname.endsWith("/measurements/index")
        : url.pathname.endsWith(failure === "raw" ? "/measurements" : "/measurements/summary"))
    ) {
      return {
        ok: false,
        status: 409,
        json: async () => ({ detail: { code: "measurement_data_unreadable" } }),
      } as Response;
    }
    const q = url.searchParams;
    const start = q.get("start");
    const end = q.get("end");
    const inWindow = (m: Measurement) =>
      (!start || new Date(m.measured_at).getTime() >= Date.parse(start.length === 10 ? `${start}T00:00:00Z` : start)) &&
      (!end || new Date(m.measured_at).getTime() <= (end.length === 10 ? Date.parse(`${end}T00:00:00Z`) + 86_400_000 - 1 : Date.parse(end) - 1));
    if (url.pathname.endsWith("/measurements/daily")) {
      const days = bucketReadings.filter(inWindow).map((m) => ({
        member_id: m.member_id,
        metric_type: m.metric_type,
        custom_metric: m.custom_metric,
        day: m.measured_at.slice(0, 10),
        grain: q.get("grain") ?? "day",
        hour: q.get("grain") === "hour" ? new Date(m.measured_at).getUTCHours() : -1,
        count,
        mean: m.metric_type === "other" ? m.value : m.canonical_value,
        min: m.metric_type === "other" ? m.value : m.canonical_value,
        max: m.metric_type === "other" ? m.value : m.canonical_value,
        first: m.metric_type === "other" ? m.value : m.canonical_value,
        last: m.metric_type === "other" ? m.value : m.canonical_value,
        total: (m.metric_type === "other" ? m.value : m.canonical_value ?? 0) * count,
        unit: m.metric_type === "other" ? m.unit : m.canonical_unit,
        mixed_units: false,
      }));
      return json({ coverage, days });
    }
    if (url.pathname.endsWith("/measurements/summary")) {
      if (summaryN == null && !policies) return json([]);
      const asked = readings.filter(inWindow).filter((m) => m.metric_type === q.get("metric_type"));
      const values = asked
        .map((m) => m.metric_type === "other" ? m.value : m.canonical_value)
        .filter((value): value is number => value != null);
      const n = summaryN ?? values.length;
      const [base] = summaryResponseFor(url, policies ?? {});
      return json([
        {
          ...base,
          unit: q.get("metric_type") === "other" ? (asked[0]?.unit ?? "") : base.unit,
          start: q.get("start"),
          end: new Date().toISOString(),
          n,
          n_total: n,
          analytics_count: n,
          analytics_tier: n >= 5 ? "full" : n >= 2 ? "sparse" : "hidden",
          excluded_unconvertible: 0,
          mean: values.length ? values.reduce((a, b) => a + b, 0) / values.length : null,
          min: values.length ? Math.min(...values) : null,
          max: values.length ? Math.max(...values) : null,
          first: values[0] ?? null,
          last: values[values.length - 1] ?? null,
          median: null, p25: null, p75: null, sd: null, sd_population: null,
          percentages: null, range_method: "unavailable", histogram: [], by_hour: [], by_weekday: [],
          value2: null, bp_below_stage1: null, glucose_estimates: null, consensus_distributions: {},
          mixed_units: false,
          ...summaryExtra,
        },
      ]);
    }
    if (url.pathname.endsWith("/measurements/index")) return json({ complete: true, readings });
    if (url.pathname.endsWith("/measurements")) {
      if (q.get("limit")) {
        return json(
          [...(probe ?? readings)].sort((a, b) => b.measured_at.localeCompare(a.measured_at)),
        );
      }
      return json(readings.filter(inWindow));
    }
    return new Promise<Response>(() => {});
  });
  return urls;
}

/** Mount the page on `metric`, with the 90-day index holding `index`. */
function renderSeries(
  index: Measurement[],
  {
    metric = "other:mood",
    unit = demoUnit,
    annotations = [],
    onboarding,
    user,
  }: {
    metric?: string;
    unit?: Unit;
    annotations?: MeasurementAnnotation[];
    onboarding?: typeof demoMe.onboarding;
    user?: Partial<typeof demoMe>;
  } = {},
) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["measurements", "fam_demo", "mem_self"], { complete: true, readings: index });
  qc.setQueryData(["metric-ranges", "fam_demo", "mem_self"], []);
  qc.setQueryData(["measurement-annotations", "fam_demo", "mem_self"], annotations);
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  mount(qc, `/measurements/mem_self?metric=${encodeURIComponent(metric)}`, unit, undefined, onboarding, user);
  return qc;
}

const rangeTab = (name: string) => screen.getByRole("tab", { name });
const selected = (name: string) =>
  waitFor(() => expect(rangeTab(name).getAttribute("aria-selected")).toBe("true"));
const chartLabel = () => screen.findByRole("img", { name: /^Mood over time\. \d+ points?/ });

it.each(["raw", "summary"] as const)(
  "renders LoadError for an unreadable %s read on the Measurements page",
  async (failure) => {
    const rows = Array.from({ length: 6 }, (_, i) => reading(i, i + 1));
    serve(rows, { failure });
    renderSeries(rows);
    const message = failure === "raw"
      ? "Could not load measurement history"
      : "Could not load measurement statistics";
    expect(await screen.findByText(message)).toBeTruthy();
    expect(screen.queryByText("No readings for this metric")).toBeNull();
    expect(screen.queryByText("No readings in this range")).toBeNull();
    if (failure === "raw") expect(screen.queryByRole("img", { name: /^Mood over time/ })).toBeNull();
  },
);

it("does not show no readings when the index failed but the selected series is empty", async () => {
  serve([], { failure: "index" });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  mount(qc, "/measurements/mem_self?metric=weight");
  expect(await screen.findByText("Could not load measurement history")).toBeTruthy();
  expect(screen.queryByText("No readings for this metric")).toBeNull();

  // Nor while the index is being asked again.
  vi.spyOn(api, "getMeasurementIndex").mockReturnValueOnce(new Promise(() => {}));
  act(() => { void qc.refetchQueries({ queryKey: ["measurements", "fam_demo", "mem_self"], exact: true }); });
  await waitFor(() => expect(qc.getQueryState(["measurements", "fam_demo", "mem_self"])?.status).toBe("pending"));
  expect(screen.getByText("Could not load measurement history")).toBeTruthy();
});

it("shows the selected series' own readings when the index is refused", async () => {
  const rows = Array.from({ length: 6 }, (_, i) => reading(i, i + 1, { metric_type: "weight", custom_metric: null, unit: "kg", value: 70 + i }));
  serve(rows, { failure: "index" });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  mount(qc, "/measurements/mem_self?metric=weight");
  expect(await screen.findByRole("img", { name: /^Weight over time\. \d+ points?/ })).toBeTruthy();
  expect(qc.getQueryState(["measurements", "fam_demo", "mem_self"])?.status).toBe("error");
  expect(screen.queryByText("Could not load measurement history")).toBeNull();
  // The rest of the record is missing, which the page says and can ask for again.
  expect(screen.getByText(/Other measurements could not be loaded/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
});

it("fits the window to the asked-for series without waiting for a refused index", async () => {
  serve([reading(1, 32, { metric_type: "weight", custom_metric: null, unit: "kg", value: 70 })], { failure: "index" });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  mount(qc, "/measurements/mem_self?metric=weight");
  expect(await screen.findByText(/Other measurements could not be loaded/)).toBeTruthy();
  await selected("90D");
});

it("does not chart another series in place of one a refused index could not name", async () => {
  const rows = Array.from({ length: 6 }, (_, i) => reading(i, i + 1, { metric_type: "weight", custom_metric: null, unit: "kg", value: 70 + i }));
  serve(rows, { failure: "index" });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  mount(qc, "/measurements/mem_self?metric=other%3AMood");
  expect(await screen.findByText("Could not load measurement history")).toBeTruthy();
  expect(screen.queryByRole("img", { name: /^Weight over time/ })).toBeNull();
  // Nor offers to write to it: the late answer would change what the form is about.
  expect(screen.queryByRole("button", { name: "Enter several readings" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Add note" })).toBeNull();
  act(() => { qc.setQueryData(["measurements", "fam_demo", "mem_self"], { complete: true, readings: [reading(1, 1)] }); });
  expect(await screen.findByRole("tabpanel", { name: "Mood details" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Enter several readings" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Add note" })).toBeTruthy();
});

it("keeps the chart on screen when a refresh of the index is refused", async () => {
  const rows = Array.from({ length: 6 }, (_, i) => reading(i, i + 1));
  serve(rows, { failure: "index" });
  const qc = renderSeries(rows);
  await chartLabel();
  await act(async () => { await qc.refetchQueries({ queryKey: ["measurements", "fam_demo", "mem_self"], exact: true }); });
  expect(qc.getQueryState(["measurements", "fam_demo", "mem_self"])?.status).toBe("error");
  expect(await chartLabel()).toBeTruthy();
  expect(screen.queryByText("Could not load measurement history")).toBeNull();
});

const DISCLAIMER = /Categories and reference ranges/;

describe("MeasurementsPage sparse series", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it.each<Record<string, string>>([{}, { measurements: "done" }])(
    "shows a failed all-time probe before empty/setup UI and retries it (onboarding %j)",
    async (onboarding) => {
      // The only reading is in an unreadable chunk outside every current-window read.
      const old = reading(1, 400, {
        metric_type: "weight", custom_metric: null, unit: "kg", value: 70,
      });
      serve([old], { failure: "probe" });
      renderSeries([], { metric: "weight", onboarding });
      expect(await screen.findByText("Could not load measurement history")).toBeTruthy();
      expect(screen.queryByText("No readings for this metric")).toBeNull();
      expect(screen.queryByText("No readings in this range")).toBeNull();
      expect(screen.queryByText("Track your first measurement")).toBeNull();
      expect(screen.queryByText(/reading[s]? so far/)).toBeNull();
      const urls = serve([old]);
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      // A failed probe must not consume the one-time auto-fit.
      await selected("All");
      expect(await screen.findByText("1 reading so far · log another to start a trend")).toBeTruthy();
      expect(screen.queryByText("Could not load measurement history")).toBeNull();
      expect(urls.some((u) => u.searchParams.get("limit") === "50" && !u.searchParams.has("start"))).toBe(true);
    },
  );

  it("opens on the narrowest window holding the newest reading — a 32-day-old one opens at 90D", async () => {
    const urls = serve([reading(1, 32)]);
    renderSeries([reading(1, 32)]);
    await selected("90D");
    // The newest-reading probe is narrowed to this custom series, so a denser sibling (water
    // logged several times a day) can't crowd a lone mood reading out of its newest 50.
    const probe = urls.find((u) => u.searchParams.get("limit") === "50");
    expect(probe?.searchParams.get("custom_metric")).toBe("mood");
  });

  it("draws the lone reading at its date inside the fetched window, titled on the Y axis", async () => {
    serve([reading(1, 32)]);
    renderSeries([reading(1, 32)]);
    await selected("90D");
    const svg = await chartLabel();
    // The fetched window, not a ±12-hour void around the one point: it runs from the
    // 90-day fetch floor through today — named without the 3 % edge pad, which would put its end in
    // the future.
    const w = measurementFetchBounds({preset: "90d"}, "UTC");
    const startMs = w.startMs;
    expect(svg.getAttribute("aria-label")).toContain(
      `1 point, ${formatDate(startMs)} to ${formatDate(w.endExclusiveMs - 1)},`,
    );
    // A unitless custom metric used to have NO Y-axis title (binding axis-label rule).
    const title = svg.querySelector('text[transform^="rotate(-90"]');
    expect(title?.textContent).toBe("Mood");
  });

  it("runs the analytics over the promoted window itself: one raw request, and a summary of the same window", async () => {
    const urls = serve([reading(1, 32)]);
    renderSeries([reading(1, 32)]);
    await selected("90D");
    await chartLabel();
    const floor = measurementFetchBounds({preset: "90d"}, "UTC").start;
    await waitFor(() =>
      expect(
        urls.some((u) => u.pathname.endsWith("/summary") && u.searchParams.get("start") === floor),
      ).toBe(true),
    );
    // The chart's promoted raw read and the analytics read are the SAME query (same window
    // strings), so the page decrypts the window once.
    const raws = urls.filter(
      (u) => u.pathname.endsWith("/measurements") && u.searchParams.get("start") === floor,
    );
    expect(raws).toHaveLength(1);
    expect(raws[0].searchParams.get("end")).toBe(measurementFetchBounds({preset: "90d"}, "UTC").end);
    const summary = urls.find(
      (u) => u.pathname.endsWith("/summary") && u.searchParams.get("start") === floor,
    );
    expect(summary?.searchParams.get("custom_metric")).toBe("mood");
    // No "Analytics cover the last 30 days" note over a window the analytics cover in full.
    expect(screen.queryByText(/Analytics cover the last/)).toBeNull();
  });

  it("says an empty chosen window is empty, names the latest reading, and offers the window that holds it", async () => {
    serve([reading(1, 32)]);
    renderSeries([reading(1, 32)]);
    await selected("90D");
    fireEvent.click(rangeTab("14D"));
    await selected("14D");
    expect(
      await screen.findByText(/^No Mood readings in the last 14 days · latest 4 on /),
    ).toBeTruthy();
    // The nudge is about the SERIES, not the window, so it stays under the empty-window line
    //.
    expect(screen.getByText("1 reading so far · log another to start a trend")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show 90 days" }));
    await selected("90D");
    await chartLabel();
    expect(screen.queryByText(/^No Mood readings/)).toBeNull();
  });

  it("a coverage fallback never claims the chosen window is empty", async () => {
    // 60 days old: inside the auto-fitted 90D window, but outside the 30-day raw fallback the
    // unbuilt cache clamps the chart to. "No Mood readings in the last 90 days" would be false.
    serve([reading(1, 60)], { coverage: { ...COMPLETE, complete: false } });
    renderSeries([reading(1, 60)]);
    await selected("90D");
    expect(await screen.findByText(/Your full history can't be shown right now/)).toBeTruthy();
    expect(screen.queryByText(/^No Mood readings/)).toBeNull();
  });

  it("nudges an editor towards a second reading, with a log button pre-set to the series", async () => {
    serve([reading(1, 32)]);
    renderSeries([reading(1, 32)]);
    expect(await screen.findByText("1 reading so far · log another to start a trend")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "+ Log Mood" }));
    const dialog = await screen.findByRole("dialog");
    // The RAW custom name, never the humanised label — "Mood" would start a second series.
    expect((within(dialog).getByLabelText("Measurement name") as HTMLInputElement).value).toBe(
      "mood",
    );
  });

  it("shows a viewer no nudge at all — logging another is not something they can do", async () => {
    serve([reading(1, 32)]);
    renderSeries([reading(1, 32)], { unit: { ...demoUnit, role: "viewer" } });
    await selected("90D");
    await chartLabel();
    expect(screen.queryByText(/reading so far/)).toBeNull();
    expect(screen.queryByRole("button", { name: "+ Log Mood" })).toBeNull();
  });

  it("gives no nudge when the all-time total isn't known exactly (the probe came back full)", async () => {
    const history = Array.from({ length: 50 }, (_, i) => reading(i, 32 + i));
    serve([reading(0, 32)], { probe: history });
    renderSeries([reading(0, 32)]);
    await selected("90D");
    await chartLabel();
    expect(screen.queryByText(/so far/)).toBeNull();
  });

  it("shows no default/custom badge when the metric has no reference band", async () => {
    serve([reading(1, 32)], { policies: {} });
    renderSeries([reading(1, 32)]);
    expect(await screen.findByText("none set")).toBeTruthy();
    expect(screen.queryByText("default")).toBeNull();
  });

  // User-owned ranges: only a personal range is a range. A non-personal one carries no
  // silent-fallback "default"/"condition" badge; a personal one is tagged "your range".
  it("shows no 'default' or 'condition' badge, and 'your range' only for the person's own range", async () => {
    const hr = reading(1, 2, { metric_type: "heart_rate", custom_metric: null, value: 70 });
    serve([hr], { policies: { heart_rate: GENERAL_HR } });
    renderSeries([hr], { metric: "heart_rate" });
    await screen.findByText(/Reference range:/);
    expect(screen.queryByText("default")).toBeNull();
    expect(screen.queryByText("condition")).toBeNull();
  });

  it("shows 'your range' beside the person's own range", async () => {
    const hr = reading(1, 2, { metric_type: "heart_rate", custom_metric: null, value: 70 });
    serve([hr], { policies: { heart_rate: resolvedBand("bpm", { low: 55, high: 95 }, "Personal target") } });
    renderSeries([hr], { metric: "heart_rate" });
    expect(await screen.findByText("your range")).toBeTruthy();
  });

  it("states a one-sided personal range on the reference-range line, never 'none set'", async () => {
    const hr = reading(1, 2, { metric_type: "heart_rate", custom_metric: null, value: 70 });
    serve([hr], { policies: { heart_rate: resolvedBand("bpm", { high: 100 }, "Personal target") } });
    renderSeries([hr], { metric: "heart_rate" });
    expect(await screen.findByText("≤ 100 bpm")).toBeTruthy();
    expect(screen.queryByText("none set")).toBeNull();
  });

  it("offers 'Choose a range' beside 'none set' when a suggestion exists, opening the editor on it", async () => {
    const hr = reading(1, 2, { metric_type: "heart_rate", custom_metric: null, value: 70 });
    serve([hr], { policies: {}, summaryExtra: { suggested_range: resolvedBand("bpm", { low: 60, high: 100 }) } });
    renderSeries([hr], { metric: "heart_rate" });
    fireEvent.click(await screen.findByRole("button", { name: "Choose a range" }));
    expect((screen.getByLabelText(/^Low/) as HTMLInputElement).value).toBe("60");
    expect(screen.getByRole("button", { name: "Use suggested range" })).toBeTruthy();
  });

  it("offers no 'Choose a range' when nothing is suggested", async () => {
    const hr = reading(1, 2, { metric_type: "heart_rate", custom_metric: null, value: 70 });
    serve([hr], { policies: {}, summaryExtra: { suggested_range: null } });
    renderSeries([hr], { metric: "heart_rate" });
    await screen.findByText("none set");
    expect(screen.queryByRole("button", { name: "Choose a range" })).toBeNull();
  });

  // The header's band and the reference-range line print like a reading,
  // never the stored double ("60.25–100") — the same rule as the tiles, the card and the legend.
  it("prints the band and target like a reading", async () => {
    const hr = reading(1, 2, { metric_type: "heart_rate", custom_metric: null, value: 70 });
    serve([hr], { policies: { heart_rate: resolvedBand("bpm", { low: 60.25, high: 100, target: 72.25 }, "Personal target") } });
    renderSeries([hr], { metric: "heart_rate" });
    expect(await screen.findByText("Your range 60.3–100 bpm")).toBeTruthy();
    expect(screen.getByText("60.3–100 bpm")).toBeTruthy();
    expect(screen.getByText("72.3 bpm")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/60\.25|72\.25/);
  });

  it("renders no analytics column at all for one reading — no stray disclaimer", async () => {
    // The server's hidden tier (one reading, no urgent fact) takes the column with it.
    serve([reading(1, 32)], { policies: {} });
    renderSeries([reading(1, 32)]);
    await selected("90D");
    await chartLabel();
    expect(screen.queryByText(DISCLAIMER)).toBeNull();
    expect(screen.queryByText(/7-day moving average/)).toBeNull();
  });

  it("withholds the moving-average switch and the header trend pill below five readings", async () => {
    const four = [1, 2, 3, 4].map((d) => reading(d, d));
    serve(four, { policies: {} });
    renderSeries(four);
    await screen.findByRole("img", { name: /^Mood over time\. 4 points/ });
    expect(screen.queryByText(/7-day moving average/)).toBeNull();
    // The pill used to show from four points while the panel says patterns start at five.
    expect(screen.queryByText("steady")).toBeNull();
    // The panel itself is at its sparse tier, so the column (and its disclaimer) does render.
    expect(await screen.findByText(DISCLAIMER)).toBeTruthy();
  });

  it("control: five readings get the moving-average switch and the analytics column", async () => {
    const five = [1, 2, 3, 4, 5].map((d) => reading(d, d));
    serve(five, { policies: {} });
    renderSeries(five);
    await screen.findByRole("img", { name: /^Mood over time\. 5 points/ });
    expect(screen.getByText(/7-day moving average/)).toBeTruthy();
    expect(await screen.findByText(DISCLAIMER)).toBeTruthy();
  });

  it("treats a few DENSE buckets as dense — a data-anchored axis and the moving-average switch", async () => {
    // Four days of a 300-a-day series at 1Y: four day buckets holding 1,200 readings, so never
    // promoted. Counting buckets as readings stretched them across a year-wide sparse axis and
    // withheld the switch, as if 1,200 readings were four.
    const days = [4, 3, 2, 1].map((d) => reading(d, d));
    serve(days, { count: 300 });
    renderSeries(days);
    await selected("14D");
    fireEvent.click(rangeTab("1Y"));
    await selected("1Y");
    const svg = await screen.findByRole("img", {
      name: /^Mood over time — daily mean, shaded daily range\. 4 points, /,
    });
    // The axis starts at the first bucket (stamped at its day's UTC midday), not a year ago.
    const first = Date.parse(`${days[0].measured_at.slice(0, 10)}T12:00:00.000Z`);
    expect(svg.getAttribute("aria-label")).toContain(`4 points, ${formatDate(first)} to `);
    expect(screen.getByText(/7-day moving average/)).toBeTruthy();
  });
});

// The "Recent readings (N)" disclosure counted up to 50 but rendered only 12 rows, and
// each row showed the date with no time, so two readings on the same day looked identical.
describe("MeasurementsPage recent readings", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("shows time as well as date, and links to the data table when there are more than 12", async () => {
    // Two weight readings on the SAME day at different times, plus enough to exceed the 12 shown.
    const sameDayA = reading(1, 0, { id: "w-a", custom_metric: null, metric_type: "weight", value: 80, unit: "kg" });
    const sameDayA2 = {
      ...sameDayA,
      id: "w-a2",
      value: 81,
      canonical_value: 81,
      measured_at: new Date(new Date(sameDayA.measured_at).getTime() - 3 * 60 * 60 * 1000).toISOString(),
    } as Measurement;
    const rest = Array.from({ length: 12 }, (_, i) =>
      reading(i + 2, i + 1, { id: `w${i}`, custom_metric: null, metric_type: "weight", value: 82 + i, unit: "kg" }),
    );
    const all = [sameDayA, sameDayA2, ...rest];
    serve(all);
    renderSeries(all, { metric: "weight" });
    fireEvent.click(await screen.findByRole("button", { name: /Recent readings/ }));
    // Scope to the recent-readings rows (each has a Delete button); the row's own text must carry
    // a time so two same-day readings are distinguishable (not just the page-header "Latest ·").
    const delButtons = await screen.findAllByRole("button", { name: "Delete measurement" });
    const rowText = (btn: HTMLElement) => btn.closest("div.flex.items-center.justify-between")?.textContent ?? "";
    expect(delButtons.some((b) => /\d{1,2}:\d{2}/.test(rowText(b)))).toBe(true);
    // With 14 readings but only 12 shown, a "View all in the data table" link appears in the
    // recent section (distinct from the page-header Data table button).
    const viewAll = screen.getByRole("link", { name: /View all|all \d+ readings/i });
    expect(viewAll.getAttribute("href")).toContain("/measurements/table");
  });

  const weighIn = (i: number, daysAgo: number) =>
    reading(i, daysAgo, { id: `w${i}`, custom_metric: null, metric_type: "weight", value: 80, unit: "kg" });

  it("counts the rows it shows, and states the exact total only in the link — opening the table on this series", async () => {
    const all = Array.from({ length: 14 }, (_, i) => weighIn(i, i));
    serve(all);
    renderSeries(all, { metric: "weight" });
    // The label counts the 12 rows rendered — never the 14 fetched.
    fireEvent.click(await screen.findByRole("button", { name: "Recent readings (12)" }));
    const viewAll = await screen.findByRole("link", { name: "View all 14 readings in the data table →" });
    expect(viewAll.getAttribute("href")).toBe("/measurements/table?member=mem_self&metric=weight");
  });

  it("never states the capped probe's size as the total — 3,000 readings are not 'all 50'", async () => {
    const history = Array.from({ length: 50 }, (_, i) => weighIn(i, i));
    serve(history.slice(0, 14), { probe: history });
    renderSeries(history.slice(0, 14), { metric: "weight" });
    fireEvent.click(await screen.findByRole("button", { name: "Recent readings (12)" }));
    const viewAll = await screen.findByRole("link", { name: "View all readings in the data table →" });
    expect(viewAll.getAttribute("href")).toBe("/measurements/table?member=mem_self&metric=weight");
    expect(screen.queryByText(/View all 50/)).toBeNull();
  });
});

// The Measurements page follows the header person switcher but never named whose
// readings were shown.
describe("MeasurementsPage names the person", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("shows 'Readings for <name>' in the page header", async () => {
    serve([reading(1, 1, { custom_metric: null, metric_type: "weight", value: 80, unit: "kg" })]);
    renderSeries([reading(1, 1, { custom_metric: null, metric_type: "weight", value: 80, unit: "kg" })], {
      metric: "weight",
    });
    // demoMembers' self member's display name appears in the header description.
    expect(await screen.findByText(/Readings for /)).toBeTruthy();
  });
});

// The chart-note "when" field was a bare <input type="datetime-local">, which
// renders in the browser locale, bypassing the account's date/time format. It must use the shared
// date + time inputs (which route through the account-formatted control).
describe("MeasurementsPage chart-note time input", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("uses account-formatted date + time inputs, not a bare datetime-local", async () => {
    serve([reading(1, 1, { custom_metric: null, metric_type: "weight", value: 80, unit: "kg" })]);
    renderSeries([reading(1, 1, { custom_metric: null, metric_type: "weight", value: 80, unit: "kg" })], {
      metric: "weight",
    });
    fireEvent.click(await screen.findByRole("button", { name: "Add note" }));
    // No datetime-local anywhere in the note form.
    expect(document.querySelector('input[type="datetime-local"]')).toBeNull();
    // A date field and a time field instead.
    expect(screen.getByLabelText("Note date").getAttribute("type")).toBe("date");
    expect(screen.getByLabelText("Note time").getAttribute("type")).toBe("time");
  });

  it("reads the note's date and time on the account's clock", async () => {
    const weight = reading(1, 1, { custom_metric: null, metric_type: "weight", value: 80, unit: "kg" });
    serve([weight]);
    const create = vi.spyOn(api, "createAnnotation").mockResolvedValue({} as Awaited<ReturnType<typeof api.createAnnotation>>);
    const onceOnly = watchOneRefetch(renderSeries([weight], { metric: "weight" }), "fam_demo", "measurement-annotations");
    setUserFormatPreferences({ country: "NZ", timezone: "Pacific/Auckland" }, { locale: "en-US", timezone: "UTC" });
    try {
      fireEvent.click(await screen.findByRole("button", { name: "Add note" }));
      expect(screen.getByLabelText("Note date")).toHaveProperty("value", today());
      expect(screen.getByLabelText("Note time")).toHaveProperty("value", zonedHhmm(new Date().toISOString()));
      fireEvent.change(screen.getByLabelText("Note date"), { target: { value: "2026-07-02" } });
      fireEvent.change(screen.getByLabelText("Note time"), { target: { value: "01:30" } });
      fireEvent.change(screen.getByLabelText("Note text"), { target: { value: "Started a walk" } });
      fireEvent.click(screen.getByRole("button", { name: "Add" }));
      await waitFor(() => expect(create).toHaveBeenCalled());
      expect(create.mock.calls[0][1].at).toBe("2026-07-01T13:30:00.000Z");
      await onceOnly();
    } finally {
      clearUserFormatPreferences();
    }
  });
});

// Robustness: a custom series a user legitimately names "Constructor" crashed the whole
// Measurements page (seriesLabel threw `key.startsWith is not a function` off the prototype lookup)
// and the ErrorBoundary blanked it. The page must render it as ordinary text.
describe("MeasurementsPage prototype-name custom series", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("renders a series named 'Constructor' as text instead of crashing", async () => {
    const ctor = reading(1, 1, { id: "c1", custom_metric: "Constructor", value: 3 });
    serve([ctor]);
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
    });
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(["measurements", "fam_demo", "mem_self"], { complete: true, readings: [ctor] });
    qc.setQueryData(["metric-ranges", "fam_demo", "mem_self"], []);
    qc.setQueryData(["measurement-annotations", "fam_demo", "mem_self"], []);
    qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
    mount(qc, "/measurements/mem_self?metric=other:Constructor");
    // The page renders (an ErrorBoundary would replace the tablist/heading with an error card).
    expect(await screen.findByRole("heading", { name: "Measurements" })).toBeTruthy();
    expect(screen.queryByText(/Something went wrong/i)).toBeNull();
    expect(screen.getAllByText("Constructor").length).toBeGreaterThan(0);
  });
});

it("asks before it deletes a chart note", async () => {
  const rows = Array.from({ length: 6 }, (_, i) => reading(i, i + 1));
  serve(rows);
  const note = { id: "note-1", member_id: "mem_self", metric_type: "other", custom_metric: "mood",
    label: "New job", noted_at: rows[0].measured_at } as unknown as MeasurementAnnotation;
  const remove = vi.spyOn(api, "deleteAnnotation").mockResolvedValue(undefined as never);
  const onceOnly = watchOneRefetch(renderSeries(rows, { annotations: [note] }), "fam_demo", "measurement-annotations");
  fireEvent.click(await screen.findByRole("button", { name: /delete.*note|remove.*note/i }));
  const dialog = await screen.findByRole("dialog");
  expect(remove).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(remove).toHaveBeenCalledWith("fam_demo", "note-1"));
  await onceOnly();
});

// The active metric is chosen implicitly as "the series with the newest reading" when
// there is no ?metric. Deleting that newest reading moved the page to a DIFFERENT series, so the
// next delete landed on the wrong one. Deleting must latch the series being edited.
describe("MeasurementsPage metric latch on delete", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  const bpNew = reading(1, 0, {
    metric_type: "blood_pressure",
    custom_metric: null,
    value: 120,
    value2: 80,
    unit: "mmHg",
  });
  const bpOld = reading(2, 5, {
    metric_type: "blood_pressure",
    custom_metric: null,
    value: 118,
    value2: 78,
    unit: "mmHg",
  });
  const weight = reading(3, 2, {
    metric_type: "weight",
    custom_metric: null,
    value: 82,
    unit: "kg",
  });

  function serveStateful(initial: Measurement[]) {
    const data = [...initial];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = fetchUrl(input);
      if (init?.method === "DELETE") {
        const id = url.pathname.split("/").pop();
        const i = data.findIndex((m) => m.id === id);
        if (i >= 0) data.splice(i, 1);
        return { ok: true, status: 204, statusText: "No Content", json: async () => ({}) } as unknown as Response;
      }
      const q = url.searchParams;
      if (url.pathname.endsWith("/measurements/daily")) return json({ coverage: COMPLETE, days: [] });
      if (url.pathname.endsWith("/measurements/summary")) return json([]);
      if (url.pathname.endsWith("/measurements/index")) return json({ complete: true, readings: data });
      if (url.pathname.endsWith("/measurements")) {
        const metricType = q.get("metric_type");
        let rows = metricType ? data.filter((m) => m.metric_type === metricType) : data;
        const start = q.get("start");
        if (start) {
          const cut = Date.parse(start.length === 10 ? `${start}T00:00:00Z` : start);
          rows = rows.filter((m) => new Date(m.measured_at).getTime() >= cut);
        }
        return json([...rows].sort((a, b) => b.measured_at.localeCompare(a.measured_at)));
      }
      return new Promise<Response>(() => {});
    });
  }

  it("keeps the deleted reading's series selected instead of jumping to the new newest one", async () => {
    serveStateful([bpNew, bpOld, weight]);
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
    });
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(["measurements", "fam_demo", "mem_self"], { complete: true, readings: [bpNew, bpOld, weight] });
    qc.setQueryData(["metric-ranges", "fam_demo", "mem_self"], []);
    qc.setQueryData(["measurement-annotations", "fam_demo", "mem_self"], []);
    qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
    // No ?metric — the active series is derived from the newest reading (blood pressure).
    mount(qc, "/measurements/mem_self");

    const bpTab = await screen.findByRole("tab", { name: "Blood pressure" });
    await waitFor(() => expect(bpTab.getAttribute("aria-selected")).toBe("true"));
    // The active series was chosen implicitly (no ?metric in the URL).
    expect(new URLSearchParams(lastSearch).get("metric")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Recent readings/ }));
    fireEvent.click((await screen.findAllByRole("button", { name: "Delete measurement" }))[0]);

    // The delete latches the series into the URL, so a refetch that makes weight the newest
    // reading can't move the page off blood pressure.
    await waitFor(() =>
      expect(new URLSearchParams(lastSearch).get("metric")).toBe("blood_pressure"),
    );
    expect(screen.getByRole("tab", { name: "Blood pressure" }).getAttribute("aria-selected")).toBe("true");
  });

  // Mounted with no ?metric, on whatever series holds the newest reading.
  function mountImplicit(index: Measurement[]) {
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
    });
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(["measurements", "fam_demo", "mem_self"], { complete: true, readings: index });
    qc.setQueryData(["metric-ranges", "fam_demo", "mem_self"], []);
    qc.setQueryData(["measurement-annotations", "fam_demo", "mem_self"], []);
    qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
    mount(qc, "/measurements/mem_self");
    return qc;
  }

  // U1, the edit half: moving the newest reading's time behind another series' newest used to
  // switch the page to that series once the edit's refresh landed.
  it("latches the series before an edit, so a refresh that reorders the newest can't switch it", async () => {
    const weightNew = { ...weight, id: "w-new", measured_at: new Date(Date.now() - 3_600_000).toISOString() };
    const bpEarlier = { ...bpOld, id: "bp-earlier", measured_at: new Date(Date.now() - 7_200_000).toISOString() };
    serveStateful([weightNew, bpEarlier]);
    const qc = mountImplicit([weightNew, bpEarlier]);
    const weightTab = await screen.findByRole("tab", { name: "Weight" });
    await waitFor(() => expect(weightTab.getAttribute("aria-selected")).toBe("true"));
    expect(new URLSearchParams(lastSearch).get("metric")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Recent readings/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Edit measurement" }));
    await waitFor(() => expect(new URLSearchParams(lastSearch).get("metric")).toBe("weight"));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // The edit moved the weight reading behind the blood pressure: BP is now the newest.
    act(() => {
      qc.setQueryData(
        ["measurements", "fam_demo", "mem_self"],
        { complete: true, readings: [bpEarlier, { ...weightNew, measured_at: new Date(Date.now() - 10_800_000).toISOString() }] },
      );
    });
    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "Weight" }).getAttribute("aria-selected")).toBe("true"),
    );
    expect(screen.getByRole("tab", { name: "Blood pressure" }).getAttribute("aria-selected")).toBe("false");
  });

  // a health reading is a record — the default ~4 s toast is too short to reach Undo (WCAG
  // 2.2.1), and the copy says the removal is recoverable.
  it("offers Undo for at least 10 seconds, saying the removal can be undone", async () => {
    serveStateful([bpNew, bpOld, weight]);
    const success = vi.spyOn(toast, "success");
    mountImplicit([bpNew, bpOld, weight]);
    fireEvent.click(await screen.findByRole("button", { name: /Recent readings/ }));
    fireEvent.click((await screen.findAllByRole("button", { name: "Delete measurement" }))[0]);
    await waitFor(() => expect(success).toHaveBeenCalled());
    const [message, opts] = success.mock.calls[0] as [string, { duration?: number; action?: { label?: string } }];
    expect(message).toMatch(/you can undo/);
    expect(opts.duration ?? 0).toBeGreaterThanOrEqual(10_000);
    expect(opts.action?.label).toBe("Undo");
  });

  // A double-clicked delete sent two DELETEs; the second 404'd after the first committed.
  it("disables a reading's delete while its DELETE is in flight, and only that reading's", async () => {
    let release = () => {};
    writeGate.hold = new Promise<void>((r) => (release = r));
    try {
      serveStateful([bpNew, bpOld, weight]);
      mountImplicit([bpNew, bpOld, weight]);
      fireEvent.click(await screen.findByRole("button", { name: /Recent readings/ }));
      const [first, second] = (await screen.findAllByRole("button", {
        name: "Delete measurement",
      })) as HTMLButtonElement[];
      fireEvent.click(first);
      await waitFor(() => expect(first.disabled).toBe(true));
      expect(second.disabled).toBe(false);
      release();
      await waitFor(() => expect(first.disabled).toBe(false));
    } finally {
      writeGate.hold = null;
      release();
    }
  });

  // One delete refetched every open measurement view TWICE — the page's own
  // invalidation, then the server's SSE echo of the same change. Counted at the network.
  //
  // The test harness mocks every api MUTATION method (.storybook/vitest.setup.ts), so the DELETE
  // itself never reaches fetch: the write's position in the request log comes from the harness's
  // own mutation log (`__storyMutations`), stamped onto every GET as it happens.
  describe("one refetch per write", () => {
    afterEach(() => setRealtimeStreamLive(false));

    const mutationLog = () =>
      (globalThis as unknown as { __storyMutations: { method: string }[] }).__storyMutations;
    // Each GET, with how many mutations the harness had seen when it went out.
    type Call = { url: string; seq: number };
    function serveCounting(initial: Measurement[]) {
      const calls: Call[] = [];
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = fetchUrl(input);
        calls.push({ url: url.pathname + url.search, seq: mutationLog().length });
        const q = url.searchParams;
        if (url.pathname.endsWith("/measurements/daily")) return json({ coverage: COMPLETE, days: [] });
        if (url.pathname.endsWith("/measurements/summary")) return json([]);
        if (url.pathname.endsWith("/measurements/index")) return json({ complete: true, readings: initial });
        if (url.pathname.endsWith("/measurements")) {
          const metricType = q.get("metric_type");
          let rows = metricType ? initial.filter((m) => m.metric_type === metricType) : initial;
          const start = q.get("start");
          if (start) {
            const cut = Date.parse(start.length === 10 ? `${start}T00:00:00Z` : start);
            rows = rows.filter((m) => new Date(m.measured_at).getTime() >= cut);
          }
          return json([...rows].sort((a, b) => b.measured_at.localeCompare(a.measured_at)));
        }
        return new Promise<Response>(() => {});
      });
      return calls;
    }

    // Until the request log stops growing.
    async function settle(calls: Call[]) {
      let last = -1;
      for (let i = 0; i < 100 && calls.length !== last; i++) {
        last = calls.length;
        await new Promise((r) => setTimeout(r, 20));
      }
    }
    // GET url → how many times it went out after the delete was sent.
    function getsAfterDelete(calls: Call[], base: number) {
      const counts = new Map<string, number>();
      for (const c of calls) if (c.seq > base) counts.set(c.url, (counts.get(c.url) ?? 0) + 1);
      return counts;
    }
    const refetchedTwice = (counts: Map<string, number>) =>
      Object.fromEntries([...counts].filter(([, n]) => n > 1));
    // The page's index read.
    const indexCount = (counts: Map<string, number>) =>
      [...counts].filter(([u]) => u.includes("/measurements/index"))
        .reduce((n, [, c]) => n + c, 0);

    // Mount on blood pressure, let every read land, then delete the newest reading. Returns the
    // client and the mutation-log position the delete is counted after.
    async function openAndDelete(calls: Call[], { echoMidFlight = false } = {}) {
      const qc = new QueryClient({
        defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
      });
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["measurements", "fam_demo", "mem_self"], { complete: true, readings: [bpNew, bpOld, weight] });
      qc.setQueryData(["metric-ranges", "fam_demo", "mem_self"], []);
      qc.setQueryData(["measurement-annotations", "fam_demo", "mem_self"], []);
      qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
      mount(qc, "/measurements/mem_self?metric=blood_pressure");
      setRealtimeStreamLive(true);
      fireEvent.click(await screen.findByRole("button", { name: /Recent readings/ }));
      await screen.findAllByRole("button", { name: "Delete measurement" });
      await settle(calls);
      const base = mutationLog().length;
      if (echoMidFlight) {
        // The server's echo lands while the DELETE is still in flight: fired from inside the
        // (mocked) write call itself, before its response.
        vi.spyOn(mutationLog(), "push").mockImplementation((...items) => {
          const n = Array.prototype.push.apply(mutationLog(), items);
          handleFamilyEvent(qc, "fam_demo", "measurements", true);
          return n;
        });
      }
      fireEvent.click(screen.getAllByRole("button", { name: "Delete measurement" })[0]);
      await waitFor(() =>
        expect(mutationLog().slice(base).map((c) => c.method)).toContain("deleteMeasurement"),
      );
      return { qc, base };
    }

    it("an echo arriving after the response refetches nothing again", async () => {
      const calls = serveCounting([bpNew, bpOld, weight]);
      const { qc, base } = await openAndDelete(calls);
      await waitFor(() => expect(getsAfterDelete(calls, base).size).toBeGreaterThan(0));
      handleFamilyEvent(qc, "fam_demo", "measurements", true);
      await settle(calls);
      const gets = getsAfterDelete(calls, base);
      expect(refetchedTwice(gets)).toEqual({});
      expect(indexCount(gets)).toBe(1);
    });

    it("an echo arriving mid-flight waits for the response, then every view refetches once", async () => {
      const calls = serveCounting([bpNew, bpOld, weight]);
      const { base } = await openAndDelete(calls, { echoMidFlight: true });
      await waitFor(() => expect(getsAfterDelete(calls, base).size).toBeGreaterThan(0));
      await settle(calls);
      const gets = getsAfterDelete(calls, base);
      expect(refetchedTwice(gets)).toEqual({});
      expect(indexCount(gets)).toBe(1);
    });

    it("guard: a further event — someone else's change — still refreshes", async () => {
      const calls = serveCounting([bpNew, bpOld, weight]);
      const { qc, base } = await openAndDelete(calls);
      await waitFor(() => expect(getsAfterDelete(calls, base).size).toBeGreaterThan(0));
      handleFamilyEvent(qc, "fam_demo", "measurements", true);
      await settle(calls);
      expect(indexCount(getsAfterDelete(calls, base))).toBe(1);
      handleFamilyEvent(qc, "fam_demo", "measurements");
      await settle(calls);
      expect(indexCount(getsAfterDelete(calls, base))).toBe(2);
    });
  });
});

// The page's wiring of the shared chart and analytics panel.
describe("MeasurementsPage chart + panel wiring", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
    chartProps.calls = [];
  });

  const weigh = (i: number, daysAgo: number) =>
    reading(i, daysAgo, { id: `w${i}`, metric_type: "weight", custom_metric: null, value: 80 + i / 10, unit: "kg" });
  const note = (at: number): MeasurementAnnotation => ({
    id: "n1",
    member_id: "mem_self",
    metric_type: "weight",
    custom_metric: null,
    at: new Date(at).toISOString(),
    note: "Started insulin",
  });
  const drawnNote = () => document.querySelector("svg g.cursor-pointer > title")?.textContent ?? null;
  const lastChartProps = () => chartProps.calls[chartProps.calls.length - 1];

  // a note made "now" sits after the newest reading, so a window anchored on that reading
  // never drew it.
  it("draws a note dated a minute ago on a 14D raw chart", async () => {
    const six = [1, 2, 3, 4, 5, 6].map((d) => weigh(d, d));
    serve(six);
    renderSeries(six, { metric: "weight", annotations: [note(Date.now() - 60_000)] });
    await selected("14D");
    await screen.findByRole("img", { name: /^Weight over time\. 6 points/ });
    await waitFor(() => expect(drawnNote()).toContain("Started insulin"));
  });

  it("a custom range ending 3 days ago does not reach a note dated now", async () => {
    const eight = [1, 2, 3, 4, 5, 6, 7, 8].map((d) => weigh(d, d));
    serve(eight);
    renderSeries(eight, { metric: "weight", annotations: [note(Date.now() - 60_000)] });
    await selected("14D");
    fireEvent.click(rangeTab("Custom"));
    fireEvent.change(screen.getByLabelText("From date"), { target: { value: localDaysAgo(10) } });
    fireEvent.change(screen.getByLabelText("To date"), { target: { value: localDaysAgo(3) } });
    await screen.findByRole("img", { name: /^Weight over time\. 6 points/ });
    expect(drawnNote()).toBeNull();
  });

  // the recent-readings dot judged a blood pressure on its systolic alone, so 118/95 read as
  // "Within your range" beside a panel calling it stage 2.
  it("does not show a 118/95 recent blood pressure as in range", async () => {
    const bp = reading(1, 1, { metric_type: "blood_pressure", custom_metric: null, value: 118, value2: 95, unit: "mmHg" });
    serve([bp], { policies: { blood_pressure: GENERAL_BP } });
    renderSeries([bp], { metric: "blood_pressure" });
    fireEvent.click(await screen.findByRole("button", { name: /Recent readings/ }));
    const del = await screen.findByRole("button", { name: "Delete measurement" });
    const row = del.closest("div.flex.items-center.justify-between") as HTMLElement;
    expect(within(row).queryByTitle("Within your range")).toBeNull();
    expect(within(row).getByTitle("Above your range")).toBeTruthy();
  });

  it("control: 118/76 is in range", async () => {
    const bp = reading(1, 1, { metric_type: "blood_pressure", custom_metric: null, value: 118, value2: 76, unit: "mmHg" });
    serve([bp], { policies: { blood_pressure: GENERAL_BP } });
    renderSeries([bp], { metric: "blood_pressure" });
    fireEvent.click(await screen.findByRole("button", { name: /Recent readings/ }));
    const del = await screen.findByRole("button", { name: "Delete measurement" });
    const row = del.closest("div.flex.items-center.justify-between") as HTMLElement;
    expect(within(row).getByTitle("Within your range")).toBeTruthy();
  });

  // Review FW-ROW-BAND-UNIT: every row was judged against the band in the unit of the chart
  // window's FIRST reading, so a mg/dL row sat against a mmol/L band.
  it("judges each recent reading in its own unit — 5.5 mmol/L and 100 mg/dL are both in range", async () => {
    const glucose = (i: number, daysAgo: number, value: number, unit: string) =>
      reading(i, daysAgo, { id: `g${i}`, metric_type: "blood_glucose", custom_metric: null, value, unit });
    const both = [glucose(1, 3, 5.5, "mmol/L"), glucose(2, 1, 100, "mg/dL")];
    serve(both, { policies: { blood_glucose: GENERAL_GLUCOSE } });
    renderSeries(both, { metric: "blood_glucose" });
    fireEvent.click(await screen.findByRole("button", { name: /Recent readings/ }));
    expect(await screen.findAllByTitle("Within your range")).toHaveLength(2);
    expect(screen.queryByTitle("Above your range")).toBeNull();
  });

  it("hands the analytics panel the diastolic band, so its range bar judges both values", async () => {
    const five = [1, 2, 3, 4, 5].map((d) =>
      reading(d, d, { id: `b${d}`, metric_type: "blood_pressure", custom_metric: null, value: 118, value2: 70 + d, unit: "mmHg" }),
    );
    serve(five, { policies: { blood_pressure: GENERAL_BP }, summaryExtra: {
      percentages: { below: 0, within: 100, above: 0, denominator: 5, denominator_unit: "readings" }, range_method: "per_reading" } });
    renderSeries(five, { metric: "blood_pressure" });
    expect(
      await screen.findByText(
        "Systolic 90–120 · diastolic 60–80 mmHg. A reading counts as above or below if either value is.",
      ),
    ).toBeTruthy();
  });

  // the true reading count of the window, so a max_points-decimated payload says so.
  it("passes the window's true count to a raw chart whose summary covers the same window", async () => {
    const six = [1, 2, 3, 4, 5, 6].map((d) => weigh(d, d));
    serve(six, { summaryN: 3948, policies: {} });
    renderSeries(six, { metric: "weight" });
    expect(
      await screen.findByRole("img", { name: /^Weight over time\. 3948 readings \(showing 6\)/ }),
    ).toBeTruthy();
  });

  it("never passes it for a cumulative metric — its points are day totals, not a sample", async () => {
    const steps = [1, 2, 3, 4, 5, 6].map((d) =>
      reading(d, d, { id: `s${d}`, metric_type: "steps", custom_metric: null, value: 8000 + d, unit: "steps" }),
    );
    serve(steps, { summaryN: 3000, policies: {} });
    const qc = renderSeries(steps, { metric: "steps" });
    await waitFor(() =>
      expect(
        qc.getQueryCache().findAll({ predicate: (q) => q.queryKey[3] === "summary-scope" && q.queryKey[5] === "steps" })
          .some((q) => q.state.status === "success"),
      ).toBe(true),
    );
    await screen.findByRole("img", { name: /^Steps over time/ });
    expect(lastChartProps().readingCount).toBeUndefined();
  });

  it("leads with the day's total, by its day, and puts the ways to type one in below the chart", async () => {
    const steps = [1, 2, 3, 4, 5, 6].map((d) =>
      reading(d, d, { id: `s${d}`, metric_type: "steps", custom_metric: null, value: 8000 + d, unit: "steps", source: "health_app" }),
    );
    // The server's own sum: the readings on the page may be a few of that day's.
    const { daily_totals, latest } = summaryCase("cumulative_steps");
    serve(steps, { policies: {}, summaryExtra: {
      daily_totals: { ...daily_totals!, last: 9400 }, latest: { ...latest!, measured_at: steps[0].measured_at } } });
    renderSeries(steps, { metric: "steps" });
    const chart = await screen.findByRole("img", { name: /^Steps over time/ });
    expect((await screen.findByText("9,400 steps")).nextElementSibling?.textContent).toBe(formatDate(steps[0].measured_at));
    const several = await screen.findByRole("button", { name: "Enter several readings" });
    expect(chart.compareDocumentPosition(several) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByText(/general guidance, not a diagnosis/)).toBeNull();
  });

  it("leads with the newest reading, named as one, without the day's total", async () => {
    const steps = [1, 2].map((d) =>
      reading(d, d, { id: `s${d}`, metric_type: "steps", custom_metric: null, value: 8000 + d, unit: "steps", source: "health_app" }),
    );
    serve(steps, { policies: {} });
    renderSeries(steps, { metric: "steps" });
    const caption = await screen.findByText(`Latest · ${readingWhen(steps[0])}`);
    expect(caption.previousElementSibling?.textContent).toBe("8,001 steps");
  });

  // mobile-chart.md risk 10: "Show anyway" fetches up to a year raw while the summary still
  // covers the 30-day analytics window — its count is not this payload's.
  it("states the count only when the raw read is the exact window the summary counted", async () => {
    const six = [1, 2, 3, 4, 5, 6].map((d) => weigh(d, d));
    serve(six, { summaryN: 3948, policies: {}, coverage: { ...COMPLETE, complete: false } });
    renderSeries(six, { metric: "weight" });
    await selected("14D");
    fireEvent.click(rangeTab("90D"));
    await selected("90D");
    // The summary answers the exact 90-day window, so the clamped 30-day fallback is
    // not the window it counted — no count…
    await screen.findByRole("img", { name: /^Weight over time\. 6 points/ });
    // …while "Show anyway" reads exactly that window raw, so the count applies.
    fireEvent.click(screen.getByRole("button", { name: "Show anyway" }));
    expect(await screen.findByRole("img", { name: /^Weight over time\. 3948 readings \(showing 6\)/ })).toBeTruthy();
  });
});

// Retained raw observations needing review are not an empty analytics window.
describe("MeasurementsPage excludes unavailable raw inputs before bucket fallback", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
    chartProps.calls = [];
  });

  it.each(["unconvertible", null] as const)(
    "does not substitute older bucket statistics for retained %s raw readings",
    async (canonical_status) => {
      const excluded = reading(1, 1, {
        metric_type: "weight", custom_metric: null, unit: "kg", value: 99999,
        canonical_value: null, canonical_value2: null, canonical_unit: null,
        canonical_status, canonical_version: canonical_status == null ? null : 1,
      });
      const older = reading(2, 60, {
        metric_type: "weight", custom_metric: null, unit: "kg", value: 70,
      });
      // The 1Y chart can display historical dense buckets; the recent raw window contains
      // the retained review observation, so it cannot borrow those older statistics.
      serve([excluded, older], { bucketReadings: [older], count: 3000 });
      const qc = renderSeries([excluded, older], { metric: "weight" });
      await selected("14D");
      fireEvent.click(rangeTab("1Y"));
      await selected("1Y");
      await screen.findByRole("img", { name: /^Weight over time — daily mean, shaded daily range/ });
      await waitFor(() => expect(
        qc.getQueryCache().findAll({ queryKey: ["measurements", "fam_demo", "mem_self", "series"] })
          .some((q) => Array.isArray(q.state.data) && q.state.data.length === 1 && q.state.data[0].id === excluded.id),
      ).toBe(true));
      expect(screen.getByText("Latest unavailable — Unit needs review — excluded from calculations")).toBeTruthy();
      const drawn = chartProps.calls[chartProps.calls.length - 1];
      expect(drawn.grain).toBe("day");
      expect((drawn.data as Measurement[]).map((m) => m.value)).toEqual([70]);
      expect(screen.queryByText("Average")).toBeNull();
      expect(screen.queryByText(DISCLAIMER)).toBeNull();
      // No complete summary for the window: said plainly, never older bucket statistics.
      expect(screen.getByText("Measurement summary unavailable.")).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: /Recent readings/ }));
      expect(await screen.findByText("99,999 kg")).toBeTruthy();
    },
  );
});

describe("MeasurementsPage account window", () => {
  afterEach(() => { cleanup(); setUserTimeZone(undefined); vi.useRealTimers(); vi.restoreAllMocks(); });
  it("includes Auckland today in both the request and real parent chart", async () => {
    vi.useFakeTimers({toFake: ["Date"]}); vi.setSystemTime(new Date("2026-10-15T12:00:00Z"));
    setUserTimeZone("Pacific/Auckland");
    const row = {...demoMeasurements[0], id: "today-auckland", member_id: demoMembers[0].id, metric_type: "weight" as const, measured_at: "2026-10-15T11:30:00Z", value: 70};
    const urls = serve([row]);
    renderPage(demoMembers[0].id);
    await screen.findByRole("tablist", {name: "Metric"});
    fireEvent.click(rangeTab("Custom"));
    fireEvent.change(screen.getByLabelText("From date"), {target: {value: "2026-10-16"}});
    fireEvent.change(screen.getByLabelText("To date"), {target: {value: "2026-10-16"}});
    await waitFor(() => expect(urls.some(u => u.searchParams.get("start") === "2026-10-15T11:00:00.000Z" && u.searchParams.get("end") === "2026-10-16T11:00:00.000Z" && u.searchParams.get("tz") === "Pacific/Auckland")).toBe(true));
    await waitFor(() => expect(chartProps.calls[chartProps.calls.length - 1]).toMatchObject({measurementWindow: {start: "2026-10-15T11:00:00.000Z", end: "2026-10-16T11:00:00.000Z", tz: "Pacific/Auckland"}}));
  });
  it("disables window-dependent requests while a custom date is incomplete", async () => {
    const urls = serve([reading(1, 1)]);
    renderSeries([reading(1, 1)]);
    await chartLabel();
    fireEvent.click(rangeTab("Custom"));
    await act(async () => {});
    const before = urls.length;
    fireEvent.change(screen.getByLabelText("From date"), {target: {value: ""}});
    await act(async () => {});
    expect(urls.slice(before).filter(u => u.pathname.includes("/measurements"))).toEqual([]);
    fireEvent.change(screen.getByLabelText("To date"), {target: {value: "2026-10-16"}});
    await act(async () => {});
    expect(urls.slice(before).filter(u => u.pathname.includes("/measurements"))).toEqual([]);
    expect(screen.getByText("Choose valid measurement dates.")).toBeTruthy();
  });
});

beforeEach(() => setUserTimeZone("UTC"));
afterEach(() => setUserTimeZone(undefined));

// A person whose window holds more than 100,000 readings (a 5-second heart-rate
// device) is refused every UNLIMITED raw read with 422 raw_window_too_large. The page must still
// open on the chart — from hour buckets, with the honest note — never the refusal sentence in the
// chart's place. TWIN: Android MeasurementsRawRefusalTest ↔ iOS MeasurementsScreen.
describe("MeasurementsPage raw window refused", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("opens a dense fortnight on its hour buckets, with the refusal note", async () => {
    const hr = (i: number, daysAgo: number) => reading(i, daysAgo, {
      metric_type: "heart_rate", custom_metric: null, unit: "bpm", value: 70 + i,
    });
    const rows = [hr(1, 3), hr(2, 2), hr(3, 1)];
    const urls: URL[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = fetchUrl(input);
      urls.push(url);
      const q = url.searchParams;
      if (url.pathname.endsWith("/measurements/daily")) {
        return json({
          coverage: COMPLETE,
          days: rows.map((m) => ({
            member_id: m.member_id, metric_type: "heart_rate", custom_metric: null,
            day: m.measured_at.slice(0, 10), grain: q.get("grain"), hour: new Date(m.measured_at).getUTCHours(),
            count: 720, n_total: 720, mean: m.value, min: m.value - 10, max: m.value + 10, first: m.value,
            last: m.value, total: m.value * 720, unit: "bpm", mixed_units: false,
          })),
        });
      }
      if (url.pathname.endsWith("/measurements/summary")) return json([]);
      if (url.pathname.endsWith("/measurements/index")) return json({ complete: false, readings: rows });
      if (url.pathname.endsWith("/measurements")) {
        if (q.get("limit")) return json([...rows].reverse());
        return {
          ok: false,
          status: 422,
          headers: new Headers({ "content-type": "application/json" }),
          json: async () => ({ detail: {
            code: "raw_window_too_large",
            message: "Choose a shorter date range or use hourly or daily views to show this data.",
            max_readings: 100000,
          } }),
        } as Response;
      }
      return new Promise<Response>(() => {});
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(["metric-ranges", "fam_demo", "mem_self"], []);
    qc.setQueryData(["measurement-annotations", "fam_demo", "mem_self"], []);
    qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
    mount(qc, "/measurements/mem_self?metric=heart_rate");
    expect(await screen.findByText("Too many readings to chart individually — showing hourly summaries.")).toBeTruthy();
    expect((await screen.findAllByRole("img", { name: /over time/ })).length).toBeGreaterThan(0);
    expect(screen.queryByText("Choose a shorter date range or use hourly or daily views to show this data.")).toBeNull();
    expect(screen.queryByText("Could not load measurement history")).toBeNull();
    expect(urls.filter((u) => u.pathname.endsWith("/measurements/daily")).map((u) => u.searchParams.get("grain")))
      .toContain("hour");
    // Every raw read names the charted metric: none asks for 90 days of everything.
    expect(urls.filter((u) => u.pathname.endsWith("/measurements") && !u.searchParams.has("metric_type"))).toEqual([]);
  });
});

// Chart launchers hand the displayed unit to the canonical editor, in both modes.
describe("measurement back-entry launchers", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
    localStorage.clear();
  });
  afterEach(() => { vi.useRealTimers(); localStorage.clear(); });

  it.each(["Log measurement", "Enter several readings"])(
    "%s passes the displayed lb unit through to the saved body",
    async (launcher) => {
      localStorage.setItem("mm.unit.weight", "kg");
      const rows = [reading(1, 1, { metric_type: "weight", custom_metric: null, unit: "lb", value: 160 })];
      serve(rows);
      const create = vi.spyOn(api, "createMeasurement").mockResolvedValue({ ...rows[0], id: "new-lb" });
      // The chart shows lb (an imperial account) while this device remembers kg.
      renderSeries(rows, { metric: "weight", onboarding: { ...demoMe.onboarding, measurements: "done" }, user: { unit_system: "imperial" } });
      await screen.findByRole("img", { name: /^Weight over time/ });
      expect(create).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole("button", { name: launcher }));
      expect((screen.getByLabelText("Unit") as HTMLSelectElement).value).toBe("lb");
      const day = launcher === "Enter several readings";
      const fields = day
        ? within(screen.getByRole("group", { name: "Reading 1" }))
        : within(screen.getByRole("dialog"));
      fireEvent.change(fields.getByLabelText("Value"), { target: { value: "160" } });
      if (day) fireEvent.change(fields.getByLabelText("Time"), { target: { value: "08:15" } });
      fireEvent.click(screen.getByRole("button", { name: day ? "Save readings" : "Save" }));
      await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
      expect(create.mock.calls[0][1]).toMatchObject({ member_id: "mem_self", metric_type: "weight", unit: "lb", value: 160 });
    },
  );

  it("offers the importer beside the chart only with the file importer on, for an empty history too", async () => {
    serve([]);
    const qc = renderSeries([], { metric: "weight", onboarding: { ...demoMe.onboarding, measurements: "done" } });
    expect(await screen.findByText("File import isn't available here. You can still enter readings above.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Enter several readings" })).toBeTruthy();
    act(() => qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], { integration_file_import: true }));
    const link = await screen.findByRole("link", { name: "Import readings from a file" });
    expect(link.getAttribute("href")).toBe("/import-data?member=mem_self&metric=weight");
  });
});

describe("a custom series' unit scale", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear(); });
  const rows = [
    ...[1, 2].map((d) => ({ ...reading(d, d), id: `a${d}`, unit: "mg" })),
    ...[3, 4].map((d) => ({ ...reading(d, d), id: `b${d}`, unit: "score" })),
  ];
  let go: NavigateFunction = () => {};
  function Nav() { go = useNavigate(); return null; }
  const scale = async () => (await screen.findByLabelText<HTMLSelectElement>("Unit scale"));
  const open = (url: string, seedMembers = true) => {
    serve(rows);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
    if (seedMembers) qc.setQueryData(["members", "fam_demo"], demoMembers);
    for (const id of ["mem_self", "mem_nora"]) {
      qc.setQueryData(["measurements", "fam_demo", id], { complete: true, readings: rows.map((r) => ({ ...r, member_id: id })) });
      qc.setQueryData(["metric-ranges", "fam_demo", id], []);
      qc.setQueryData(["measurement-annotations", "fam_demo", id], []);
    }
    qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
    mount(qc, url, demoUnit, <Nav />);
    return qc;
  };

  it("survives opening a reading's editor", async () => {
    open("/measurements/mem_self?metric=other:mood");
    const units = [...(await scale()).options].map((o) => o.value);
    expect(units).toHaveLength(2);
    fireEvent.change(await scale(), { target: { value: units[1] } });
    fireEvent.click(await screen.findByRole("button", { name: /Recent readings/ }));
    fireEvent.click((await screen.findAllByRole("button", { name: "Edit measurement" }))[0]);
    await screen.findByRole("dialog");
    expect((screen.getByLabelText<HTMLSelectElement>("Unit scale")).value).toBe(units[1]);
  });

  it.each(["mg", "score"])("survives a reload before the people are read (%s)", async (unit) => {
    const qc = open(`/measurements?metric=other:mood&unit=${unit}`, false);
    act(() => void qc.setQueryData(["members", "fam_demo"], demoMembers));
    expect((await scale()).value).toBe(unit);
  });

  it("leaves the address with the person", async () => {
    open("/measurements/mem_self?metric=other:mood&unit=score");
    expect((await scale()).value).toBe("score");
    act(() => void go("/measurements/mem_nora?metric=other:mood&unit=score"));
    await waitFor(() => expect(lastSearch).not.toContain("unit="));
  });
});
