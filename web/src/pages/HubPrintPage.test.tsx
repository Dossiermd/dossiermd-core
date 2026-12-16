import { HubCopy } from "@/lib/hubs";
import { StrictMode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, renderHook, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { HubPrintPage } from "./HubPrintPage";
import { api, ApiError } from "@/lib/api";
import { useHubData } from "@/lib/useHubs";
import type { HubData } from "@/lib/hubTypes";

const HUB_ID = "r:0a0b0101-0000-4000-8000-000000000101:0";
const WINDOW = { start: "2026-08-29T00:00:00Z", end: "2026-09-28T00:00:00Z", preset: "30d" } as const;
const hub = {
  id: HUB_ID,
  member_id: "mem_self",
  title: "Asthma",
  default_window: { preset: "90d", start: null, end: null },
  tiles: [
    { id: "t1", kind: "note", width: "half", height: "short", title: "Plan", window: null, text: "Use the spacer." },
    { id: "t2", kind: "mood", width: "half", height: "short", title: "Mood", window: null },
  ],
};

function json(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body } as unknown as Response;
}

let hubDataBody: Record<string, unknown> | null = null;
function mount(blocked: boolean, memberRead?: Promise<Response>, cached = false, planned: unknown[] = hub.tiles.slice(0, 1), results: unknown[] = [{ tile_id: "t1", kind: "note", status: "ok", window: WINDOW }]) {
  vi.stubGlobal("print", vi.fn());
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = fetchUrl(input);
    if (url.pathname.endsWith("/share-preview")) {
      return json({
        blocked,
        included: blocked ? [] : ["t1"],
        tiles: blocked ? [] : planned,
        dropped: blocked ? [] : [{ tile_id: "t2", tile_title: "Mood", series_label: null, reason: "journal" }],
      });
    }
    if (url.pathname.endsWith("/hub-data")) {
      hubDataBody = JSON.parse(String(init?.body));
      return json({
        window: WINDOW,
        tz: "UTC",
        generated_at: WINDOW.end,
        tiles: results,
      });
    }
    if (url.pathname.endsWith("/members")) return memberRead ?? json(demoMembers);
    if (url.pathname.includes("/hubs/")) return json(hub);
    return new Promise<Response>(() => {});
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  if (cached) {
    qc.setQueryData(["hubs", "fam_demo", "hub", HUB_ID], hub);
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(["hubs", "fam_demo", "share-preview", HUB_ID], { blocked: false, included: ["t1"], tiles: planned, dropped: [] });
    qc.setQueryData(["hub-data", "fam_demo", "mem_self", `egress:hub:${HUB_ID}`, "30d"], { window: WINDOW, tz: "UTC", generated_at: WINDOW.end, tiles: [] });
  }
  render(
    <StrictMode>    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/hubs/${encodeURIComponent(HUB_ID)}/print?window=30d`]}>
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
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
            <Routes>
              <Route path="/hubs/:hubId/print" element={<HubPrintPage />} />
            </Routes>
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>
    </StrictMode>,
  );
  return qc;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  hubDataBody = null;
});

describe("HubPrintPage (what you print = what you'd share)", () => {
  it("withdraws the shared print body on a sibling-window denial, including failed and pending retries", async () => {
    const data: HubData = {
      window: WINDOW, tz: "UTC", generated_at: WINDOW.end,
      tiles: [{ tile_id: "t1", kind: "note", status: "ok", window: WINDOW }],
    };
    const read = vi.spyOn(api, "getHubData").mockResolvedValue(data);
    const qc = mount(false);
    expect(await screen.findByText("Use the spacer.")).toBeTruthy();
    // Deny a different window in live mode while the 30D egress/HubShareBlock is mounted.
    read.mockRejectedValue(new ApiError(403, "denied"));
    const live = renderHook(() => ({ ...useHubData("fam_demo", "mem_self", { hubId: HUB_ID }, { preset: "90d" }) }), {
      wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
    });
    await waitFor(() => expect(live.result.current.error).toMatchObject({ status: 403 }));
    expect(await screen.findByText(/Couldn't assemble this hub for printing/)).toBeTruthy();
    expect(screen.queryByText("Use the spacer.")).toBeNull();
    read.mockRejectedValue(new ApiError(503, "unavailable"));
    await act(async () => { await qc.refetchQueries({ queryKey: ["hub-data", "fam_demo", "mem_self", `egress:hub:${HUB_ID}`] }); });
    expect(screen.queryByText("Use the spacer.")).toBeNull();
    let reject!: (error: Error) => void;
    read.mockImplementation(() => new Promise((_resolve, no) => { reject = no; }));
    act(() => { void qc.refetchQueries({ queryKey: ["hub-data", "fam_demo", "mem_self", `egress:hub:${HUB_ID}`] }); });
    await waitFor(() => expect(qc.isFetching({ queryKey: ["hub-data"] })).toBe(1));
    expect(screen.getByText(/Couldn't assemble this hub for printing/)).toBeTruthy();
    expect(screen.queryByText("Use the spacer.")).toBeNull();
    await act(async () => { reject(new TypeError("network unavailable")); });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 450)); });
    expect(window.print).not.toHaveBeenCalled();
    read.mockResolvedValue(data);
    // A live recovery authorizes new reads; the withdrawn print snapshot is still absent.
    await act(async () => { await live.result.current.refetch(); });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 450)); });
    expect(screen.queryByText("Use the spacer.")).toBeNull();
    expect(window.print).not.toHaveBeenCalled();
    await act(async () => { await qc.refetchQueries({ queryKey: ["hub-data", "fam_demo", "mem_self", `egress:hub:${HUB_ID}`] }); });
    expect(await screen.findByText("Use the spacer.")).toBeTruthy();
    await waitFor(() => expect(window.print).toHaveBeenCalledTimes(1));
  });
  it("prints low lab numbers and comparison bars with matching accessible values", async () => {
    const ref = { domain: "lab", key: "psa" };
    mount(false, undefined, false, [
      { id: "s", kind: "stat", ref, title: "Latest PSA", stat: "latest", compare: "none", width: "half", height: "short" },
      { id: "c", kind: "compare", refs: [ref], stat: "mean", mode: "previous_period", width: "half", height: "short" },
    ], [
      { tile_id: "s", kind: "stat", status: "ok", window: WINDOW, stat: { stat: "latest", value: 0.004, unit: "ng/mL", n: 5 } },
      { tile_id: "c", kind: "compare", status: "ok", window: WINDOW, compare: { stat: "mean", window_a: WINDOW, window_b: WINDOW, rows: [
        { ref, label: "PSA", a: 0.004, b: 0.002, unit: "ng/mL", a_n: 5, b_n: 5, withheld: false },
      ] } },
    ]);
    expect(await screen.findByText("0.004 ng/mL")).toBeTruthy();
    expect(screen.getByRole("group", { name: "Latest PSA: 0.004 ng/mL" })).toBeTruthy();
    expect(screen.getByText("0.004 ng/mL · n = 5")).toBeTruthy();
    expect(screen.getByRole("img", { name: "PSA: before 0.004 ng/mL (5 readings), after 0.002 ng/mL (5 readings)" })).toBeTruthy();
    await waitFor(() => expect(window.print).toHaveBeenCalledTimes(1));
  });

  it("renders the planned config instead of the owner's original config", async () => {
    mount(false, undefined, false, [{ ...hub.tiles[0], text: "Planned shared text" }]);
    expect(await screen.findByText("Planned shared text")).toBeTruthy();
    expect(screen.queryByText("Use the spacer.")).toBeNull();
  });
  it("prints the egress resolve of the shared tiles, over the chosen window", async () => {
    mount(false);
    expect(await screen.findByText("Use the spacer.")).toBeTruthy();
    expect(hubDataBody).toMatchObject({ hub_id: HUB_ID, egress: true, window: { preset: "30d" } });
    // The journal tile is not on the page…
    expect(screen.queryByRole("group", { name: "Mood" })).toBeNull();
    // …but the OWNER is told on screen (print:hidden), never on paper.
    const note = screen.getByText("Left out of the shared view").closest(".print\\:hidden");
    expect(note).not.toBeNull();
    expect(screen.getByText("Mood — Journals are never shared")).toBeTruthy();
    await waitFor(() => expect(window.print).toHaveBeenCalledTimes(1), { timeout: 2000 });
  });

  it("waits for the patient before auto-printing", async () => {
    let resolve!: (response: Response) => void;
    mount(false, new Promise<Response>((r) => { resolve = r; }));
    await waitFor(() => expect(hubDataBody).not.toBeNull());
    await act(async () => { await new Promise((r) => setTimeout(r, 500)); });
    expect(window.print).not.toHaveBeenCalled();
    resolve(json(demoMembers));
    expect(await screen.findByRole("heading", { name: demoMembers[0].display_name })).toBeTruthy();
    await waitFor(() => expect(window.print).toHaveBeenCalledTimes(1));
  });

  it("still auto-prints after StrictMode cancels the first cached-data effect", async () => {
    mount(false, undefined, true);
    await waitFor(() => expect(window.print).toHaveBeenCalledTimes(1), { timeout: 2000 });
  });

  it("refuses to print a hub linked to a private condition, without resolving it", async () => {
    mount(true);
    expect(await screen.findByText(HubCopy.blockedShare)).toBeTruthy();
    expect(hubDataBody).toBeNull();
    expect(window.print).not.toHaveBeenCalled();
  });
});
