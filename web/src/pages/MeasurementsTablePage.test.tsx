import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
// The data-table status pill classifies a reading against its reference band.
// Blood pressure must react to the diastolic band too, and the word set must match the tile's
// (Low / Normal / High — never "Elevated" on one surface and "High" on the other).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { classifyStatus, MeasurementsTablePage } from "./MeasurementsTablePage";
import { handleFamilyEvent, setRealtimeStreamLive } from "@/lib/realtime";
import { METRICS } from "@/lib/schedule";
import type { Measurement, SeriesSummary } from "@/lib/types";
import { summaryForScope, SUMMARY_UNAVAILABLE, type SummaryState } from "@/lib/measurementSummary";
import { resolvedBand, scopeFor, summaryCase } from "@/test/measurementSummaryFixtures";

// The pill classifies a row's own canonical values against the DELIVERED server policy.
const policyFor = (s: SeriesSummary): SummaryState => summaryForScope(s, scopeFor(s));
const bpSummary = summaryCase("bp_components");
const glucoseSummary = summaryCase("complete");
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { passwordHashAccount } from "@/test/accountMode";
import { beforeEach as beforeEachAccountMode } from "vitest";
// These suites describe a password-hash account: the form sends its password as before.
beforeEachAccountMode(() => { passwordHashAccount(); });

const bp = (value: number, value2: number): Measurement =>
  ({
    id: "x",
    member_id: bpSummary.member_id!,
    metric_type: "blood_pressure",
    unit: "mmHg",
    measured_at: "2026-10-10T12:00:00Z",
    value,
    value2, canonical_value:value,canonical_value2:value2,canonical_unit:"mmHg",canonical_status:"ready",canonical_version:1,
    source: "manual",
  }) as Measurement;

describe("classifyStatus", () => {
  const bpPolicy = policyFor(bpSummary);
  it("flags blood pressure high when the diastolic is high (120/130)", () => {
    expect(classifyStatus(bp(120, 130), bpPolicy)?.label).toBe("Above your range");
  });
  it("flags blood pressure high when the systolic is high (150/78)", () => {
    expect(classifyStatus(bp(150, 78), bpPolicy)?.label).toBe("Above your range");
  });
  it("normal blood pressure is Normal (118/76)", () => {
    expect(classifyStatus(bp(118, 76), bpPolicy)?.label).toBe("Within your range");
  });
  it("shows no pill without a delivered policy, never a local default", () => {
    expect(classifyStatus(bp(150, 78), { status: "unavailable", message: SUMMARY_UNAVAILABLE })).toBeNull();
  });
  it("uses the word 'High' (not 'Elevated') for a single-value metric over its band", () => {
    const temperature = {
      ...glucoseSummary, metric_type: "temperature", unit: "°C", profile: [],
      resolved_range: resolvedBand("°C", { low: 36.1, high: 37.2 }),
    } as SeriesSummary;
    const reading = {
      id: "w",
      member_id: temperature.member_id!,
      metric_type: "temperature",
      unit: "°C",
      measured_at: "2026-10-16T12:00:00Z",
      value: 41, canonical_value:41,canonical_unit:"°C",canonical_status:"ready",canonical_version:1,
      source: "manual",
    } as Measurement;
    expect(classifyStatus(reading, policyFor(temperature))?.label).toBe("Above your range");
  });
});

/** `seriesList` answers the table's all-series option pull (max_points) — by default every
 *  reading; the server bounds that pull to 90 days, so an older series can be missing from it. */
function mountTable(url: string, readings: Measurement[], { seriesList }: { seriesList?: Measurement[] } = {}) {
  const urls: URL[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const u = fetchUrl(input);
    urls.push(u);
    const type = u.searchParams.get("metric_type");
    const custom = u.searchParams.get("custom_metric");
    if (u.pathname.endsWith("/measurements/export.csv")) {
      return {
        ok: true,
        status: 200,
        statusText: "OK",
        headers: new Headers({ "content-disposition": 'attachment; filename="measurements.csv"' }),
        blob: async () => new Blob(["measured_at\n"]),
      } as unknown as Response;
    }
    const body = u.pathname.endsWith("/auth/2fa/status") ? {enabled:false} : u.pathname.endsWith("/auth/step-up") ? {step_up_token:"sentinel",expires_at:"2099-01-01T00:00:00Z"} : u.pathname.endsWith("/measurements")
      ? u.searchParams.has("max_points") && seriesList
        ? seriesList
        : readings.filter(
            (m) => (!type || m.metric_type === type) && (!custom || m.custom_metric === custom),
          )
      : [];
    return { ok: true, status: 200, statusText: "OK", json: async () => body } as unknown as Response;
  });
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>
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
          <UnitContext.Provider
            value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}
          ><FeatureFlagProvider>
            <ActiveMemberProvider>
              <Routes>
                <Route path="/measurements/table" element={<MeasurementsTablePage />} />
              </Routes>
            </ActiveMemberProvider>
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return urls;
}

const reading = (id: string, over: Partial<Measurement>): Measurement =>
  ({
    id,
    member_id: "mem_self",
    metric_type: "weight",
    custom_metric: null,
    unit: "kg",
    measured_at: new Date(Date.now() - 86_400_000).toISOString(),
    value: 80,
    value2: null,
    notes: null,
    source: "manual",
    ...over,
  }) as Measurement;

// "View all readings" on the Measurements page and the person card opens the table
// on the series being viewed, via ?metric= (the series key: `weight`, `other:mood`).
describe("MeasurementsTablePage opens on the series in ?metric=", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  const readings = [
    reading("w1", { value: 81 }),
    reading("h1", { metric_type: "heart_rate", unit: "bpm", value: 64 }),
    reading("m1", { metric_type: "other", custom_metric: "mood", unit: null, value: 4 }),
  ];
  const metricFilter = () => screen.getByRole("combobox", { name: "Filter by metric" }) as HTMLSelectElement;

  it("seeds the metric filter from the URL and pages that metric server-side", async () => {
    const urls = mountTable("/measurements/table?member=mem_self&metric=weight", readings);
    await waitFor(() => expect(metricFilter().value).toBe("weight"));
    expect(await screen.findByText("81")).toBeTruthy();
    expect(screen.queryByText("64")).toBeNull();
    await waitFor(() =>
      expect(
        urls.some((u) => u.searchParams.has("offset") && u.searchParams.get("metric_type") === "weight"),
      ).toBe(true),
    );
  });

  it("maps a custom series key to the table's custom-name filter", async () => {
    mountTable("/measurements/table?member=mem_self&metric=other%3Amood", readings);
    await waitFor(() => expect(metricFilter().value).toBe("mood"));
    expect(await screen.findByText("4")).toBeTruthy();
    expect(screen.queryByText("81")).toBeNull();
  });

  it("control: with no ?metric the table shows every metric", async () => {
    mountTable("/measurements/table?member=mem_self", readings);
    expect(await screen.findByText("81")).toBeTruthy();
    expect(screen.getByText("64")).toBeTruthy();
    expect(metricFilter().value).toBe("");
  });

  // Review FW-TABLE-SEED-90D: the option pull is bounded to 90 days, so a series last logged
  // before then is missing from it. The pages were then fetched for EVERY metric and narrowed
  // only in the browser — a dense heart-rate stream buried the seeded series behind page after
  // page of "Load older readings".
  const paged = (urls: URL[]) => urls.filter((u) => u.searchParams.has("offset"));
  const heartOnly = [reading("h1", { metric_type: "heart_rate", unit: "bpm", value: 64 })];

  it("pages a seeded built-in metric server-side even when the series list lacks it", async () => {
    const urls = mountTable("/measurements/table?member=mem_self&metric=weight", readings, {
      seriesList: heartOnly,
    });
    expect(await screen.findByText("81")).toBeTruthy();
    const pages = paged(urls);
    expect(pages.length).toBeGreaterThan(0);
    expect(pages.every((u) => u.searchParams.get("metric_type") === "weight")).toBe(true);
  });

  it("pages a seeded custom series by its name server-side when the series list lacks it", async () => {
    const urls = mountTable("/measurements/table?member=mem_self&metric=other%3Amood", readings, {
      seriesList: heartOnly,
    });
    expect(await screen.findByText("4")).toBeTruthy();
    const pages = paged(urls);
    expect(pages.length).toBeGreaterThan(0);
    for (const u of pages) {
      expect(u.searchParams.get("metric_type")).toBe("other");
      expect(u.searchParams.get("custom_metric")).toBe("mood");
    }
  });
});

// Review FW-TABLE-EXPORT-CUSTOM: "Export these" sent the filter KEY as metric_type — for a custom
// series that is its name, which the closed MetricType enum rejects with a 422.
describe("MeasurementsTablePage export follows the filter", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  const readings = [
    reading("w1", { value: 81 }),
    reading("m1", { metric_type: "other", custom_metric: "mood", unit: null, value: 4 }),
  ];
  const isMetricType = (v: string | null) => METRICS.some((x) => x.value === v);

  it("cancelling identity proof sends no CSV request or download", async () => {
    const publish = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:csv");
    const urls = mountTable("/measurements/table?member=mem_self&metric=weight", readings);
    fireEvent.click(await screen.findByRole("button", { name: /Export these/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(urls.some(u => u.pathname.endsWith("/export.csv"))).toBe(false);
    expect(publish).not.toHaveBeenCalled();
  });

  async function exportUrl(url: string, seriesList?: Measurement[]) {
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:csv");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    // The download link's click would navigate, which jsdom doesn't implement.
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const urls = mountTable(url, readings, { seriesList });
    fireEvent.click(await screen.findByRole("button", { name: /Export these/ }));
    await userEvent.type(await screen.findByLabelText("Current password"),"secret");
    await userEvent.click(screen.getByRole("button",{name:"Confirm"}));
    await waitFor(() => expect(urls.some((u) => u.pathname.endsWith("/export.csv"))).toBe(true));
    return urls.find((u) => u.pathname.endsWith("/export.csv"))!;
  }

  it("exports a custom series as metric_type=other plus its name — never the name as a type", async () => {
    const u = await exportUrl("/measurements/table?member=mem_self&metric=other%3Amood");
    expect(u.searchParams.get("metric_type")).toBe("other");
    expect(u.searchParams.get("custom_metric")).toBe("mood");
  });

  it("still sends a valid type when the series list lacks the custom series", async () => {
    const u = await exportUrl("/measurements/table?member=mem_self&metric=other%3Amood", []);
    expect(isMetricType(u.searchParams.get("metric_type"))).toBe(true);
    expect(u.searchParams.get("custom_metric")).toBe("mood");
  });

  it("control: a built-in metric exports as its own type, with no custom name", async () => {
    const u = await exportUrl("/measurements/table?member=mem_self&metric=weight");
    expect(u.searchParams.get("metric_type")).toBe("weight");
    expect(u.searchParams.has("custom_metric")).toBe(false);
  });
});

// The Source column and its filter printed the raw enum ("manual", "health_app")
// where every other surface says "Manual" / "Health app".
describe("MeasurementsTablePage humanises the source", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows 'Manual' in the Source column and humanised filter options with raw values", async () => {
    mountTable("/measurements/table?member=mem_self", [
      reading("w1", { value: 81 }),
      reading("w2", { value: 82, source: "health_app", source_app: "Fitbit" }),
    ]);
    const cell = await screen.findByText("81");
    const row = cell.closest("tr") as HTMLElement;
    expect(within(row).getByText("Manual")).toBeTruthy();
    expect(within(row).queryByText("manual")).toBeNull();
    const synced = (await screen.findByText("82")).closest("tr") as HTMLElement;
    expect(within(synced).getByText("Health app · Fitbit")).toBeTruthy();
    const source = screen.getByRole("combobox", { name: "Filter by source" });
    const options = [...source.querySelectorAll("option")].map((o) => [o.value, o.textContent]);
    expect(options).toEqual([
      ["", "All sources"],
      ["health_app", "Health app"],
      ["manual", "Manual"],
    ]);
  });
});

// A delete (or an add, or an edit) from the Data table refetched every open
// measurement view twice — the page's own invalidation, then the server's SSE echo of the same
// change. The table's writes go through the shared own-write path, so the echo is absorbed.
describe("MeasurementsTablePage one refetch per write", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    setRealtimeStreamLive(false);
  });

  const row = (id: string, daysAgo: number): Measurement =>
    ({
      id,
      member_id: "mem_self",
      metric_type: "weight",
      unit: "kg",
      measured_at: new Date(Date.now() - daysAgo * 86_400_000).toISOString(),
      value: 80 + daysAgo,
      value2: null,
      notes: null,
      source: "manual",
    }) as Measurement;

  it("a delete's echo does not refetch the table a second time", async () => {
    const urls: URL[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = fetchUrl(input);
      urls.push(url);
      const body = url.pathname.endsWith("/measurements") ? [row("a", 1), row("b", 2)] : [];
      return { ok: true, status: 200, statusText: "OK", json: async () => body } as unknown as Response;
    });
    const qc = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
    });
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/measurements/table?member=mem_self"]}>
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
            <UnitContext.Provider
              value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}
            ><FeatureFlagProvider>
              <ActiveMemberProvider>
                <Routes>
                  <Route path="/measurements/table" element={<MeasurementsTablePage />} />
                </Routes>
              </ActiveMemberProvider>
            </FeatureFlagProvider></UnitContext.Provider>
          </AuthContext.Provider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    setRealtimeStreamLive(true);
    // The table's paged raw read: limit + offset.
    const pages = () => urls.filter((u) => u.searchParams.has("offset")).length;
    fireEvent.click((await screen.findAllByRole("button", { name: "Delete" }))[0]);
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(pages()).toBe(1));
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(pages()).toBe(2));
    handleFamilyEvent(qc, "fam_demo", "measurements");
    await new Promise((r) => setTimeout(r, 50));
    expect(pages()).toBe(2);
  });
});

it("measurement_status_and_value_sort_use_checked_values", async () => {
  const glucose=(id:string,value:number,canonical_value:number,unit:string)=>reading(id,{metric_type:"blood_glucose",measured_at:"2026-10-16T08:15:00Z",unit,value,canonical_value,canonical_value2:null,canonical_unit:"mmol/L",canonical_status:"ready",canonical_version:1});
  const rows=[glucose("mg",90.091,5,"mg/dL"),glucose("high",12,12,"mmol/L"),glucose("low",3.9,3.9,"mmol/L")];
  const policy = policyFor(glucoseSummary);
  const own = (m: Measurement) => ({ ...m, member_id: glucoseSummary.member_id!, measured_at: "2026-10-16T12:00:00Z" });
  expect(classifyStatus(own(rows[0]), policy)?.label).toBe("Within your range");
  expect(classifyStatus(own(rows[0]), policy)?.label).toBe(classifyStatus(own(glucose("same",5,5,"mmol/L")), policy)?.label);
  mountTable("/measurements/table?member=mem_self&metric=blood_glucose",rows);
  const header=await screen.findByRole("columnheader",{name:/Value/});
  fireEvent.click(header); fireEvent.click(header);
  const bodyRows=screen.getAllByRole("row").slice(1);
  expect(bodyRows.map(r=>within(r).getAllByRole("cell")[2].textContent?.trim())).toEqual(["3.9","90.091","12"]);
  cleanup(); vi.restoreAllMocks();
});
