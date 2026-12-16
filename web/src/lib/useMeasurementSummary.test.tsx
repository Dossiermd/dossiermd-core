// The live summary query adapter. One complete summary per exact scope, selected by
// person/series/unit, validated by summaryForScope; options are part of the request and key.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { summaryCase, scopeFor } from "@/test/measurementSummaryFixtures";
import type { SeriesSummary } from "./types";
import {
  selectScopeSummary, SUMMARY_AGP_SLOTS, SUMMARY_HIST_BINS, summaryScope, summaryScopeKey, summaryUnitFor,
  useMeasurementSummary, visibleSpanScope,
} from "./useMeasurementSummary";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{children}</QueryClientProvider>
);

describe("summary scope helpers", () => {
  it("uses the canonical unit for a known metric and the exact subseries unit for a custom one", () => {
    expect(summaryUnitFor("blood_glucose", "mg/dL")).toBe("mmol/L");
    expect(summaryUnitFor("other", "L")).toBe("L");
    expect(summaryUnitFor("other", null)).toBe("");
    expect([SUMMARY_HIST_BINS, SUMMARY_AGP_SLOTS]).toEqual([12, 48]);
  });

  it("selects the response series by person, series and exact unit", () => {
    const water = summaryCase("cumulative_uneven");
    const scope = scopeFor(water);
    const other = { ...water, unit: "mL" } as SeriesSummary;
    expect(selectScopeSummary([other, water], scope)).toBe(water);
    expect(selectScopeSummary([other], scope)).toBeNull();
    expect(selectScopeSummary([{ ...water, member_id: "x" } as SeriesSummary], scope)).toBeNull();
  });

  it("keys every option, so analytics and label requests never share a cache entry", () => {
    const s = summaryCase("complete");
    const labels = scopeFor(s, { agpSlots: 0 });
    const analytics = scopeFor(s, { agpSlots: 48 });
    expect(summaryScopeKey("f1", labels)).not.toEqual(summaryScopeKey("f1", analytics));
  });

  it("spans a group's oldest to newest account dates", () => {
    const rows = [
      { member_id: "p1", metric_type: "weight", custom_metric: null, unit: "kg", measured_at: "2026-10-10T08:00:00Z" },
      { member_id: "p1", metric_type: "weight", custom_metric: null, unit: "kg", measured_at: "2026-10-16T08:00:00Z" },
    ] as never;
    const scope = visibleSpanScope(rows, "UTC")!;
    expect([scope.window.start, scope.window.end, scope.unit, scope.agpSlots]).toEqual(
      ["2026-10-10T00:00:00.000Z", "2026-10-17T00:00:00.000Z", "kg", 0]);
  });
});

describe("useMeasurementSummary", () => {
  it("asks once with the scope's options and validates the answer", async () => {
    const s = summaryCase("complete");
    const read = vi.spyOn(api, "getMeasurementsSummary").mockResolvedValue([s]);
    const scope = scopeFor(s);
    const { result } = renderHook(() => useMeasurementSummary("f1", scope), { wrapper });
    await waitFor(() => expect(result.current.state.status).toBe("ready"));
    expect(read).toHaveBeenCalledTimes(1);
    expect(read.mock.calls[0][1]).toMatchObject({ member_id: s.member_id, metric_type: "blood_glucose",
      start: s.window_start, end: s.window_end_exclusive, tz: s.tz, hist_bins: 12, agp_slots: 48 });
    expect(read.mock.calls[0][1]).not.toHaveProperty("max_points");
  });

  it("is unavailable when the answer is another window, never a placeholder", async () => {
    const s = summaryCase("complete");
    vi.spyOn(api, "getMeasurementsSummary").mockResolvedValue([{ ...s, window_end_exclusive: "2026-10-16T22:00:00Z" }]);
    const { result } = renderHook(() => useMeasurementSummary("f1", scopeFor(s)), { wrapper });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.state.status).toBe("unavailable");
  });

  it("does not ask without a scope", () => {
    const read = vi.spyOn(api, "getMeasurementsSummary");
    const { result } = renderHook(() => useMeasurementSummary("f1", null), { wrapper });
    expect(result.current.state.status).toBe("unavailable");
    expect(read).not.toHaveBeenCalled();
    expect(summaryScope("p1", "steps", null, null, scopeFor(summaryCase("cumulative_steps")).window).unit).toBe("steps");
  });
});
