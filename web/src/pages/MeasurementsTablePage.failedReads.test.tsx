import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { api, NetworkError, sessionEpoch } from "@/lib/api";
import type { Measurement, Member } from "@/lib/types";
import { resolvedBand, summaryResponseFor } from "@/test/measurementSummaryFixtures";
import { MeasurementsTablePage } from "./MeasurementsTablePage";

/**
 * Failed reads on the measurements table. Queries do not retry, so a REJECTED read is not loading: a failed
 * people read left the person `""`, the readings query disabled (so forever `isPending`) and the
 * table skeleton on screen for good; a failed readings read said "No readings match."; and a
 * failed person-range read classified every reading against the built-in default band instead of
 * the person's own override.
 */
let globalMember = "";
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", name: "Doe", role: "owner" } }),
}));
vi.mock("@/providers/AuthProvider", async original => ({ ...await original<typeof import("@/providers/AuthProvider")>(), useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({
    activeMemberId: globalMember,
    adoptMember: () => {},
    setPageNavigator: () => {},
  }),
}));
vi.mock("@/components/AddMeasurementDialog", () => ({ AddMeasurementDialog: () => null }));
// The bulk-download step-up prompt has its own suites (recentAuth/RecentAuthDialog); here the
// boundary passes straight through so the CSV request's window can be asserted.
vi.mock("@/lib/useRecentAuth", () => ({
  RecentAuthBoundary: ({ children }: { children: unknown }) => children,
  useRecentAuth: () => ({
    run: (action: unknown, perform: (token: string, action: unknown, valid: () => boolean) => unknown) =>
      perform("step-up", action, () => true),
  }),
}));
vi.mock("@/components/EditMeasurementDialog", () => ({ EditMeasurementDialog: () => null }));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      listMembers: vi.fn(),
      listMeasurements: vi.fn(),
      listMetricRanges: vi.fn(),
      getMeasurementOutliers: vi.fn(),
      getMeasurementsSummary: vi.fn(),
    },
  };
});

const jane = { id: "m1", display_name: "Jane Doe", is_self: true, user_id: "u1" } as Member;
/** 70 bpm: inside the built-in 60–100 band, so "Normal" can only come from that default. */
const reading = {
  id: "r1",
  member_id: "m1",
  metric_type: "heart_rate",
  custom_metric: null,
  value: 70, canonical_value:70,canonical_value2:null,canonical_unit:"bpm",canonical_status:"ready",canonical_version:1,
  value2: null,
  unit: "bpm",
  source: "manual",
  notes: null,
  measured_at: "2026-09-20T08:00:00Z",
} as Measurement;

function page() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  client.setQueryData(["feature-flags", "u1", sessionEpoch(), "f1"], {});
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/measurements/table"]}>
        <FeatureFlagProvider><MeasurementsTablePage /></FeatureFlagProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  globalMember = "m1";
  vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
  vi.mocked(api.listMeasurements).mockResolvedValue([reading] as never);
  vi.mocked(api.listMetricRanges).mockResolvedValue([] as never);
  vi.mocked(api.getMeasurementOutliers).mockResolvedValue([] as never);
  // A row's status comes from the server-resolved policy of its summary scope.
  vi.mocked(api.getMeasurementsSummary).mockImplementation(async (_family, opts) => {
    const url = new URL("http://test/measurements/summary");
    for (const [k, v] of Object.entries(opts ?? {})) if (v != null) url.searchParams.set(k, String(v));
    return summaryResponseFor(url, { heart_rate: resolvedBand("bpm", { low: 60, high: 100 }) }) as never;
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("MeasurementsTablePage over failed reads", () => {
  it("offers Try again when the people read failed, instead of a skeleton that never ends", async () => {
    globalMember = "";
    vi.mocked(api.listMembers).mockRejectedValue(new Error("network unavailable"));
    page();
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.getByText(/We can't tell you about the people in this household yet/)).toBeTruthy();

    vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
    await userEvent.click(retry);
    expect(await screen.findByText("Heart rate", { selector: "td" })).toBeTruthy();
  });

  it("does not say 'No readings match' when the readings read failed", async () => {
    vi.mocked(api.listMeasurements).mockRejectedValue(new Error("network unavailable"));
    page();
    expect(await screen.findByText(/We can't tell you about this person's readings yet/)).toBeTruthy();
    expect(screen.queryByText(/No readings match/)).toBeNull();
  });

  it("says 'No readings match' once the readings read landed empty", async () => {
    vi.mocked(api.listMeasurements).mockResolvedValue([] as never);
    page();
    expect(await screen.findByText(/No readings match/)).toBeTruthy();
  });

  it("does not classify a reading against a local default band when its summary policy failed", async () => {
    vi.mocked(api.getMeasurementsSummary).mockRejectedValue(new Error("network unavailable"));
    page();
    const cell = await screen.findByText("Heart rate", { selector: "td" });
    const row = cell.closest("tr")!;
    expect(within(row).queryByText("Within your range")).toBeNull();
  });

  it("classifies the reading once its summary policy landed", async () => {
    page();
    const cell = await screen.findByText("Heart rate", { selector: "td" });
    expect(await within(cell.closest("tr")!).findByText("Within your range")).toBeTruthy();
  });
});

describe("MeasurementsTablePage 'Load older readings'", () => {
  it("aFailedOlderPageIsSaid", async () => {
    // A full first page (PAGE = 100) means there may be older ones; the second page fails.
    const firstPage = Array.from({ length: 100 }, (_, i) => ({
      ...reading,
      id: `r${i}`,
      measured_at: new Date(Date.UTC(2026, 8, 20, 8) - i * 60_000).toISOString(),
    }));
    vi.mocked(api.listMeasurements).mockImplementation(async (_f, params) => {
      if (params?.offset) throw new NetworkError();
      return firstPage as never;
    });
    page();
    await userEvent.click(await screen.findByRole("button", { name: /Load older readings/ }));

    expect(await screen.findByText(/Couldn't load older readings/)).toBeTruthy();
    // What was already on screen is unchanged.
    expect(screen.getAllByText("Heart rate", { selector: "td" }).length).toBe(100);
    expect(screen.getByText("100 readings loaded")).toBeTruthy();

    // Try again re-requests the older page.
    const calls = vi.mocked(api.listMeasurements).mock.calls.length;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await vi.waitFor(() =>
      expect(vi.mocked(api.listMeasurements).mock.calls.length).toBeGreaterThan(calls),
    );
    expect(vi.mocked(api.listMeasurements).mock.lastCall?.[1]?.offset).toBe(100);
  });
});

import {setUserTimeZone} from "@/lib/utils";
it("shares the Jump-to boundary across list, unusual readings and CSV", async () => {
  setUserTimeZone("Asia/Kathmandu");
  const exportRead = vi.spyOn(api, "exportMeasurementsCsv").mockImplementation(() => new Promise(() => {}));
  try {
    page();
    await screen.findByText("Heart rate", {selector: "td"});
    fireEvent.change(screen.getByLabelText("Jump to"), {target: {value: "2026-10-16"}});
    await vi.waitFor(() => expect(api.listMeasurements).toHaveBeenCalledWith("f1", expect.objectContaining({end: "2026-10-16T18:15:00.000Z", tz: "Asia/Kathmandu"})));
    await vi.waitFor(() => expect(api.getMeasurementOutliers).toHaveBeenCalledWith("f1", expect.objectContaining({end: "2026-10-16T18:15:00.000Z", tz: "Asia/Kathmandu"})));
    fireEvent.click(screen.getByRole("button", {name: "Export CSV"}));
    await vi.waitFor(() => expect(exportRead).toHaveBeenCalledWith("f1", expect.objectContaining({end: "2026-10-16T18:15:00.000Z", tz: "Asia/Kathmandu"}), {stepUpToken: "step-up"}));
  } finally {setUserTimeZone(undefined);}
});

it("refuses a five-digit Jump-to year inline instead of crashing the page", async () => {
  page();
  await screen.findByText("Heart rate", {selector: "td"});
  const calls = vi.mocked(api.listMeasurements).mock.calls.length;
  // A date input accepts years past 9999; the measurement resolver throws on them.
  fireEvent.change(screen.getByLabelText("Jump to"), {target: {value: "20261-01-01"}});
  expect((await screen.findByRole("alert")).textContent).toBe("Choose a valid date.");
  expect(screen.getByRole("button", {name: "Export CSV"}).hasAttribute("disabled")).toBe(true);
  expect(vi.mocked(api.listMeasurements).mock.calls.slice(calls).some(([, p]) => p?.end?.startsWith("20261"))).toBe(false);
  fireEvent.change(screen.getByLabelText("Jump to"), {target: {value: "2026-10-16"}});
  await vi.waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
});
