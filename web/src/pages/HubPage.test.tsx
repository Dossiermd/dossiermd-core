import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoRecords, demoUnit } from "../../.storybook/withApp";
import { api, ApiError } from "@/lib/api";
import type { Hub } from "@/lib/hubTypes";
import { markOffline, markOnline, resetOfflineState } from "@/lib/offlineState";
import type { Unit } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { ConditionHubRedirect, HubPage } from "./HubPage";

// Use real methods with per-test spies instead of the story mutation echo.
vi.mock("@/lib/api", async (importOriginal) => importOriginal<typeof import("@/lib/api")>());

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); resetOfflineState(); });

const WINDOW = { start: "2026-06-30T00:00:00Z", end: "2026-09-28T00:00:00Z", preset: "90d" } as const;
const HUB_ID = "r:rec_condition:0";
const hub = {
  id: HUB_ID,
  member_id: "mem_self",
  record_id: "rec_condition",
  inherited_private: false,
  is_virtual: true,
  customized: false,
  hidden: false,
  title: "Diabetes",
  tile_count: 1,
  position: 0,
  version: 0,
  template_key: "diabetes",
  template_restorable: false,
  default_window: { preset: "90d", start: null, end: null },
  tiles: [{ id: "t1", kind: "note", width: "half", height: "short", title: "Plan", window: null, text: "Walk after dinner." }],
} satisfies Hub;

function Probe() {
  const { pathname, search } = useLocation();
  return <div data-testid="where">{`${pathname}${search}`}</div>;
}

function mount(route: string, unit: Unit = demoUnit, flags: Record<string, boolean> = { hub_builder: true }, seed?: (qc: QueryClient) => void) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], flags);
  qc.setQueryData(["records", "fam_demo", "complete", "all"], demoRecords);
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["hubs", "fam_demo", "list", "mem_self"], [
    { ...hub, id: "r:rec_condition:1", position: 1 },
    { ...hub, hidden: false, position: 0 },
  ]);
  qc.setQueryData(["hubs", "fam_demo", "hub", HUB_ID], hub);
  qc.setQueryData(["hub-data", "fam_demo", "mem_self", `hub:${HUB_ID}`, "90d"], {
    window: WINDOW,
    tz: "UTC",
    generated_at: WINDOW.end,
    tiles: [{ tile_id: "t1", kind: "note", status: "ok", window: WINDOW }],
  });
  seed?.(qc);
  const tree = () => (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>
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
          <UnitContext.Provider value={{ units: [unit], activeUnit: unit, setActiveUnitId: () => {} }}><FeatureFlagProvider>
            <Routes>
              <Route path="/condition/:recordId" element={<ConditionHubRedirect />} />
              <Route path="/hubs/:hubId" element={<><HubPage /><Probe /></>} />
            </Routes>
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>
  );
  const view = render(tree());
  return { setUnit: (next: Unit) => { unit = next; view.rerender(tree()); } };
}

describe("ConditionHubRedirect", () => {
  it.each(["records", "hubs"])("keeps a failed %s read distinct from a missing record", async (failed) => {
    vi.spyOn(api, failed === "records" ? "listRecords" : "listMemberHubs").mockRejectedValue(new ApiError(500, "unavailable"));
    mount("/condition/rec_condition", demoUnit, {}, (qc) => {
      qc.removeQueries({ queryKey: failed === "records" ? ["records", "fam_demo"] : ["hubs", "fam_demo", "list", "mem_self"] });
    });
    expect(await screen.findByText("Couldn't load this condition's hubs.")).toBeTruthy();
    expect(screen.queryByText("That record wasn't found.")).toBeNull();
    expect(screen.queryByText("No hub is available for this condition yet.")).toBeNull();
  });
  it("opens the record's first hub and keeps a reminder's ?do= intent", async () => {
    mount("/condition/rec_condition?do=checkin");
    expect((await screen.findByTestId("where")).textContent).toBe("/hubs/r%3Arec_condition%3A0?do=checkin");
  });

  it("finds a record past the server's first page, and reports a page that failed", async () => {
    const rows = Array.from({ length: 2_500 }, (_, i) => ({ ...demoRecords[0], id: `rec_${i}` }));
    rows[2_499].id = "rec_condition";
    const read = vi.spyOn(api, "listRecords").mockImplementation(async (_family, params) =>
      rows.slice(params?.offset ?? 0, (params?.offset ?? 0) + (params?.limit ?? 2_000)));
    mount("/condition/rec_condition", demoUnit, {}, (qc) => { qc.removeQueries({ queryKey: ["records", "fam_demo"] }); });
    expect((await screen.findByTestId("where")).textContent).toBe("/hubs/r%3Arec_condition%3A0");
    expect(read).toHaveBeenCalledTimes(2);
    cleanup();

    read.mockImplementation(async (_family, params) => {
      if (params?.offset) throw new ApiError(500, "unavailable");
      return rows.slice(0, 2_000);
    });
    mount("/condition/rec_condition", demoUnit, {}, (qc) => { qc.removeQueries({ queryKey: ["records", "fam_demo"] }); });
    expect(await screen.findByText("Couldn't load this condition's hubs.")).toBeTruthy();
    expect(screen.queryByText("That record wasn't found.")).toBeNull();
  });

  it("says so when the record has no hub", async () => {
    mount("/condition/rec_unknown");
    expect(await screen.findByText("That record wasn't found.")).toBeTruthy();
  });
});

describe("HubPage (view mode)", () => {
  it.each([401, 403])("retains resolver content on 503, but never revives %s-denied content until a fresh success", async (status) => {
    const read = vi.spyOn(api, "getHubData").mockRejectedValue(new ApiError(503, "unavailable"));
    let query!: QueryClient;
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`, demoUnit, {}, (qc) => { query = qc; });
    expect(screen.getByText("Walk after dinner.")).toBeTruthy();
    await act(async () => { await query.refetchQueries({ queryKey: ["hub-data"] }); });
    expect(await screen.findByText("Couldn't load this hub's data")).toBeTruthy();
    expect(screen.getByText("Walk after dinner.")).toBeTruthy();
    expect(document.querySelector("[data-tile-id='t1']")?.getAttribute("data-presentation")).toBe("error");
    read.mockResolvedValue({
      window: WINDOW, tz: "UTC", generated_at: WINDOW.end,
      tiles: [{ tile_id: "t1", kind: "note", status: "ok", window: WINDOW }],
    });
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    await waitFor(() => expect(document.querySelector("[data-tile-id='t1']")?.getAttribute("data-presentation")).toBe("populated"));
    expect(screen.queryByText("Couldn't load this hub's data")).toBeNull();
    expect(screen.getByText("Walk after dinner.")).toBeTruthy();
    read.mockRejectedValue(new ApiError(status, "forbidden"));
    await act(async () => { await query.refetchQueries({ queryKey: ["hub-data"] }); });
    expect(await screen.findByText("You don't have access to this.")).toBeTruthy();
    expect(screen.queryByText("Walk after dinner.")).toBeNull();
    read.mockRejectedValue(new ApiError(503, "unavailable"));
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    await waitFor(() => expect(query.isFetching({ queryKey: ["hub-data"] })).toBe(0));
    expect(screen.getByText("You don't have access to this.")).toBeTruthy();
    expect(screen.getByText("Couldn't load this hub's data")).toBeTruthy();
    expect(screen.queryByText("Walk after dinner.")).toBeNull();
    read.mockResolvedValue({
      window: WINDOW, tz: "UTC", generated_at: WINDOW.end,
      tiles: [{ tile_id: "t1", kind: "note", status: "ok", window: WINDOW }],
    });
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText("Walk after dinner.")).toBeTruthy();
    expect(screen.queryByText("Couldn't load this hub's data")).toBeNull();
  });
  it("keeps the live hub denied through 30D success → 90D 403 → 30D 503 and its pending retry", async () => {
    const data = {
      window: WINDOW, tz: "UTC", generated_at: WINDOW.end,
      tiles: [{ tile_id: "t1", kind: "note" as const, status: "ok" as const, window: WINDOW }],
    };
    const read = vi.spyOn(api, "getHubData").mockResolvedValue(data);
    let query!: QueryClient;
    mount(`/hubs/${encodeURIComponent(HUB_ID)}?window=30d`, demoUnit, {}, (qc) => {
      query = qc;
      qc.removeQueries({ queryKey: ["hub-data"] });
      qc.setQueryData(["hubs", "fam_demo", "hub", HUB_ID], { ...hub, default_window: { preset: "30d" } });
    });
    expect(await screen.findByText("Walk after dinner.")).toBeTruthy();
    read.mockRejectedValue(new ApiError(403, "denied"));
    fireEvent.change(screen.getByLabelText("Time range"), { target: { value: "90d" } });
    expect(await screen.findByText("You don't have access to this.")).toBeTruthy();
    read.mockRejectedValue(new ApiError(503, "unavailable"));
    fireEvent.change(screen.getByLabelText("Time range"), { target: { value: "30d" } });
    await waitFor(() => expect(query.isFetching({ queryKey: ["hub-data"] })).toBe(0));
    expect(screen.getByText("You don't have access to this.")).toBeTruthy();
    expect(screen.queryByText("Walk after dinner.")).toBeNull();
    let reject!: (error: Error) => void;
    read.mockImplementation(() => new Promise((_resolve, no) => { reject = no; }));
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    await waitFor(() => expect(query.isFetching({ queryKey: ["hub-data"] })).toBe(1));
    expect(screen.getByText("You don't have access to this.")).toBeTruthy();
    expect(screen.queryByText("Walk after dinner.")).toBeNull();
    await act(async () => { reject(new TypeError("network unavailable")); });
    await waitFor(() => expect(query.isFetching({ queryKey: ["hub-data"] })).toBe(0));
    expect(screen.getByText("You don't have access to this.")).toBeTruthy();
    expect(screen.queryByText("Walk after dinner.")).toBeNull();
    read.mockResolvedValue(data);
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText("Walk after dinner.")).toBeTruthy();
    expect(screen.queryByText("You don't have access to this.")).toBeNull();
  });
  it("distinguishes a saved empty layout from concealed tiles and never reads documents when disabled", async () => {
    const documents = vi.spyOn(api, "listDocuments").mockResolvedValue([]);
    const resolve = vi.spyOn(api, "getHubData").mockResolvedValue({
      window: WINDOW, tz: "UTC", generated_at: WINDOW.end,
      tiles: [{ tile_id: "d", kind: "documents", status: "client", window: WINDOW }],
    });
    let query!: QueryClient;
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`, demoUnit, { hub_builder: true, documents: false }, (qc) => {
      query = qc;
      qc.setQueryData(["hubs", "fam_demo", "hub", HUB_ID], { ...hub, tiles: [] });
    });
    expect(screen.getByText("This hub has no tiles yet")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Add your first tile" })).toBeTruthy();
    act(() => {
      query.setQueryData(["hubs", "fam_demo", "hub", HUB_ID], { ...hub, tiles: [{ id: "d", kind: "documents", title: "Concealed documents" }] });
      query.setQueryData(["hub-data", "fam_demo", "mem_self", `hub:${HUB_ID}`, "90d"], {
        window: WINDOW, tz: "UTC", generated_at: WINDOW.end,
        tiles: [{ tile_id: "d", kind: "documents", status: "client", window: WINDOW }],
      });
    });
    expect(await screen.findByText("No tiles are available in this view.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Add your first tile" })).toBeNull();
    expect(screen.queryByText("Concealed documents")).toBeNull();
    expect(documents).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Customize" }));
    expect(await screen.findByText("No tiles are available in this view.")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Concealed documents" })).toBeNull();
    expect(documents).not.toHaveBeenCalled();
    expect(resolve).not.toHaveBeenCalled();
  });

  it("does not mount tiles during pending or failed visibility, and retries the actual flag read", async () => {
    let reject!: (error: Error) => void;
    const flags = vi.spyOn(api, "featureFlags").mockImplementation(() => new Promise((_resolve, no) => { reject = no; }));
    const documents = vi.spyOn(api, "listDocuments").mockResolvedValue([]);
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`, demoUnit, {}, (qc) => {
      qc.removeQueries({ queryKey: ["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id] });
      qc.setQueryData(["hubs", "fam_demo", "hub", HUB_ID], { ...hub, tiles: [{ id: "d", kind: "documents", title: "Concealed documents" }] });
      qc.setQueryData(["hub-data", "fam_demo", "mem_self", `hub:${HUB_ID}`, "90d"], {
        window: WINDOW, tz: "UTC", generated_at: WINDOW.end,
        tiles: [{ tile_id: "d", kind: "documents", status: "client", window: WINDOW }],
      });
    });
    expect(screen.getByRole("status")).toBeTruthy();
    expect(screen.queryByText("Concealed documents")).toBeNull();
    expect(screen.queryByText("No tiles are available in this view.")).toBeNull();
    await act(async () => reject(new ApiError(503, "unavailable")));
    expect(await screen.findByText("Couldn't check whether this page is available. Try again.")).toBeTruthy();
    expect(documents).not.toHaveBeenCalled();
    flags.mockResolvedValue({ documents: false });
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText("No tiles are available in this view.")).toBeTruthy();
    expect(documents).not.toHaveBeenCalled();
  });

  it("renders a newer tile absent from the completed data snapshot as unavailable", () => {
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`, demoUnit, {}, (qc) => {
      qc.setQueryData(["hubs", "fam_demo", "hub", HUB_ID], { ...hub, tiles: [...hub.tiles, { id: "new", kind: "stat", title: "New tile", ref: { domain: "measurement", key: "weight", field: "value" } }] });
    });
    expect(within(screen.getByRole("group", { name: "New tile" })).getByText("This tile couldn't be loaded.")).toBeTruthy();
  });
  it("renders the hub's tiles from the resolver", async () => {
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`);
    expect(await screen.findByRole("heading", { name: "Diabetes" })).toBeTruthy();
    expect(screen.getByText("Walk after dinner.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Customize" })).toBeTruthy();
  });

  // A hub is usually named after its condition; the header must not say the name twice.
  it.each([["Diabetes", false], ["Type 2 diabetes", true]])("a hub linked to %s names it under the title: %s", async (title, shown) => {
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`, demoUnit, {}, (qc) => {
      qc.setQueryData(["hubs", "fam_demo", "hub", HUB_ID], { ...hub, title: "Diabetes", record_id: "rec-1" });
      qc.setQueryData(["records", "fam_demo", "complete", "all"], [{ id: "rec-1", member_id: "mem_self", record_type: "condition", title }]);
    });
    expect(await screen.findByRole("heading", { name: "Diabetes" })).toBeTruthy();
    expect(screen.queryByText(`Linked to ${title}`) != null).toBe(shown);
  });

  it("keeps the previous answer while the new window is pending", async () => {
    const read = vi.spyOn(api, "getHubData").mockImplementation(() => new Promise(() => {}));
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`);
    fireEvent.change(screen.getByLabelText("Time range"), { target: { value: "30d" } });
    expect(screen.getByText("Walk after dinner.")).toBeTruthy();
    expect(read).toHaveBeenCalledWith("fam_demo", "mem_self", expect.objectContaining({ window: expect.objectContaining({ preset: "30d" }) }));
  });

  it("Load theirs applies the current hub supplied by a conflict", async () => {
    vi.spyOn(api, "getHubData").mockResolvedValue({ window: WINDOW, tz: "UTC", generated_at: WINDOW.end, tiles: [{ tile_id: "t1", kind: "note", status: "ok", window: WINDOW }] });
    const fresh = { ...hub, version: 7, title: "Updated diabetes", tiles: [{ ...hub.tiles[0], text: "New plan from another editor." }] };
    vi.spyOn(api, "updateHub").mockRejectedValue(new ApiError(409, "hub_version_conflict", { code: "hub_version_conflict", current: fresh }));
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`);
    fireEvent.click(screen.getByRole("button", { name: "Customize" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const dialog = await screen.findByRole("dialog", { name: "Someone else changed this hub" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Load theirs" }));
    expect(await screen.findByRole("heading", { name: "Updated diabetes" })).toBeTruthy();
    expect(screen.getByText("New plan from another editor.")).toBeTruthy();
  });

  it("keeps the open draft across a transport outage and disables Save until reconnect", async () => {
    vi.spyOn(api, "getHubData").mockResolvedValue({ window: WINDOW, tz: "UTC", generated_at: WINDOW.end, tiles: [] });
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`);
    fireEvent.click(screen.getByRole("button", { name: "Customize" }));
    fireEvent.change(screen.getByLabelText("Hub name"), { target: { value: "My unsaved plan" } });
    act(() => markOffline());
    expect((screen.getByLabelText("Hub name") as HTMLInputElement).value).toBe("My unsaved plan");
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
    act(() => markOnline());
    expect((screen.getByLabelText("Hub name") as HTMLInputElement).value).toBe("My unsaved plan");
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("cannot start editing from an offline deep link", () => {
    markOffline();
    mount(`/hubs/${encodeURIComponent(HUB_ID)}?edit=1`);
    expect(screen.queryByLabelText("Hub name")).toBeNull();
  });

  it("hides both report actions when reports is disabled", () => {
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`, demoUnit, { hub_builder: true, reports: false });
    expect(screen.queryByRole("button", { name: "Share" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Print" })).toBeNull();
  });

  it("offers a viewer no Customize (the server would 403 the PUT)", async () => {
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`, { ...demoUnit, role: "viewer" });
    expect(await screen.findByText("Walk after dinner.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Customize" })).toBeNull();
  });

  it("offers no Customize while hub_builder is absent (fails closed)", async () => {
    mount(`/hubs/${encodeURIComponent(HUB_ID)}`, demoUnit, {});
    expect(await screen.findByText("Walk after dinner.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Customize" })).toBeNull();
  });
});

it("withdraws detail customization after cached flags fail to refresh", async () => {
  vi.spyOn(api, "featureFlags").mockRejectedValue(new ApiError(503, "unavailable"));
  let query!: QueryClient;
  mount(`/hubs/${encodeURIComponent(HUB_ID)}`, demoUnit, { hub_builder: true }, (qc) => { query = qc; });
  expect(screen.getByRole("button", { name: "Customize" })).toBeTruthy();
  await act(async () => { await query.refetchQueries({ queryKey: ["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id] }); });
  await waitFor(() => expect(screen.queryByRole("button", { name: "Customize" })).toBeNull());
});

it.each(["refresh failure", "builder disabled", "role downgrade"])("retains the open draft through %s and saves it after recovery", async (loss) => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  vi.spyOn(api, "getHubData").mockResolvedValue({ window: WINDOW, tz: "UTC", generated_at: WINDOW.end, tiles: [] });
  const flags = vi.spyOn(api, "featureFlags");
  if (loss === "refresh failure") flags.mockRejectedValue(new ApiError(503, "unavailable"));
  else flags.mockResolvedValue({ hub_builder: false });
  const saved = { ...hub, title: "My unsaved plan", tiles: [] };
  const save = vi.spyOn(api, "updateHub").mockResolvedValue(saved);
  // "Loss of capability closes or disables the open editor without mutating
  // its draft." Complete the post-save read too: an unmocked GET can mark the next case offline.
  vi.spyOn(api, "getHub").mockResolvedValue(saved);
  const templates = vi.spyOn(api, "listHubTemplates").mockResolvedValue([]);
  let query!: QueryClient;
  const page = mount(`/hubs/${encodeURIComponent(HUB_ID)}`, demoUnit, { hub_builder: true }, (qc) => { query = qc; });
  fireEvent.click(screen.getByRole("button", { name: "Customize" }));
  fireEvent.change(screen.getByLabelText("Hub name"), { target: { value: "My unsaved plan" } });
  fireEvent.click(screen.getByRole("button", { name: "Remove tile: Plan" }));
  if (loss === "role downgrade") page.setUnit({ ...demoUnit, role: "viewer" });
  else await act(async () => { await query.refetchQueries({ queryKey: ["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id] }); });
  await waitFor(() => expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true));
  expect((screen.getByLabelText("Hub name") as HTMLInputElement).value).toBe("My unsaved plan");
  expect((screen.getByRole("button", { name: "Add tile" }) as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByRole("button", { name: "Start from a template" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  fireEvent.click(screen.getByRole("button", { name: "Start from a template" }));
  expect(save).not.toHaveBeenCalled();
  expect(templates).not.toHaveBeenCalled();
  flags.mockResolvedValue({ hub_builder: true });
  if (loss === "role downgrade") page.setUnit(demoUnit);
  else await act(async () => { await query.refetchQueries({ queryKey: ["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id] }); });
  await waitFor(() => expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(false));
  expect((screen.getByLabelText("Hub name") as HTMLInputElement).value).toBe("My unsaved plan");
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  expect(save).toHaveBeenCalledWith("fam_demo", HUB_ID, expect.objectContaining({ title: "My unsaved plan", tiles: [], version: 0 }));
  expect(await screen.findByRole("heading", { name: "My unsaved plan" })).toBeTruthy();
  await waitFor(() => expect(query.getQueryState(["hubs", "fam_demo", "hub", HUB_ID])).toMatchObject({
    status: "success", fetchStatus: "idle", data: saved,
  }));
});
