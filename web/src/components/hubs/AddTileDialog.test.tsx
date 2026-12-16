import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { demoMe, demoUnit } from "../../../.storybook/withApp";
import { api, ApiError } from "@/lib/api";
import type { TileDraft } from "@/lib/hubEditor";
import { resetOfflineState } from "@/lib/offlineState";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { AddTileDialog } from "./AddTileDialog";
import { HubTileView } from "./HubTileView";

vi.mock("@/lib/api", async (original) => original<typeof import("@/lib/api")>());
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-16T12:00:00Z")); });
afterEach(() => { vi.useRealTimers(); cleanup(); vi.restoreAllMocks(); resetOfflineState(); });
function mountAddTile(initial: TileDraft | null, flags: Record<string, boolean> | null = { hub_builder: true, trigger_finder: true }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
  if (flags) qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], flags);
  else vi.spyOn(api, "featureFlags").mockImplementation(() => new Promise(() => {}));
  render(<QueryClientProvider client={qc}><MemoryRouter><AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} }}>
    <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}><FeatureFlagProvider>
      <AddTileDialog open onOpenChange={() => {}} familyId="fam_demo" memberId="mem_self" window={{ preset: null, start: "2026-10-01T00:00:00Z", end: "2026-10-16T12:00:00Z" }} existingIds={[]} initial={initial} allowAnalysis onSubmit={() => {}} renderPreview={(tile, result, loading, timeZone, failed) => <HubTileView tile={tile} result={result} loading={loading} timeZone={timeZone} failed={failed} memberId="mem_self" />} />
    </FeatureFlagProvider></UnitContext.Provider></AuthContext.Provider></MemoryRouter></QueryClientProvider>);
  return qc;
}
it("distinguishes pending, failed and successfully empty editor data", async () => {
  let rejectRead!: (e: Error) => void;
  const read = vi.spyOn(api, "listHubSeries").mockImplementation(() => new Promise((_resolve, reject) => { rejectRead = reject; }));
  mountAddTile({ id: "chart", kind: "chart", width: "half" });
  expect(await screen.findByText("Loading available data…")).toBeTruthy();
  expect(screen.queryByText("No items are available to select.")).toBeNull();
  await act(async () => { rejectRead(new ApiError(503, "unavailable")); });
  expect(await screen.findByText("Couldn't load available data.")).toBeTruthy();
  expect(screen.queryByText("No items are available to select.")).toBeNull();
  read.mockResolvedValue([]);
  fireEvent.click(screen.getByRole("button", { name: /try again/i }));
  expect(await screen.findByText("No items are available to select.")).toBeTruthy();
  expect(screen.queryByText(/Nothing recorded|log some readings first/)).toBeNull();
});
it.each([401, 403])("keeps %s-denied preview data hidden after a 503 retry until a fresh success", async (status) => {
  const window = { start: "2026-10-01T00:00:00Z", end: "2026-10-16T12:00:00Z" };
  const data = {
    window, tz: "UTC", generated_at: window.end,
    tiles: [{ tile_id: "note", kind: "note" as const, status: "ok" as const, window }],
  };
  const read = vi.spyOn(api, "getHubData").mockResolvedValue(data);
  const qc = mountAddTile({ id: "note", kind: "note", text: "Preview plan" });
  expect(await screen.findByText("Preview plan", { selector: "p" })).toBeTruthy();
  read.mockRejectedValue(new ApiError(status, "forbidden"));
  await act(async () => { await qc.refetchQueries({ queryKey: ["hub-data"] }); });
  expect(await screen.findByText("You don't have access to this.")).toBeTruthy();
  expect(screen.queryByText("Preview plan", { selector: "p" })).toBeNull();
  read.mockRejectedValue(new ApiError(503, "unavailable"));
  fireEvent.click(screen.getByRole("button", { name: /try again/i }));
  await waitFor(() => expect(qc.isFetching({ queryKey: ["hub-data"] })).toBe(0));
  expect(screen.getByText("You don't have access to this.")).toBeTruthy();
  expect(screen.queryByText("Preview plan", { selector: "p" })).toBeNull();
  read.mockResolvedValue(data);
  fireEvent.click(screen.getByRole("button", { name: /try again/i }));
  expect(await screen.findByText("Preview plan", { selector: "p" })).toBeTruthy();
});
it("retains unsupported options while explaining no selectable data", async () => {
  vi.spyOn(api, "listHubSeries").mockResolvedValue([{ ref: { domain: "sleep", key: "night", field: "duration" }, label: "Sleep duration", native_grain: "day", count: 1, cumulative: false, unit: "h" }]);
  mountAddTile({ id: "chart", kind: "chart" });
  expect(await screen.findByText("No items are available to select.")).toBeTruthy();
  expect((screen.getByRole("option", { name: /Sleep duration/ }) as HTMLOptionElement).disabled).toBe(true);
});
it.each([null, { hub_builder: false }])("starts no editor reads without resolved capability: %j", async (flags) => {
  const series = vi.spyOn(api, "listHubSeries").mockResolvedValue([]);
  const packs = vi.spyOn(api, "getConditionPackCatalog").mockResolvedValue({ packs: [] });
  const preview = vi.spyOn(api, "getHubData");
  mountAddTile({ id: "trigger", kind: "triggers", pack: "asthma" }, flags);
  await act(async () => {});
  expect(series).not.toHaveBeenCalled(); expect(packs).not.toHaveBeenCalled(); expect(preview).not.toHaveBeenCalled();
  expect(screen.queryByRole("dialog")).toBeNull();
});
it("conceals disabled kinds and starts no selected disabled source or preview", async () => {
  const series = vi.spyOn(api, "listHubSeries").mockResolvedValue([]);
  const preview = vi.spyOn(api, "getHubData");
  mountAddTile({ id: "labs", kind: "lab_trend" }, { hub_builder: true, labs: false });
  await act(async () => {});
  expect(series).not.toHaveBeenCalled(); expect(preview).not.toHaveBeenCalled();
  expect(screen.queryByLabelText("Analyte")).toBeNull();
  expect(screen.queryByText("Lab trend")).toBeNull();
});
it("preserves the draft when capability is lost and later restored", async () => {
  vi.spyOn(api, "getHubData").mockImplementation(() => new Promise(() => {}));
  const qc = mountAddTile({ id: "note", kind: "note", text: "Saved draft" });
  fireEvent.change(screen.getByRole("textbox", { name: "Note" }), { target: { value: "Keep this draft" } });
  act(() => { qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], { hub_builder: false }); });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  act(() => { qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], { hub_builder: true }); });
  expect(await screen.findByDisplayValue("Keep this draft")).toBeTruthy();
});
it("keeps fixed panel settings usable without an unrelated series read", async () => {
  const series = vi.spyOn(api, "listHubSeries").mockImplementation(() => new Promise(() => {}));
  vi.spyOn(api, "getHubData").mockImplementation(() => new Promise(() => {}));
  mountAddTile({ id: "fixed", kind: "insulin" });
  expect(await screen.findByText("This panel uses available recorded data for this person.")).toBeTruthy();
  expect(series).not.toHaveBeenCalled();
});
it("offers pack retry rather than a successful empty catalogue after failure", async () => {
  const packs = vi.spyOn(api, "getConditionPackCatalog").mockRejectedValue(new ApiError(503, "unavailable"));
  mountAddTile({ id: "trigger", kind: "triggers" }, { hub_builder: true, trigger_finder: true });
  expect(await screen.findByText("Couldn't load available data.")).toBeTruthy();
  packs.mockResolvedValue({ packs: [] });
  fireEvent.click(screen.getByRole("button", { name: /try again/i }));
  expect(await screen.findByLabelText("Condition pack")).toBeTruthy();
});
