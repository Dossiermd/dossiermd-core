import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
/**
 * The sweep used to turn every FAILED query into `[]`, and its readiness was
 * `!some(isLoading)` — a REJECTED query is not loading — so an outage read as "nothing needs you".
 * The hook now reports which reads failed (in plain words) and can retry just those; `isReady`
 * (the verdict gate) means every input LANDED, and `settled` means nothing more is coming.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { CalendarEvent, SeriesSummary } from "@/lib/types";
import { summaryCase } from "@/test/measurementSummaryFixtures";
import { useSignalInput, useSignals } from "./useSignals";



vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      listMembers: vi.fn(),
      listEvents: vi.fn(),
      listMeasurements: vi.fn(),
      getMeasurementsDaily: vi.fn(),
      getMeasurementsSummary: vi.fn(),
      listSupplements: vi.fn(),
      listLabPanels: vi.fn(),
      listDocuments: vi.fn(),
    },
  };
});

const daily = (days: unknown[], coverage = { complete: true, rebuilding: false }) => ({ days, coverage }) as never;

const MEMBERS = [{ id: "p1", display_name: "Ada", is_self: true }];

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return <QueryClientProvider client={qc}><ResolvedFlagFixture familyId="fam1">{children}</ResolvedFlagFixture></QueryClientProvider>;
}

/** Every read lands, empty, unless a test says otherwise. */
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.listMembers).mockResolvedValue(MEMBERS as never);
  vi.mocked(api.listEvents).mockResolvedValue([]);
  vi.mocked(api.getMeasurementsDaily).mockResolvedValue(daily([]));
  vi.mocked(api.getMeasurementsSummary).mockResolvedValue([]);
  vi.mocked(api.listSupplements).mockResolvedValue([]);
  vi.mocked(api.listLabPanels).mockResolvedValue(historyPageOf([]));
  vi.mocked(api.listDocuments).mockResolvedValue([]);
});

afterEach(() => {
  cleanup();
});

const daysAgo = (n: number) => {
  const d = new Date();
  d.setDate(d.getDate() - n);
  return d.toISOString().slice(0, 10);
};

/** An appointment nobody resolved, 40 days late — an urgent finding from the calendar alone. */
const overdue = {
  id: "e1",
  member_id: "p1",
  event_type: "appointment",
  title: "Dermatology review",
  scheduled_for: daysAgo(40),
  status: "scheduled",
} as CalendarEvent;

/** A complete server summary: every glucose reading above the delivered target. */
const highGlucose: SeriesSummary = { ...summaryCase("accepted:general"), member_id: "p1" };

const sweep = () => renderHook(() => useSignals("fam1"), { wrapper });

describe("useSignalInput", () => {
  it("names a failed read instead of treating it as empty, and retries only that read", async () => {
    vi.mocked(api.listLabPanels).mockRejectedValue(new Error("boom"));
    const { result } = renderHook(() => useSignalInput("fam1"), { wrapper });
    await waitFor(() => expect(result.current.settled).toBe(true));

    expect(result.current.failed).toEqual(["lab results"]);
    // No verdict over a read that never answered.
    expect(result.current.isReady).toBe(false);
    // The reads that DID succeed still feed the sweep.
    expect(result.current.input).toBeDefined();
    expect(api.listLabPanels).toHaveBeenCalledTimes(1);

    act(() => result.current.retry());
    await waitFor(() => expect(api.listLabPanels).toHaveBeenCalledTimes(2));
    // Healthy queries are left alone.
    expect(api.listEvents).toHaveBeenCalledTimes(1);
    expect(api.listMembers).toHaveBeenCalledTimes(1);
  });

  it("reports the people read failing, with no input to sweep", async () => {
    vi.mocked(api.listMembers).mockRejectedValue(new Error("boom"));
    const { result } = renderHook(() => useSignalInput("fam1"), { wrapper });
    await waitFor(() => expect(result.current.settled).toBe(true));

    expect(result.current.failed).toContain("people");
    expect(result.current.input).toBeUndefined();
  });

  it("lists every failure in query order with the plain-language labels", async () => {
    const boom = new Error("boom");
    vi.mocked(api.listEvents).mockRejectedValue(boom);
    vi.mocked(api.getMeasurementsDaily).mockRejectedValue(boom);
    vi.mocked(api.getMeasurementsSummary).mockRejectedValue(boom);
    vi.mocked(api.listSupplements).mockRejectedValue(boom);
    vi.mocked(api.listLabPanels).mockRejectedValue(boom);
    vi.mocked(api.listDocuments).mockRejectedValue(boom);
    const { result } = renderHook(() => useSignalInput("fam1"), { wrapper });
    await waitFor(() =>
      expect(result.current.failed).toEqual([
        "appointments",
        "readings",
        "reading summaries",
        "medications and supplements",
        "lab results",
        "documents",
        "earlier reading summaries",
      ]),
    );
  });
});

describe("useSignals", () => {
  it("returns what the sweep covered alongside the signals", async () => {
    vi.mocked(api.listLabPanels).mockResolvedValue(historyPageOf([
      {
        id: "l1",
        member_id: "p1",
        panel_type: "lipid",
        panel_name: "Lipid panel",
        collected_on: new Date().toISOString().slice(0, 10),
        results: [{ id: "a", analyte: "LDL", flag: "normal" }],
      },
    ] as never));
    const { result } = sweep();
    await waitFor(() => expect(result.current.coverage.sources).toEqual(["labs"]));

    expect(result.current.signals).toEqual([]);
    expect(result.current.failed).toEqual([]);
    expect(result.current.coverage.byMember.p1).toEqual(["labs"]);
  });

  it("has empty coverage while there is no input", async () => {
    vi.mocked(api.listMembers).mockRejectedValue(new Error("boom"));
    const { result } = sweep();
    await waitFor(() => expect(result.current.settled).toBe(true));

    expect(result.current.coverage.sources).toEqual([]);
    expect(result.current.failed).toEqual(["people"]);
  });
});

describe("useSignals sparklines", () => {
  const glucose = (day: string, mean: number) => ({ member_id: "p1", metric_type: "blood_glucose", custom_metric: null, unit: "mmol/L",
    day, grain: "day", hour: -1, count: 288, mean, min: mean, max: mean, total: mean * 288 });
  const line = (signals: { id: string; spark?: number[] }[]) => signals.find((s) => s.id.startsWith("oor:p1:blood_glucose"))?.spark;

  it("draws them from the day buckets and never reads the raw readings again", async () => {
    vi.mocked(api.getMeasurementsSummary).mockResolvedValue([highGlucose] as never);
    vi.mocked(api.getMeasurementsDaily).mockResolvedValue(daily([glucose(daysAgo(1), 12), glucose(daysAgo(2), 11)]));
    const { result } = sweep();
    await waitFor(() => expect(result.current.isReady).toBe(true));
    expect(line(result.current.signals)).toEqual([11, 12]);
    expect(api.listMeasurements).not.toHaveBeenCalled();
  });

  it("draws nothing from buckets that are still being built", async () => {
    vi.mocked(api.getMeasurementsSummary).mockResolvedValue([highGlucose] as never);
    vi.mocked(api.getMeasurementsDaily).mockResolvedValue(daily([glucose(daysAgo(1), 12), glucose(daysAgo(2), 11)], { complete: false, rebuilding: true }));
    const { result } = sweep();
    await waitFor(() => expect(result.current.isReady).toBe(true));
    expect(line(result.current.signals)).toEqual([]);
  });
});

describe("useSignals over a failed read", () => {
  it("is not ready when the measurements read failed, and names it", async () => {
    vi.mocked(api.getMeasurementsDaily).mockRejectedValue(new Error("network unavailable"));
    const { result } = sweep();
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    // The old gate read `!isLoading` here, which is exactly what let the all-clear through.
    expect(result.current.isReady).toBe(false);
    // …but nothing more is coming, so a "Checking…" state must end.
    expect(result.current.settled).toBe(true);
    expect(result.current.failed).toEqual(["readings"]);
  });

  it("is ready, with nothing failed, only once every read landed", async () => {
    const { result } = sweep();
    await waitFor(() => expect(result.current.isReady).toBe(true));
    expect(result.current.settled).toBe(true);
    expect(result.current.failed).toEqual([]);
  });

  it("retry re-issues only the reads that failed", async () => {
    vi.mocked(api.listLabPanels).mockRejectedValue(new Error("network unavailable"));
    const { result } = sweep();
    await waitFor(() => expect(result.current.failed).toEqual(["lab results"]));
    vi.mocked(api.listLabPanels).mockResolvedValue(historyPageOf([] as never));
    const eventsCalls = vi.mocked(api.listEvents).mock.calls.length;
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.isReady).toBe(true));
    expect(result.current.failed).toEqual([]);
    expect(vi.mocked(api.listEvents).mock.calls.length).toBe(eventsCalls);
  });

  it("keeps the findings whose reads landed when another read failed", async () => {
    vi.mocked(api.listEvents).mockResolvedValue([overdue] as never);
    vi.mocked(api.listDocuments).mockRejectedValue(new Error("network unavailable"));
    const { result } = sweep();
    await waitFor(() => expect(result.current.failed).toEqual(["documents"]));
    // The overdue appointment came from the calendar read, which answered.
    expect(result.current.signals.map((s) => s.id)).toContain("event:e1");
  });

  it("holds measurement findings back until the complete summaries landed", async () => {
    vi.mocked(api.getMeasurementsSummary).mockRejectedValue(new Error("network unavailable"));
    const { result } = sweep();
    await waitFor(() => expect(result.current.failed).toEqual(["reading summaries", "earlier reading summaries"]));
    // Readings alone are drawing input: no measurement verdict without the server summary.
    expect(result.current.signals.filter((s) => s.domain === "measurements")).toEqual([]);
    expect(result.current.coverage.sources).not.toContain("readings");

    vi.mocked(api.getMeasurementsSummary).mockResolvedValue([highGlucose] as never);
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.isReady).toBe(true));
    expect(result.current.signals.some((s) => s.id.startsWith("oor:p1:blood_glucose"))).toBe(true);
  });
});

import {setUserTimeZone} from "@/lib/utils";
import { historyPageOf } from "@/lib/historyPage";
it("captures the signal calendar floor without a device-to-UTC date shift", async () => {
  vi.useFakeTimers({toFake: ["Date"]}); vi.setSystemTime(new Date("2026-10-15T12:00:00Z"));
  setUserTimeZone("Pacific/Auckland");
  try {
    renderHook(() => useSignalInput("f1"), {wrapper});
    // Day buckets are UTC days: one further than the account's today reaches every zone.
    await waitFor(() => expect(api.getMeasurementsDaily).toHaveBeenCalledWith("f1", { grain: "day", start: "2026-10-02", end: "2026-10-17" }));
    // The summaries cover the current and the preceding fourteen Auckland account days.
    await waitFor(() => expect(api.getMeasurementsSummary).toHaveBeenCalledWith("f1", expect.objectContaining({
      tz: "Pacific/Auckland", start: "2026-10-02T11:00:00.000Z", end: "2026-10-16T11:00:00.000Z", hist_bins: 12, agp_slots: 0 })));
    expect(api.getMeasurementsSummary).toHaveBeenCalledWith("f1", expect.objectContaining({
      start: "2026-09-18T12:00:00.000Z", end: "2026-10-02T11:00:00.000Z" }));
  } finally {setUserTimeZone(undefined); vi.useRealTimers();}
});
