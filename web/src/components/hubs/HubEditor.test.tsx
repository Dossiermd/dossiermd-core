import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
// The editor end to end, network-less: hub-series + hub-data are READS (real api → a fetch spy);
// saving goes through the injected onSave, so a 409 is just a rejected promise.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { demoMe, demoMembers, demoUnit } from "../../../.storybook/withApp";
import { api, ApiError } from "@/lib/api";
import type { Hub } from "@/lib/hubTypes";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { HubEditor } from "./HubEditor";

const WINDOW = { start: "2026-06-30T00:00:00Z", end: "2026-09-28T00:00:00Z", preset: "90d" } as const;
const hub = {
  id: "8d0f5c2a-1111-4000-8000-000000000001",
  member_id: "mem_self",
  record_id: null,
  is_virtual: false,
  customized: true,
  hidden: false,
  title: "Marathon prep",
  tile_count: 2,
  position: 0,
  version: 3,
  template_key: null,
  default_window: { preset: "90d", start: null, end: null },
  tiles: [
    { id: "t1", kind: "note", width: "half", height: "short", title: "First", window: null, text: "one" },
    { id: "t2", kind: "note", width: "half", height: "short", title: "Second", window: null, text: "two" },
  ],
} as unknown as Hub;

function json(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body } as unknown as Response;
}

beforeEach(() => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = fetchUrl(input);
    if (url.pathname.endsWith("/hub-series")) {
      return json([
        { ref: { domain: "measurement", key: "weight", field: "value" }, label: "Weight", unit: "kg", native_grain: "reading", cumulative: false, count: 40 },
      ]);
    }
    if (url.pathname.endsWith("/hub-data")) {
      const body = JSON.parse(String(init?.body)) as { tiles: { id: string; kind: string }[] };
      return json({
        window: WINDOW,
        tz: "UTC",
        generated_at: WINDOW.end,
        tiles: body.tiles.map((t) =>
          t.kind === "stat"
            ? { tile_id: t.id, kind: t.kind, status: "ok", window: WINDOW, stat: { stat: "latest", value: 82, unit: "kg", n: 1 } }
            : { tile_id: t.id, kind: t.kind, status: "ok", window: WINDOW },
        ),
      });
    }
    return new Promise<Response>(() => {});
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function mount(overrides: Partial<Parameters<typeof HubEditor>[0]> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], { hub_builder: true });
  const props = {
    familyId: "fam_demo",
    member: demoMembers[0],
    hub,
    window: { preset: "90d", start: null, end: null } as Hub["default_window"],
    onWindowChange: vi.fn(),
    onSave: vi.fn(async (u: { version: number }) => ({ ...hub, version: u.version + 1 }) as Hub),
    onReload: vi.fn(async () => ({ ...hub, version: 7 }) as Hub),
    onSaved: vi.fn(),
    onLoadTheirs: vi.fn(),
    onCancel: vi.fn(),
    ...overrides,
  };
  const tree = () => (
    <QueryClientProvider client={qc}>
      <MemoryRouter>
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
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}><FeatureFlagProvider>
            <HubEditor {...props} />
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>
  );
  const view = render(tree());
  return { query: qc, refreshHub: (fresh: Hub) => { props.hub = fresh; view.rerender(tree()); }, ...props, onSave: vi.mocked(props.onSave) };
}

const savedTileIds = (onSave: ReturnType<typeof vi.fn>, call = 0) =>
  (onSave.mock.calls[call][0] as { tiles: { id: string }[] }).tiles.map((t) => t.id);

describe("HubEditor", () => {
  it.each([401, 403])("keeps %s-denied resolved tiles hidden after a 503 retry until a fresh success", async (status) => {
    const data = {
      window: WINDOW, tz: "UTC", generated_at: WINDOW.end,
      tiles: hub.tiles.map((t) => ({ tile_id: t.id, kind: t.kind, status: "ok" as const, window: WINDOW })),
    };
    const read = vi.spyOn(api, "getHubData").mockResolvedValue(data);
    const { query } = mount();
    expect(await screen.findByText("one")).toBeTruthy();
    read.mockRejectedValue(new ApiError(status, "forbidden"));
    await act(async () => { await query.refetchQueries({ queryKey: ["hub-data"] }); });
    expect(await screen.findByText("You don't have access to this.")).toBeTruthy();
    expect(screen.queryByText("one")).toBeNull();
    read.mockRejectedValue(new ApiError(503, "unavailable"));
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    await waitFor(() => expect(query.isFetching({ queryKey: ["hub-data"] })).toBe(0));
    expect(screen.getByText("You don't have access to this.")).toBeTruthy();
    expect(screen.queryByText("one")).toBeNull();
    read.mockResolvedValue(data);
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText("one")).toBeTruthy();
  });
  it("distinguishes template loading, failure with retry, and a successfully empty catalogue", async () => {
    let rejectRead!: (error: Error) => void;
    const read = vi.spyOn(api, "listHubTemplates").mockImplementation(() => new Promise((_resolve, reject) => { rejectRead = reject; }));
    mount({ hub: { ...hub, tiles: [] }, openTemplates: true });
    const dialog = screen.getByRole("dialog", { name: "Start from a template" });
    expect(within(dialog).getByText("Loading templates…")).toBeTruthy();
    expect(within(dialog).queryByText("No templates are available.")).toBeNull();
    await act(async () => { rejectRead(new ApiError(503, "unavailable")); });
    expect(await within(dialog).findByText("Couldn't load the templates.")).toBeTruthy();
    expect(within(dialog).queryByText("No templates are available.")).toBeNull();
    read.mockResolvedValue([]);
    fireEvent.click(within(dialog).getByRole("button", { name: /try again/i }));
    expect(await within(dialog).findByText("No templates are available.")).toBeTruthy();
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("blocks an open template picker and its reads when capability is lost", async () => {
    const read = vi.spyOn(api, "listHubTemplates").mockResolvedValue([
      { key: "asthma", label: "Asthma", title: "Asthma", tiles: [] },
    ]);
    const props = mount({ hub: { ...hub, tiles: [] }, openTemplates: true });
    const dialog = screen.getByRole("dialog", { name: "Start from a template" });
    await within(dialog).findByRole("button", { name: "Asthma" });
    await act(async () => { props.query.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], { hub_builder: false }); });
    await waitFor(() => expect((within(dialog).getByRole("button", { name: "Asthma" }) as HTMLButtonElement).disabled).toBe(true));
    fireEvent.click(within(dialog).getByRole("button", { name: "Asthma" }));
    expect(screen.getByRole("dialog", { name: "Start from a template" })).toBeTruthy();
    const requests = read.mock.calls.length;
    await act(async () => { await props.query.invalidateQueries({ queryKey: ["hubs", "fam_demo", "templates"] }); });
    expect(read).toHaveBeenCalledTimes(requests);
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(props.onSave).not.toHaveBeenCalled();
  });

  it("does not retry a conflicting write if capability is lost during the version reload", async () => {
    let finishReload!: (hub: Hub) => void;
    const onSave = vi.fn().mockRejectedValue(new ApiError(409, "hub_version_conflict"));
    const onReload = vi.fn(() => new Promise<Hub>((resolve) => { finishReload = resolve; }));
    const props = mount({ onSave, onReload });
    fireEvent.change(screen.getByLabelText("Hub name"), { target: { value: "Local draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const dialog = await screen.findByRole("dialog", { name: "Someone else changed this hub" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Keep mine" }));
    await waitFor(() => expect(onReload).toHaveBeenCalledTimes(1));
    await act(async () => { props.query.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], { hub_builder: false }); });
    await waitFor(() => expect((within(dialog).getByRole("button", { name: "Keep mine" }) as HTMLButtonElement).disabled).toBe(true));
    await act(async () => { finishReload({ ...hub, version: 7 }); });
    expect(onSave).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("dialog", { name: "Someone else changed this hub" })).toBeTruthy();
    await act(async () => { props.query.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], { hub_builder: true }); });
    await waitFor(() => expect((within(dialog).getByRole("button", { name: "Keep mine" }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(within(dialog).getByRole("button", { name: "Keep mine" }));
    await waitFor(() => expect(onReload).toHaveBeenCalledTimes(2));
    await act(async () => { finishReload({ ...hub, version: 8 }); });
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2));
    expect(onSave).toHaveBeenLastCalledWith(expect.objectContaining({ title: "Local draft", version: 8 }));
  });

  it("adds a Number tile after a live preview of the draft", async () => {
    mount();
    fireEvent.click(screen.getByRole("button", { name: "Add tile" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Number" }));
    const series = await within(dialog).findByLabelText("Series");
    await waitFor(() => expect(within(series).getAllByRole("option").length).toBe(2));
    fireEvent.change(series, { target: { value: "measurement|weight|value" } });
    // The draft is resolved by the server BEFORE it is added.
    expect(await within(dialog).findByText("82 kg")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Add tile" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await screen.findByRole("group", { name: "Weight" })).toBeTruthy();
  });

  it("reorders with Move up and saves ONE PUT on the hub's version", async () => {
    const props = mount();
    fireEvent.click(screen.getByRole("button", { name: "Move up: Second" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(props.onSave).toHaveBeenCalledTimes(1));
    expect((props.onSave.mock.calls[0][0] as { version: number }).version).toBe(3);
    expect(savedTileIds(props.onSave)).toEqual(["t2", "t1"]);
    expect(props.onSaved).toHaveBeenCalledWith(expect.objectContaining({ version: 4 }));
  });

  it("pins the draft version when realtime refreshes the saved hub", async () => {
    const props = mount();
    fireEvent.change(screen.getByLabelText("Hub name"), { target: { value: "Local draft" } });
    props.refreshHub({ ...hub, title: "Someone else's edit", version: 4 });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(props.onSave).toHaveBeenCalled());
    expect(props.onSave).toHaveBeenCalledWith(expect.objectContaining({ title: "Local draft", version: 3 }));
  });

  it("moves a tile by drag and drop", async () => {
    const props = mount();
    const second = document.querySelector('[data-tile-id="t2"]') as HTMLElement;
    const first = document.querySelector('[data-tile-id="t1"]') as HTMLElement;
    fireEvent.dragStart(second);
    fireEvent.dragOver(first);
    fireEvent.drop(first);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(props.onSave).toHaveBeenCalled());
    expect(savedTileIds(props.onSave)).toEqual(["t2", "t1"]);
  });

  it("removes a tile only from the draft until Save", async () => {
    const props = mount();
    fireEvent.click(screen.getByRole("button", { name: "Remove tile: First" }));
    expect(screen.queryByRole("group", { name: "First" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(props.onSave).toHaveBeenCalled());
    expect(savedTileIds(props.onSave)).toEqual(["t2"]);
  });

  it("on a 409, Keep mine re-saves the draft on the fresh version", async () => {
    const onSave = vi
      .fn()
      .mockRejectedValueOnce(new ApiError(409, "hub_version_conflict"))
      .mockResolvedValueOnce({ ...hub, version: 8 });
    const props = mount({ onSave });
    fireEvent.click(screen.getByRole("button", { name: "Move up: Second" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const dialog = await screen.findByRole("dialog", { name: "Someone else changed this hub" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Keep mine" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2));
    expect((onSave.mock.calls[1][0] as { version: number }).version).toBe(7);
    expect(savedTileIds(onSave, 1)).toEqual(["t2", "t1"]);
    await waitFor(() => expect(props.onSaved).toHaveBeenCalledWith(expect.objectContaining({ version: 8 })));
  });

  it("on a 409 that carries the current hub, Keep mine uses its version without re-reading", async () => {
    const onSave = vi
      .fn()
      .mockRejectedValueOnce(
        new ApiError(409, "hub_version_conflict", { code: "hub_version_conflict", current: { ...hub, version: 9 } }),
      )
      .mockResolvedValueOnce({ ...hub, version: 10 });
    const props = mount({ onSave });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const dialog = await screen.findByRole("dialog", { name: "Someone else changed this hub" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Keep mine" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2));
    expect((onSave.mock.calls[1][0] as { version: number }).version).toBe(9);
    expect(props.onReload).not.toHaveBeenCalled();
  });

  it("on a 409, Load theirs hands back the fresh hub without saving again", async () => {
    const onSave = vi.fn().mockRejectedValueOnce(new ApiError(409, "hub_version_conflict"));
    const props = mount({ onSave });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const dialog = await screen.findByRole("dialog", { name: "Someone else changed this hub" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Load theirs" }));
    await waitFor(() => expect(props.onLoadTheirs).toHaveBeenCalledWith(expect.objectContaining({ version: 7 })));
    expect(onSave).toHaveBeenCalledTimes(1);
  });
});
