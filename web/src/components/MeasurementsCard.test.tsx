import { measurementFetchBounds } from "@/lib/timeRange";
import { api, sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
/**
 * The person-page Measurements card's sparse-series wiring:
 * it opens on the narrowest window holding the series' newest reading, its chart spans the window
 * actually fetched when it holds only a few readings, a unitless custom series gets a Y-axis
 * title, and the header trend reads only from SPARSE_READINGS readings.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { handleFamilyEvent, setRealtimeStreamLive } from "@/lib/realtime";
import { measurementReadsKey } from "@/lib/tileSeries";
import type { Me, Measurement } from "@/lib/types";
import { formatDate, formatDateTime, setUserTimeZone } from "@/lib/utils";
import { MeasurementsCard } from "./MeasurementsCard";
import type { ResolvedRange } from "@/lib/measurementSummary";
import { resolvedBand, summaryResponseFor } from "@/test/measurementSummaryFixtures";

// Holds the card's own writes until a test releases them (null = no hold, the default), so a test
// can look at the card WHILE a write is in flight — the harness's mocked api answers at once.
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

const DAY = 86_400_000;
const self = demoMembers[0];

function reading(i: number, daysAgo: number, custom = "mood"): Measurement {
  return {
    id: `r${i}`,
    member_id: self.id,
    metric_type: "other",
    custom_metric: custom,
    measured_at: new Date(Date.now() - daysAgo * DAY).toISOString(),
    value: 4, canonical_status:"custom",canonical_version:1,
    value2: null,
    unit: null,
    notes: null,
    source: "manual",
  };
}

const COMPLETE = { complete: true, rebuilding: false, truncated: false, version: 1 };

/**
 * The card's chart fetches answer with the readings in their window (and custom series): raw
 * reads with the readings, the rollup endpoint (90D and wider) with one bucket of `count` per
 * reading. Every URL asked for is returned.
 */
function serve(readings: Measurement[], { count = 1, policies = {} }: { count?: number; policies?: Partial<Record<string, ResolvedRange>> } = {}) {
  const urls: URL[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = fetchUrl(input);
    urls.push(url);
    const q = url.searchParams;
    const start = q.get("start");
    const rows = readings.filter(
      (m) =>
        (!start || Date.parse(m.measured_at) >= Date.parse(start.length === 10 ? `${start}T00:00:00Z` : start)) &&
        (!q.get("custom_metric") || m.custom_metric === q.get("custom_metric")),
    );
    const ok = (body: unknown) =>
      ({ ok: true, status: 200, json: async () => body }) as unknown as Response;
    if (url.pathname.endsWith("/measurements/daily")) {
      return ok({
        coverage: COMPLETE,
        days: rows.map((m) => ({
          member_id: m.member_id,
          metric_type: m.metric_type,
          custom_metric: m.custom_metric,
          day: m.measured_at.slice(0, 10),
          grain: q.get("grain") ?? "day",
          hour: q.get("grain") === "hour" ? new Date(m.measured_at).getUTCHours() : -1,
          count,
          mean: m.value,
          min: m.value,
          max: m.value,
          first: m.value,
          last: m.value,
          total: m.value * count,
          unit: m.unit,
          mixed_units: false,
        })),
      });
    }
    // Complete summaries carry the server-resolved policy the card and rows read.
    if (url.pathname.endsWith("/measurements/summary")) return ok(summaryResponseFor(url, policies));
    if (url.pathname.endsWith("/measurements")) return ok(rows);
    return new Promise<Response>(() => {});
  });
  return urls;
}

const rangeTab = (name: string) => screen.getByRole("tab", { name });
const selected = (name: string) =>
  waitFor(() => expect(rangeTab(name).getAttribute("aria-selected")).toBe("true"));

/** Mounts the card for `user` (the signed-in account); `rerenderAs` swaps the account in place,
 *  as a Settings change to the account's /me does. */
function renderCard(index: Measurement[] | null, user: Me = demoMe) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  if (index) qc.setQueryData(measurementReadsKey("fam_demo", self.id, true), { days: [], latest: null, raw: index });
  qc.setQueryData(["metric-ranges", "fam_demo", self.id], []);
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  const tree = (account: Me) => (
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthContext.Provider
          value={{
            user: account,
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
            value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}
          ><FeatureFlagProvider>
            <MeasurementsCard familyId="fam_demo" member={self} />
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>
  );
  const view = render(tree(user));
  return { qc, rerenderAs: (account: Me) => view.rerender(tree(account)) };
}

afterEach(() => {
  vi.useRealTimers();
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("MeasurementsCard sparse series", () => {
  it("spans the fetched window around a lone reading, with a Y-axis title for a unitless series", async () => {
    serve([reading(1, 5)]);
    renderCard([reading(1, 5)]);
    const svg = await screen.findByRole("img", { name: /^Mood over time\. 1 point,/ });
    // The card's 14-day fetch floor to now — not a ±12-hour void around the point, and named
    // without the 3 % edge pad, which would put its end in the future.
    const w = measurementFetchBounds({preset: "14d"}, "UTC");
    const startMs = w.startMs;
    expect(svg.getAttribute("aria-label")).toContain(
      `1 point, ${formatDate(startMs)} to ${formatDate(w.endExclusiveMs - 1)},`,
    );
    expect(svg.querySelector('text[transform^="rotate(-90"]')?.textContent).toBe("Mood");
  });

  it("opens on the narrowest window holding the newest reading — a 32-day-old one opens at 90D", async () => {
    // Today-anchored at 14D, the card read "Latest 4" over "No readings in this range." — the
    // original bug. Fitted from the card's own 90-day index, floor 14D.
    const urls = serve([reading(1, 32)]);
    renderCard([reading(1, 32)]);
    await selected("90D");
    await screen.findByRole("img", { name: /^Mood over time\. 1 point,/ });
    expect(screen.queryByText("No readings in this range.")).toBeNull();
    // The chart read the 90-day window (promoted from its one-reading buckets).
    const raws = urls.filter((u) => u.pathname.endsWith("/measurements"));
    expect(raws.map((u) => u.searchParams.get("start"))).toContain(measurementFetchBounds({preset: "90d"}, "UTC").start);
  });

  it("never snaps a fitted window back when a reading is logged", async () => {
    serve([reading(1, 32)]);
    const { qc } = renderCard([reading(1, 32)]);
    await selected("90D");
    // Logging today's reading refreshes the index; the fit already happened for this series, so
    // the older reading the window was widened for stays in view.
    act(() => {
      qc.setQueryData(measurementReadsKey("fam_demo", self.id, true), { days: [], latest: null, raw: [reading(2, 0), reading(1, 32)] });
    });
    expect(await screen.findByText("Recent readings (2)")).toBeTruthy();
    expect(rangeTab("90D").getAttribute("aria-selected")).toBe("true");
  });

  it("fits once per series, and a chip pick sticks across a series change", async () => {
    serve([reading(1, 5), reading(2, 32, "stress")]);
    renderCard([reading(1, 5), reading(2, 32, "stress")]);
    await selected("14D"); // mood, the newest series: 5 days old
    const metric = screen.getByRole("combobox", { name: "Metric to chart" });
    // No pick yet: a new series is fitted for itself.
    fireEvent.change(metric, { target: { value: "other:stress" } });
    await selected("90D");
    fireEvent.change(metric, { target: { value: "other:mood" } });
    await selected("14D");
    // A pick is the user's: switching series no longer re-fits.
    fireEvent.click(rangeTab("30D"));
    await selected("30D");
    fireEvent.change(metric, { target: { value: "other:stress" } });
    await screen.findByText("Stress over time");
    expect(rangeTab("30D").getAttribute("aria-selected")).toBe("true");
    expect(rangeTab("90D").getAttribute("aria-selected")).toBe("false");
  });

  it("gives a few DENSE buckets their data-anchored axis, never the sparse window", async () => {
    // Four days of a 300-a-day series at 1Y: 1,200 readings in four day buckets, never promoted.
    const days = [4, 3, 2, 1].map((d) => reading(d, d));
    serve(days, { count: 300 });
    renderCard(days);
    await selected("14D");
    fireEvent.click(rangeTab("1Y"));
    const svg = await screen.findByRole("img", {
      name: /^Mood over time — daily mean, shaded daily range\. 4 points, /,
    });
    const first = Date.parse(`${days[0].measured_at.slice(0, 10)}T12:00:00.000Z`);
    expect(svg.getAttribute("aria-label")).toContain(`4 points, ${formatDate(first)} to `);
  });

  it("shows no header trend below five readings — the panel says patterns start at five", async () => {
    const four = [1, 2, 3, 4].map((d) => reading(d, d));
    serve(four);
    renderCard(four);
    await screen.findByRole("img", { name: /^Mood over time\. 4 points/ });
    expect(screen.queryByText("steady")).toBeNull();
  });

  it("shows no sampled header trend at any count", async () => {
    const five = [1, 2, 3, 4, 5].map((d) => reading(d, d));
    serve(five);
    renderCard(five);
    await screen.findByRole("img", { name: /^Mood over time\. 5 points/ });
    expect(screen.queryByText("steady")).toBeNull();
  });
});

// The card's recent-reading rows had drifted from the Measurements page's — date only,
// "Recent readings (N)" over 8 rows, no data-table link, no in-range dot. They are now the one
// shared row.
describe("MeasurementsCard recent readings", () => {
  it("shows date AND time on each row, counts the rows it shows, and links to the table on this series", async () => {
    const ten = Array.from({ length: 10 }, (_, i) => reading(i, i));
    serve(ten);
    renderCard(ten);
    fireEvent.click(await screen.findByRole("button", { name: "Recent readings (8)" }));
    // Two readings on the same day must be distinguishable.
    expect(await screen.findByText(formatDateTime(ten[0].measured_at))).toBeTruthy();
    // The card's index is a bounded window, so its size is never an exact total.
    const viewAll = screen.getByRole("link", { name: "View all readings in the data table →" });
    expect(viewAll.getAttribute("href")).toBe(
      `/measurements/table?member=${self.id}&metric=other%3Amood`,
    );
  });

  it("judges a blood pressure on both values — 118/95 is out of range", async () => {
    const bp: Measurement = {
      ...reading(1, 1),
      metric_type: "blood_pressure",
      custom_metric: null,
      value: 118,
      value2: 95,
      unit: "mmHg", canonical_status:"ready",canonical_version:1,canonical_value:118,canonical_value2:95,canonical_unit:"mmHg",
    };
    serve([bp], { policies: { blood_pressure: resolvedBand("mmHg", { low: 90, high: 120, value2_low: 60, value2_high: 80 }) } });
    renderCard([bp]);
    fireEvent.click(await screen.findByRole("button", { name: "Recent readings (1)" }));
    expect(await screen.findByTitle("Above your range")).toBeTruthy();
    expect(screen.queryByTitle("Within your range")).toBeNull();
  });

  // Review FW-ROW-BAND-UNIT: every row was judged against ONE band, in the unit of the index's
  // oldest reading — so recent mg/dL glucose readings sat against a mmol/L band and read "Out of
  // range" while the data table called them Normal. Each row is judged in its own unit.
  it("judges each reading in its own unit — 5.5 mmol/L and 100 mg/dL are both in range", async () => {
    const glucose = (i: number, daysAgo: number, value: number, unit: string): Measurement => ({
      ...reading(i, daysAgo),
      metric_type: "blood_glucose",
      custom_metric: null,
      value,
      unit, canonical_status:"ready",canonical_version:1,canonical_value:unit==="mg/dL"?value/18.0182:value,canonical_value2:null,canonical_unit:"mmol/L",
    });
    const index = [glucose(1, 10, 5.5, "mmol/L"), glucose(2, 1, 100, "mg/dL")];
    serve(index, { policies: { blood_glucose: resolvedBand("mmol/L", { low: 3.9, high: 7.8 }) } });
    renderCard(index);
    fireEvent.click(await screen.findByRole("button", { name: "Recent readings (2)" }));
    expect(await screen.findAllByTitle("Within your range")).toHaveLength(2);
    expect(screen.queryByTitle("Above your range")).toBeNull();
  });

  it("disables a reading's delete while its DELETE is in flight", async () => {
    let release = () => {};
    writeGate.hold = new Promise<void>((r) => (release = r));
    try {
      serve([reading(1, 2), reading(2, 1)]);
      renderCard([reading(1, 2), reading(2, 1)]);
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
});

// A delete refetched the card's views twice — its own invalidation, then the server's
// echo of the same change. It now goes through the shared own-write path: every measurement view
// of the family refreshes once, and the echo is absorbed.
describe("MeasurementsCard one refetch per write", () => {
  afterEach(() => setRealtimeStreamLive(false));

  it("a delete refreshes the family's measurement views once, echo included", async () => {
    const urls = serve([reading(1, 2), reading(2, 1)]);
    const { qc } = renderCard([reading(1, 2), reading(2, 1)]);
    qc.setQueryData(["measurements", "fam_demo", "dashboard-probe"], []);
    setRealtimeStreamLive(true);
    fireEvent.click(await screen.findByRole("button", { name: /Recent readings/ }));
    const isIndex = (u: URL) =>
      u.pathname.endsWith("/measurements") &&
      u.searchParams.get("max_points") === "1000" &&
      !u.searchParams.has("metric_type");
    fireEvent.click((await screen.findAllByRole("button", { name: "Delete measurement" }))[0]);
    await waitFor(() => expect(urls.filter(isIndex)).toHaveLength(1));
    expect(qc.getQueryState(["measurements", "fam_demo", "dashboard-probe"])?.isInvalidated).toBe(true);
    handleFamilyEvent(qc, "fam_demo", "measurements");
    await new Promise((r) => setTimeout(r, 50));
    expect(urls.filter(isIndex)).toHaveLength(1);
  });
});

it("lists a dense series' own newest readings, without reading 90 days of every reading", async () => {
  const rows = Array.from({ length: 10 }, (_, i) => reading(i, i));
  const urls = serve(rows, { count: 2000 });
  const served = vi.mocked(globalThis.fetch).getMockImplementation()!;
  vi.mocked(globalThis.fetch).mockImplementation(async (input, init) =>
    fetchUrl(input).pathname.endsWith("/measurements/latest")
      ? ({ ok: true, status: 200, json: async () => [rows[0]] }) as unknown as Response
      : served(input, init));
  renderCard(null);

  expect(await screen.findByRole("button", { name: "Recent readings (8)" })).toBeTruthy();
  const raw = urls.filter((u) => u.pathname.endsWith("/measurements"));
  expect(raw.filter((u) => !u.searchParams.has("metric_type"))).toEqual([]);
  expect(raw.some((u) => u.searchParams.get("limit") === "50")).toBe(true);
});

it("drops a deleted reading from the list although the refresh of the newest readings failed", async () => {
  const rows = Array.from({ length: 4 }, (_, i) => reading(i, i));
  let deleted = false;
  serve(rows, { count: 2000 });
  const served = vi.mocked(globalThis.fetch).getMockImplementation()!;
  vi.mocked(globalThis.fetch).mockImplementation(async (input, init) => {
    const url = fetchUrl(input);
    if (url.pathname.endsWith("/measurements/latest")) {
      if (deleted) throw new TypeError("offline");
      return ({ ok: true, status: 200, json: async () => [rows[0]] }) as unknown as Response;
    }
    return served(input, init);
  });
  const { qc } = renderCard(null);
  expect(await screen.findByRole("button", { name: "Recent readings (4)" })).toBeTruthy();

  deleted = true;
  rows.shift();
  await qc.invalidateQueries({ queryKey: ["measurements", "fam_demo"] });
  expect(await screen.findByRole("button", { name: "Recent readings (3)" })).toBeTruthy();
});

it("shows a corrected newest reading although the refresh of the recent list failed", async () => {
  const rows = [810, 80, 79].map((value, i) => ({ ...reading(i, i), value }));
  let corrected = false;
  serve(rows, { count: 2000 });
  const served = vi.mocked(globalThis.fetch).getMockImplementation()!;
  vi.mocked(globalThis.fetch).mockImplementation(async (input, init) => {
    const url = fetchUrl(input);
    if (url.pathname.endsWith("/measurements/latest"))
      return ({ ok: true, status: 200, json: async () => [rows[0]] }) as unknown as Response;
    if (corrected && url.searchParams.get("limit") === "50") throw new TypeError("offline");
    return served(input, init);
  });
  const { qc } = renderCard(null);
  await waitFor(() => expect(document.body.textContent).toContain("810"));

  corrected = true;
  rows[0] = { ...rows[0], value: 81 };
  await qc.invalidateQueries({ queryKey: ["measurements", "fam_demo"] });
  await waitFor(() => expect(document.body.textContent).not.toContain("810"));
  expect(document.body.textContent).toContain("81");
});

it("retains all-excluded observations without claiming no readings", async () => {
  vi.useFakeTimers({toFake:["Date"]}); vi.setSystemTime(new Date("2026-10-18T12:00:00Z"));
  const excluded={...reading(1,1),metric_type:"blood_glucose" as const,custom_metric:null,value:999,unit:"cups",canonical_status:"unconvertible",canonical_value:null,canonical_value2:null,canonical_unit:null,canonical_version:1};
  serve([excluded]);renderCard([excluded]);
  expect(await screen.findByText("Measurement calculations unavailable — retained readings need review.")).toBeTruthy();
  expect(screen.queryByText("No readings in this range.")).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"Recent readings (1)"}));
  expect(screen.getByText("999 cups")).toBeTruthy();
  expect(screen.getByText("Unit needs review — excluded from calculations")).toBeTruthy();
});

it("latest and chart share the selected visible custom unit", async () => {
  vi.useFakeTimers({toFake:["Date"]});vi.setSystemTime(new Date("2026-10-18T12:00:00Z"));
  const rows=[{...reading(1,30),unit:"A",value:2},{...reading(2,1),unit:"B",value:100}];
  serve(rows);renderCard(rows);
  expect(await screen.findByLabelText("Unit scale")).toHaveProperty("value","B");
  expect(screen.getByText("100 B")).toBeTruthy();
  expect(screen.queryByText("2 A")).toBeNull();
});

// An imperial account reads its latest figure and chart in lb.
const kg = (i: number, value: number) => ({...reading(i, i), metric_type: "weight" as const, custom_metric: null,
  value, unit: "kg", canonical_value: value, canonical_value2: null, canonical_unit: "kg", canonical_status: "ready", canonical_version: 1});
const imperial: Me = { ...demoMe, unit_system: "imperial" };

it("shows the latest figure and chart axis in the account's display unit", async () => {
  vi.useFakeTimers({toFake:["Date"]});vi.setSystemTime(new Date("2026-10-18T12:00:00Z"));
  const rows = [kg(2, 80), kg(1, 70)];
  serve(rows); renderCard(rows, imperial);
  expect(await screen.findByText("154.3 lb")).toBeTruthy();
  await waitFor(() => expect(document.body.textContent).toContain("Weight (lb)"));
  expect(document.body.textContent).toContain("154.3 lb · ");
  expect(screen.queryByText("70 kg")).toBeNull();
  fireEvent.click(screen.getByRole("button",{name:"Recent readings (2)"}));
  expect(screen.getByText("70 kg")).toBeTruthy();
});

// The card reads the account from AuthContext, so changing the unit system
// in Settings (a new /me) re-renders it in the new unit — no module preference to wait for.
it("re-renders in the new unit when the account's unit system changes", async () => {
  vi.useFakeTimers({toFake:["Date"]});vi.setSystemTime(new Date("2026-10-18T12:00:00Z"));
  const rows = [kg(2, 80), kg(1, 70)];
  serve(rows);
  const { rerenderAs } = renderCard(rows, { ...demoMe, unit_system: "metric" });
  expect(await screen.findByText("70 kg")).toBeTruthy();
  await waitFor(() => expect(document.body.textContent).toContain("Weight (kg)"));
  rerenderAs(imperial);
  expect(await screen.findByText("154.3 lb")).toBeTruthy();
  await waitFor(() => expect(document.body.textContent).toContain("Weight (lb)"));
  expect(screen.queryByText("70 kg")).toBeNull();
});

// The card's range line and its chart legend print the converted band like a
// reading — a US account reads 3.9–7.8 mmol/L as "70.3–140.5 mg/dL", never 70.27098–140.54196.
it("rounds the converted reference band on the card and its chart legend", async () => {
  vi.useFakeTimers({toFake:["Date"]});vi.setSystemTime(new Date("2026-10-18T12:00:00Z"));
  const glucose = (i: number, value: number) => ({...reading(i, i), metric_type: "blood_glucose" as const, custom_metric: null,
    value, unit: "mmol/L", canonical_value: value, canonical_value2: null, canonical_unit: "mmol/L", canonical_status: "ready", canonical_version: 1});
  const rows = [glucose(2, 5.5), glucose(1, 6)];
  serve(rows, { policies: { blood_glucose: resolvedBand("mmol/L", { low: 3.9, high: 7.8 }) } });
  renderCard(rows, { ...demoMe, country: "US", unit_system: "imperial" });
  expect(await screen.findByText("range 70.3–140.5 mg/dL")).toBeTruthy();
  await waitFor(() => expect(document.body.textContent).toContain("your range 70.3–140.5 mg/dL"));
  expect(document.body.textContent).not.toMatch(/70\.27/);
});

// A one-sided personal range is still a range: the caption states its edge, never "no range set".
it("states a high-only personal range instead of 'no range set'", async () => {
  vi.useFakeTimers({toFake:["Date"]});vi.setSystemTime(new Date("2026-10-18T12:00:00Z"));
  const glucose = (i: number, value: number) => ({...reading(i, i), metric_type: "blood_glucose" as const, custom_metric: null,
    value, unit: "mmol/L", canonical_value: value, canonical_value2: null, canonical_unit: "mmol/L", canonical_status: "ready", canonical_version: 1});
  const rows = [glucose(2, 12), glucose(1, 6)];
  serve(rows, { policies: { blood_glucose: resolvedBand("mmol/L", { high: 10 }, "Personal target") } });
  renderCard(rows);
  expect(await screen.findByText("range ≤ 180.2 mg/dL · your range")).toBeTruthy();
  expect(screen.queryByText(/no range set/)).toBeNull();
});

beforeEach(() => setUserTimeZone("UTC"));
afterEach(() => setUserTimeZone(undefined));

// The card's launcher hands its charted unit and raw custom name to the editor.
describe("MeasurementsCard back-entry unit", () => {
  const weight = (): Measurement => ({
    ...reading(1, 1), metric_type: "weight", custom_metric: null, value: 160, unit: "lb",
    canonical_value: 72.5747792, canonical_value2: null, canonical_unit: "kg", canonical_status: "ready", canonical_version: 1,
  } as Measurement);

  it("uses the charted lb over a remembered kg and saves lb", async () => {
    localStorage.setItem("mm.unit.weight", "kg");
    const rows = [weight()];
    serve(rows);
    const create = vi.spyOn(api, "createMeasurement").mockResolvedValue({ ...rows[0], id: "new" });
    renderCard(rows, { ...demoMe, unit_system: "imperial" } as Me);
    fireEvent.click(await screen.findByRole("button", { name: /Log measurement/ }));
    expect((screen.getByLabelText("Unit") as HTMLSelectElement).value).toBe("lb");
    fireEvent.change(within(screen.getByRole("dialog")).getByLabelText("Value"), { target: { value: "160" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(create.mock.calls[0][1]).toMatchObject({ metric_type: "weight", unit: "lb", value: 160 });
  });

  it("keeps a custom series' raw name and charted unit over a remembered one", async () => {
    localStorage.setItem("mm.unit.other", "mg/dL");
    const rows = [{ ...reading(1, 1, "Ketones & AM"), unit: "mmol/L", value: 1.2 }];
    serve(rows);
    renderCard(rows);
    await screen.findByRole("img", { name: /over time/ }); // the charted unit scale is known
    fireEvent.click(await screen.findByRole("button", { name: /Log measurement/ }));
    expect(screen.getByLabelText("Measurement name")).toHaveProperty("value", "Ketones & AM");
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "mmol/L");
  });

  it("opens an unitless custom chart unitless, not on the remembered unit", async () => {
    localStorage.setItem("mm.unit.other", "mg/dL");
    const rows = [reading(1, 1, "mood")];
    serve(rows);
    renderCard(rows);
    fireEvent.click(await screen.findByRole("button", { name: /Log measurement/ }));
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "");
  });
});

// The card's editor offers the importer exactly when the file-import flag is on.
it.each([[true, 1], [false, 0]])("the card's day sheet offers the importer only with the flag (%s)", async (on, links) => {
  const rows = [reading(1, 1, "mood")];
  serve(rows);
  const { qc } = renderCard(rows);
  act(() => qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], on ? { integration_file_import: true } : {}));
  fireEvent.click(await screen.findByRole("button", { name: /Log measurement/ }));
  fireEvent.click(screen.getByRole("button", { name: "Enter several readings" }));
  expect(screen.queryAllByRole("button", { name: "Import readings from a file" })).toHaveLength(links);
  expect(screen.queryAllByText("File import isn't available here. You can still enter readings above.")).toHaveLength(1 - links);
});
