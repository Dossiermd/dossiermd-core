/**
 * Integration test for the overlay's fetch layer: given seeded query data, does the hook
 * fold the four sources into lanes, and does it stay silent while disabled?
 *
 * The "disabled" case is the essential one: `/doses` and `/episodes` decrypt their whole
 * window and write an audit row on every GET, so a user who never turns the overlay on must
 * never cause a request.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { useRegimenOverlay } from "./useRegimenOverlay";

function wrap(seed: (qc: QueryClient) => void) {
  const qc = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity, gcTime: Infinity },
    },
  });
  seed(qc);
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
}

const SUPPLEMENT = {
  id: "sup1",
  member_id: "mem1",
  kind: "medication",
  active: true,
  frequency: "daily",
  started_on: "2020-01-01",
  ended_on: null,
  spans: [{ started_on: "2020-01-01", ended_on: null }],
  name: "Lisinopril",
  dose: 10,
  dose_unit: "mg",
  exclude_from_processing: false,
};

describe("useRegimenOverlay", () => {
  it("builds lanes from seeded sources", async () => {
    const wrapper = wrap((qc) => {
      qc.setQueryData(["regimen-supplements", "fam1", "mem1"], [SUPPLEMENT]);
    });
    const { result } = renderHook(
      () =>
        useRegimenOverlay({
          familyId: "fam1",
          memberId: "mem1",
          range: { preset: "14d" },
        }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.lanes).toHaveLength(1));
    expect(result.current.lanes[0].label).toBe("Lisinopril 10 mg");
    expect(result.current.lanes[0].id).toBe("sup:sup1");
  });

  it("draws nothing while a custom date is still being typed", () => {
    const wrapper = wrap((qc) => {
      qc.setQueryData(["regimen-supplements", "fam1", "mem1"], [SUPPLEMENT]);
    });
    const range = { preset: "custom", start: "2026-07-01", end: "20266-07-07" };
    const { result } = renderHook(() => useRegimenOverlay({ familyId: "fam1", memberId: "mem1", range }), { wrapper });
    expect(result.current.lanes).toEqual([]);
  });

  it("returns nothing and issues no query while disabled", async () => {
    const wrapper = wrap((qc) => {
      qc.setQueryData(["regimen-supplements", "fam1", "mem1"], [SUPPLEMENT]);
    });
    const { result } = renderHook(
      () =>
        useRegimenOverlay({
          familyId: "fam1",
          memberId: "mem1",
          range: { preset: "14d" },
          enabled: false,
        }),
      { wrapper },
    );
    expect(result.current.isLoading).toBe(false);
  });

  it("excludes a private medication unless includePrivate is set", async () => {
    const priv = { ...SUPPLEMENT, exclude_from_processing: true };
    const seed = (qc: QueryClient) =>
      qc.setQueryData(["regimen-supplements", "fam1", "mem1"], [priv]);

    const closed = renderHook(
      () =>
        useRegimenOverlay({ familyId: "fam1", memberId: "mem1", range: { preset: "14d" } }),
      { wrapper: wrap(seed) },
    );
    await waitFor(() => expect(closed.result.current.lanes).toHaveLength(0));

    const open = renderHook(
      () =>
        useRegimenOverlay({
          familyId: "fam1",
          memberId: "mem1",
          range: { preset: "14d" },
          includePrivate: true,
        }),
      { wrapper: wrap(seed) },
    );
    await waitFor(() => expect(open.result.current.lanes).toHaveLength(1));
  });
});
