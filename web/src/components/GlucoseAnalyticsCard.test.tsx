/**
 * The glucose card asks for ONE complete canonical summary of the exact selected window
 * (mmol/L, AGP 48) and renders it in the account's display unit. The old unit-guessing request
 * (client cut-points in a guessed stored unit, then a corrective re-fetch) is gone: the server
 * owns the canonical lane, the target and every figure.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Me, Member } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { demoMe } from "../../.storybook/withApp";
import { summaryResponseFor, resolvedBand } from "@/test/measurementSummaryFixtures";
import { setUserTimeZone } from "@/lib/utils";
import { GlucoseAnalyticsCard } from "./GlucoseAnalyticsCard";

const state = vi.hoisted(() => ({
  listMeasurements: vi.fn(),
  getMeasurementsSummary: vi.fn(),
}));

vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: { listMeasurements: state.listMeasurements, getMeasurementsSummary: state.getMeasurementsSummary },
  };
});

const member = { id: "person-1", display_name: "Alice", is_self: true } as Member;
const auth = (user: Me) => ({
  user, loading: false, sessionUnverified: false, login: async () => null,
  completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {},
});
const TARGET = resolvedBand("mmol/L", { low: 3.9, high: 10 }, "Condition-based target");

/** Answer each summary request for exactly the scope it asked for. */
function answerScopes() {
  state.getMeasurementsSummary.mockImplementation((_family: string, opts: Record<string, string | number>) => {
    const url = new URL("http://test/measurements/summary");
    for (const [k, v] of Object.entries(opts)) if (v != null) url.searchParams.set(k, String(v));
    const [row] = summaryResponseFor(url, { blood_glucose: TARGET });
    return Promise.resolve([{ ...row, n: 5, analytics_tier: "full", percentages: { below: 0, within: 75, above: 25, denominator: 3600, denominator_unit: "seconds" } }]);
  });
}

let client: QueryClient;
function renderCard(user: Me = demoMe, range = { preset: "14d" as const }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client = qc;
  return render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={auth(user)}>
        <GlucoseAnalyticsCard familyId="family-1" member={member} range={range} onRangeChange={() => {}} />
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  state.listMeasurements.mockResolvedValue([{ id: "m1", value: 110, unit: "mg/dL" }]);
  answerScopes();
});
afterEach(() => setUserTimeZone(undefined));

describe("GlucoseAnalyticsCard", () => {
  it("asks once for the canonical scope, without client cut-points, whatever unit the latest reading used", async () => {
    renderCard();
    await screen.findByText(/Condition-based target/);
    await new Promise((r) => setTimeout(r, 50));
    expect(state.getMeasurementsSummary).toHaveBeenCalledTimes(1);
    const opts = state.getMeasurementsSummary.mock.calls[0][1];
    expect(opts).toMatchObject({ member_id: "person-1", metric_type: "blood_glucose", hist_bins: 12, agp_slots: 48 });
    expect(opts).not.toHaveProperty("bands");
    expect(opts).not.toHaveProperty("threshold_unit");
  });

  it("renders the delivered target in the account's display unit", async () => {
    renderCard({ ...demoMe, country: "US", unit_system: "imperial" });
    expect(await screen.findByText("Condition-based target 70.3–180.2 mg/dL")).toBeTruthy();
    expect(screen.getAllByText("75%").length).toBeGreaterThan(0);
  });

  it("renders nothing for a person who does not track glucose", async () => {
    state.listMeasurements.mockResolvedValue([]);
    const { container } = renderCard();
    await waitFor(() => expect(state.listMeasurements).toHaveBeenCalled());
    expect(container.textContent).toBe("");
    expect(state.getMeasurementsSummary).not.toHaveBeenCalled();
    state.listMeasurements.mockRejectedValue(new Error("offline"));
    await client.refetchQueries();
    expect(container.textContent).toBe("");
  });

  it("says so when glucose can't be read, and keeps the figures when only a refresh fails", async () => {
    renderCard();
    await screen.findByText(/Condition-based target/);
    state.listMeasurements.mockRejectedValue(new Error("offline"));
    state.getMeasurementsSummary.mockRejectedValue(new Error("offline"));
    await client.refetchQueries();
    expect(screen.getByText(/Condition-based target/)).toBeTruthy();
    expect(screen.queryByText("Could not load glucose analytics")).toBeNull();
    client.clear();
    renderCard();
    expect(await screen.findByText("Could not load glucose analytics")).toBeTruthy();
  });
});

it("captures the account-zone interval in glucose requests", async () => {
  setUserTimeZone("Asia/Kathmandu");
  renderCard(demoMe, { preset: "custom", start: "2026-10-16", end: "2026-10-16" } as never);
  await waitFor(() => expect(state.getMeasurementsSummary).toHaveBeenCalledWith("family-1", expect.objectContaining({
    start: "2026-10-15T18:15:00.000Z", end: "2026-10-16T18:15:00.000Z", tz: "Asia/Kathmandu" })));
});
