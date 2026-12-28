import { StrictMode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GlobalSearch } from "./GlobalSearch";
import { PageHeader } from "./PageHeader";
import { RouteFocusScope } from "@/test/RouteFocusScope";
import { api, ApiError, NetworkError, SESSION_ENDED_EVENT } from "@/lib/api";
import { NAV_GROUPS } from "@/lib/nav";
import { clearPrivateOmitted, notePrivateOmitted, PRIVATE_OMITTED_MESSAGE } from "@/lib/privateOmitted";
import { notePendingFamilyKeys } from "@/lib/vaultCustody";
import type { SearchHit, SearchResults, Supplement } from "@/lib/types";

const identity = { user: "user-1", family: "family-1", self: "p1", person: "p1", hidden: [] as string[], off: [] as string[] };
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: identity.user } }) }));
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({ selfId: identity.self, activeMemberId: identity.person }),
}));
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: identity.family, role: "owner" } }),
}));
vi.mock("@/lib/featureFlags", () => ({
  useFeatureFlags: () => (key: string) => !identity.off.includes(key) && !identity.hidden.includes(key),
  useOperatorFlag: () => (key: string) => !identity.off.includes(key),
}));
const quick = vi.hoisted(() => ({ loading: false, open: vi.fn(() => false) }));
vi.mock("@/components/QuickActions", async (original) => ({
  ...await original<typeof import("@/components/QuickActions")>(),
  useQuickActions: () => quick.open, useQuickActionLoading: () => () => quick.loading,
}));

const found: SearchResults = {
  hits: [{ id: "person-2", kind: "member", title: "Alice Smith" }],
  query: "",
  truncated: false,
};

function Location() {
  const location = useLocation();
  return <><PageHeader title={location.pathname} /><span data-testid="location">{location.pathname}{location.search}</span></>;
}

function openPaletteAndType(text: string, strict = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = () => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/start"]}>
        <RouteFocusScope>
        <GlobalSearch />
        <Routes>
          <Route path="*" element={<Location />} />
        </Routes>
        </RouteFocusScope>
      </MemoryRouter>
    </QueryClientProvider>
  );
  const mounted = render(strict ? <StrictMode>{tree()}</StrictMode> : tree());
  fireEvent.click(screen.getByRole("button", { name: "Search or jump to" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Search or jump to" }), {
    target: { value: text },
  });
  return { client, rerender: () => mounted.rerender(tree()) };
}

beforeEach(() => {
  Object.assign(identity, { user: "user-1", family: "family-1", self: "p1", person: "p1", hidden: [], off: [] });
});
afterEach(() => {
  vi.restoreAllMocks();
});

it("shows a quick action as not ready while the people load, and runs it after", async () => {
  vi.spyOn(api, "search").mockReturnValue(new Promise(() => {}));
  quick.loading = true;
  const { rerender } = openPaletteAndType("log a dose");
  // The query has narrowed the list to this one row, so Enter means it.
  await waitFor(() => expect(screen.queryByRole("button", { name: /Log a reading/ })).toBeNull());
  const row = screen.getByRole("button", { name: /Log a dose/ }) as HTMLButtonElement;
  expect(row.disabled).toBe(true);
  expect(row.textContent).toContain("Loading people…");
  fireEvent.keyDown(screen.getByRole("textbox", { name: "Search or jump to" }), { key: "Enter" });
  expect(quick.open).not.toHaveBeenCalled();
  quick.loading = false;
  rerender();
  fireEvent.click(screen.getByRole("button", { name: /Log a dose/ }));
  expect(quick.open).toHaveBeenCalledOnce();
});

it("offers no adding for a family whose key isn't here", async () => {
  vi.spyOn(api, "search").mockReturnValue(new Promise(() => {}));
  openPaletteAndType("log a dose");
  await waitFor(() => expect(screen.getByRole("button", { name: /Log a dose/ })).toBeTruthy());
  try {
    act(() => notePendingFamilyKeys({ pending_family_keys: [{ family_id: "family-1", key_epoch: 1, code: "awaiting_family_key" }] }));
    expect(screen.queryByRole("button", { name: /Log a dose/ })).toBeNull();
  } finally { act(() => notePendingFamilyKeys({ pending_family_keys: [] })); }
  expect(screen.getByRole("button", { name: /Log a dose/ })).toBeTruthy();
});

describe("GlobalSearch when the search read fails", () => {
  it("says that private entries were left out of the answer", async () => {
    vi.spyOn(api, "search").mockImplementation(async () => {
      notePrivateOmitted("/families/family-1/search?q=zzqx", true);
      return { ...found, hits: [] };
    });
    try {
      openPaletteAndType("zzqx");
      expect(await screen.findByText(PRIVATE_OMITTED_MESSAGE)).toBeTruthy();
    } finally {
      clearPrivateOmitted();
    }
  });

  it("aFailedSearchIsNotRenderedAsNoMatches", async () => {
    const search = vi
      .spyOn(api, "search")
      .mockRejectedValueOnce(new NetworkError())
      .mockResolvedValueOnce(found);
    openPaletteAndType("zzqx");

    expect(await screen.findByText(/couldn.t search right now/i)).toBeTruthy();
    expect(screen.queryByText(/no matches/i)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /try again/i }));

    expect(await screen.findByText("Alice Smith")).toBeTruthy();
    expect(screen.queryByText(/couldn.t search right now/i)).toBeNull();
    expect(search).toHaveBeenCalledTimes(2);
  });

  it("says the search failed even when page shortcuts still match", async () => {
    vi.spyOn(api, "search").mockRejectedValue(new NetworkError());
    const page = NAV_GROUPS.flatMap((g) => g.items).find((i) => !i.hub)!;
    openPaletteAndType(page.label);

    // The "Go to" rows still answer from the client, but the missing results are said out loud
    // rather than silently absent.
    expect(await screen.findByText(/couldn.t search right now/i)).toBeTruthy();
    expect(screen.getAllByText(page.label).length).toBeGreaterThan(0);
  });

  it("says which hub a page shortcut belongs to", () => {
    vi.spyOn(api, "search").mockReturnValue(new Promise(() => {}));
    const hub = NAV_GROUPS.flatMap((g) => g.items).find((i) => i.hub?.length)!;
    openPaletteAndType(hub.hub![0].label);
    expect(screen.getAllByText(hub.label).length).toBeGreaterThan(0);
  });

  it("Enter on Try again is not taken by the palette's highlighted row", async () => {
    vi.spyOn(api, "search").mockRejectedValue(new NetworkError());
    const page = NAV_GROUPS.flatMap((g) => g.items).find((i) => !i.hub)!;
    openPaletteAndType(page.label);

    const retry = await screen.findByRole("button", { name: /try again/i });
    fireEvent.keyDown(retry, { key: "Enter" });

    // Had the palette handled it, the highlighted "Go to" row would have run and closed it.
    expect(screen.getByRole("textbox", { name: "Search or jump to" })).toBeTruthy();
  });

  it("tryAgainKeepsFocusInTheSearchBox", async () => {
    vi.spyOn(api, "search").mockRejectedValue(new NetworkError());
    openPaletteAndType("zzqx");

    const retry = await screen.findByRole("button", { name: /try again/i });
    retry.focus();
    fireEvent.click(retry);

    // The button unmounts while the re-read runs; focus must land back in the search box, not
    // fall to the dialog container.
    expect(window.document.activeElement).toBe(
      screen.getByRole("textbox", { name: "Search or jump to" }),
    );
  });

  it("enterOnTryAgainDoesNotRunTheHighlightedRow", async () => {
    const search = vi.spyOn(api, "search").mockRejectedValue(new NetworkError());
    const page = NAV_GROUPS.flatMap((g) => g.items).find((i) => !i.hub)!;
    openPaletteAndType(page.label);

    const retry = await screen.findByRole("button", { name: /try again/i });
    const before = search.mock.calls.length;
    retry.focus();
    // A keyboard Enter on a button fires keydown and then a click.
    fireEvent.keyDown(retry, { key: "Enter" });
    fireEvent.click(retry);

    await waitFor(() => expect(search.mock.calls.length).toBeGreaterThan(before));
    expect(screen.getByTestId("location").textContent).toBe("/start");
    expect(screen.getByRole("textbox", { name: "Search or jump to" })).toBeTruthy();
  });

  it("an empty answer is still 'No matches'", async () => {
    vi.spyOn(api, "search").mockResolvedValue({ hits: [], query: "zzqx", truncated: false });
    openPaletteAndType("zzqx");

    expect(await screen.findByText(/no matches for/i)).toBeTruthy();
    expect(screen.queryByText(/couldn.t search right now/i)).toBeNull();
  });

  // Twins: CaptureSearchIdentityTest / SearchRoutingTests. A scan cap can hide every match.
  it("shows the truncation warning with an empty answer and clears it on the next read", async () => {
    vi.spyOn(api, "search")
      .mockResolvedValueOnce({ hits: [], query: "zzqx", truncated: true })
      .mockResolvedValueOnce({ hits: [], query: "zzqy", truncated: false });
    openPaletteAndType("zzqx");
    expect(await screen.findByText("Some results are not shown. Refine your search.")).toBeTruthy();
    expect(screen.queryByText(/no matches for/i)).toBeNull();
    fireEvent.change(screen.getByRole("textbox"), {target: {value: "zzqy"}});
    expect(screen.queryByText("Some results are not shown. Refine your search.")).toBeNull();
    expect(await screen.findByText('No matches for “zzqy”.')).toBeTruthy();
    expect(screen.queryByText("Some results are not shown. Refine your search.")).toBeNull();
  });
});

const legacy: SearchHit = { kind: "supplement", id: "old", member_id: "p2", title: "Private sentinel" };
const regimen = (overrides: Partial<Supplement> = {}) => ({
  id: "old", member_id: "p2", kind: "medication", name: "Same name", active: false, ...overrides,
} as Supplement);
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(r => { resolve = r; });
  return { promise, resolve };
}
function answer(hit: SearchHit = legacy, truncated = false) {
  return vi.spyOn(api, "search").mockResolvedValue({ query: "sentinel", hits: [hit], truncated });
}
async function select() { fireEvent.click(await screen.findByText("Private sentinel")); }

describe("regimen search identity", () => {
  it("opts in on each request and retry and never caches private queries or hits", async () => {
    const search = vi.spyOn(api, "search").mockRejectedValueOnce(new NetworkError())
      .mockResolvedValue({ query: "sentinel", hits: [legacy], truncated: true });
    const { client } = openPaletteAndType("sentinel");
    fireEvent.click(await screen.findByRole("button", { name: /try again/i }));
    await screen.findByText("Private sentinel");
    expect(screen.getByText("Some results are not shown. Refine your search.")).toBeTruthy();
    expect(screen.getByText(/Your own private medications and supplements are included/)).toBeTruthy();
    for (const call of search.mock.calls) expect(call.slice(0, 3)).toEqual(["family-1", "sentinel", true]);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(JSON.stringify(client.getQueryCache().getAll())).not.toMatch(/sentinel|Private sentinel/);
  });

  it("resolves one legacy lookup by id and member including stopped items", async () => {
    answer();
    const lookup = deferred<Supplement[]>();
    const read = vi.spyOn(api, "listSupplements").mockReturnValue(lookup.promise);
    openPaletteAndType("sentinel");
    const hit = await screen.findByText("Private sentinel");
    fireEvent.click(hit); fireEvent.click(hit);
    expect(read).toHaveBeenCalledTimes(1);
    expect(read.mock.calls[0].slice(0, 2)).toEqual(["family-1", {member_id: "p2", include_inactive: true}]);
    await act(async () => lookup.resolve([regimen({id: "first", kind: "supplement"}), regimen()]));
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/medications/p2?item=old"));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "/medications/p2" })));
  });

  it.each([[], [regimen({member_id: "foreign"})], [regimen({kind: "custom" as Supplement["kind"]})]].map(rows => ({ rows })))( 
    "refuses missing, foreign or unsupported legacy identity", async ({ rows }) => {
      answer(); vi.spyOn(api, "listSupplements").mockResolvedValue(rows);
      openPaletteAndType("sentinel"); await select();
      expect(await screen.findByText("This item is no longer available.")).toBeTruthy();
      expect(screen.getByTestId("location").textContent).toBe("/start");
    },
  );

  it("retries a failed lookup without replacing the query or navigating", async () => {
    answer(); const lookup = vi.spyOn(api, "listSupplements").mockRejectedValueOnce(new NetworkError()).mockResolvedValue([regimen()]);
    openPaletteAndType("sentinel"); await select();
    expect(screen.getByTestId("location").textContent).toBe("/start");
    expect(await screen.findByText("Couldn't open this item. Try again.")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: /try again/i }));
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/medications/p2?item=old"));
    expect(lookup).toHaveBeenCalledTimes(2);
  });

  it.each(["medication", "supplement"] as const)("preserves a self-hidden %s route", async kind => {
    identity.hidden = [kind === "medication" ? "medications" : "supplements"];
    answer({...legacy, regimen_kind: kind});
    const lookup = vi.spyOn(api, "listSupplements");
    openPaletteAndType("sentinel"); await select();
    expect(screen.getByTestId("location").textContent).toBe(`/${kind === "medication" ? "medications" : "supplements"}/p2?item=old`);
    expect(lookup).not.toHaveBeenCalled();
  });

  it.each(["medication", "supplement"] as const)("filters known operator-off %s hits", async kind => {
    identity.off = [kind === "medication" ? "medications" : "supplements"];
    const search = answer({...legacy, regimen_kind: kind}); openPaletteAndType("sentinel");
    await waitFor(() => expect(search).toHaveBeenCalled());
    await screen.findByText(/no matches/i);
    expect(screen.queryByText("Private sentinel")).toBeNull();
  });

  it("keeps an operator-off legacy result in the palette with unavailable copy", async () => {
    identity.off = ["medications"]; answer(); vi.spyOn(api, "listSupplements").mockResolvedValue([regimen()]);
    openPaletteAndType("sentinel"); await select();
    expect(await screen.findByText("This item is currently unavailable.")).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe("/start");
  });

  it.each(["close", "user", "family", "self", "person", "boundary"])("discards a lookup after %s changes", async change => {
    answer(); const lookup = deferred<Supplement[]>(); vi.spyOn(api, "listSupplements").mockReturnValue(lookup.promise);
    const mounted = openPaletteAndType("sentinel"); await select();
    if (change === "close") fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    else if (change === "boundary") act(() => window.dispatchEvent(new Event(SESSION_ENDED_EVENT)));
    else { identity[change as "user" | "family" | "self" | "person"] = "replacement"; mounted.rerender(); }
    await act(async () => lookup.resolve([regimen()]));
    expect(screen.getByTestId("location").textContent).toBe("/start");
    expect(screen.queryByText("Private sentinel")).toBeNull();
  });

  it("ignores a late search after close and starts the next opening empty", async () => {
    const pending = deferred<SearchResults>(); vi.spyOn(api, "search").mockReturnValue(pending.promise);
    openPaletteAndType("sentinel");
    await waitFor(() => expect(api.search).toHaveBeenCalled());
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    await act(async () => pending.resolve({query: "sentinel", hits: [legacy], truncated: false}));
    fireEvent.click(screen.getByRole("button", {name: "Search or jump to"}));
    expect(screen.getByRole("textbox")).toHaveProperty("value", "");
    expect(screen.queryByText("Private sentinel")).toBeNull();
  });

  it("does not render session rejection as an empty answer", async () => {
    vi.spyOn(api, "search").mockRejectedValue(new ApiError(401, "Unauthorized"));
    openPaletteAndType("sentinel"); await screen.findByText(/couldn.t search right now/i);
    expect(screen.queryByText(/no matches/i)).toBeNull();
  });
});


describe("search request retirement", () => {
  it.each(["trailing space", "edit back", "batched edit back"])(
    "searches again after %s leaves the trimmed query unchanged", async edit => {
      // Only the debounce timeout. jsdom 31 starts its animation-frame interval on demand; one
      // started under a faked setInterval never fires again, and later tests' rAF focus stalls.
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
      try {
        const old = deferred<SearchResults>();
        const search = vi.spyOn(api, "search").mockReturnValueOnce(old.promise).mockResolvedValue(found);
        openPaletteAndType("sentinel");
        await act(async () => { await vi.advanceTimersByTimeAsync(200); });
        expect(search).toHaveBeenCalledTimes(1);
        const input = screen.getByRole("textbox");
        const change = (value: string) => fireEvent.change(input, {target: {value}});
        if (edit === "trailing space") change("sentinel ");
        else if (edit === "batched edit back") act(() => { change("sentinelx"); change("sentinel"); });
        else { change("sentinelx"); change("sentinel"); }
        expect(search.mock.calls[0][3]?.aborted).toBe(true);
        await act(async () => old.resolve({query: "sentinel", hits: [legacy], truncated: false}));
        expect(screen.queryByText("Private sentinel")).toBeNull();
        await act(async () => { await vi.advanceTimersByTimeAsync(199); });
        expect(search).toHaveBeenCalledTimes(1);
        await act(async () => { await vi.advanceTimersByTimeAsync(1); });
        expect(search).toHaveBeenCalledTimes(2);
        expect(search.mock.calls[1].slice(0, 3)).toEqual(["family-1", "sentinel", true]);
        expect(screen.getByText("Alice Smith")).toBeTruthy();
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it("restores completed results after a whitespace edit", async () => {
    const search = answer();
    openPaletteAndType("sentinel");
    expect(await screen.findByText("Private sentinel")).toBeTruthy();
    fireEvent.change(screen.getByRole("textbox"), {target: {value: "sentinel "}});
    expect(screen.queryByText("Private sentinel")).toBeNull();
    expect(await screen.findByText("Private sentinel")).toBeTruthy();
    expect(search).toHaveBeenCalledTimes(2);
  });

  it("searches after StrictMode's setup-cleanup-setup cycle", async () => {
    answer();
    openPaletteAndType("sentinel", true);
    expect(await screen.findByText("Private sentinel")).toBeTruthy();
  });

  it("retires an old response as soon as typing changes, before debounce", async () => {
    const old = deferred<SearchResults>();
    vi.spyOn(api, "search").mockReturnValueOnce(old.promise).mockResolvedValue({query: "new", hits: [], truncated: false});
    openPaletteAndType("sentinel");
    await waitFor(() => expect(api.search).toHaveBeenCalled());
    fireEvent.change(screen.getByRole("textbox"), {target: {value: "new"}});
    await act(async () => old.resolve({query: "sentinel", hits: [legacy], truncated: false}));
    expect(screen.queryByText("Private sentinel")).toBeNull();
  });
});


it.each([
  ["lab_panel", "labs", "/people/p2"],
  ["care_provider", "care_team", "/people"],
] as const)("keeps a self-hidden %s hit on its existing person fallback", async (kind, flag, target) => {
  identity.hidden = [flag];
  answer({ kind, id: "hit-2", member_id: "p2", title: "Hidden feature fixture" });
  openPaletteAndType("fixture");
  fireEvent.click(await screen.findByText("Hidden feature fixture"));
  expect(screen.getByTestId("location").textContent).toBe(target);
});

it.each(["document", "collection"] as const)("focuses the exact %s destination and reopens with no previous query", async kind => {
  answer({ kind, id: "exact-2", member_id: "p2", title: "Exact result" });
  openPaletteAndType("exact");
  fireEvent.click(await screen.findByText("Exact result"));
  const target = `/${kind === "document" ? "documents" : "collections"}/exact-2`;
  expect(screen.getByTestId("location").textContent).toBe(target);
  const heading = screen.getByRole("heading", { level: 1, name: target });
  await waitFor(() => expect(document.activeElement).toBe(heading));
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Search or jump to" }));
  expect(screen.getByRole("textbox", { name: "Search or jump to" })).toHaveProperty("value", "");
  expect(screen.queryByText("Exact result")).toBeNull();
});
