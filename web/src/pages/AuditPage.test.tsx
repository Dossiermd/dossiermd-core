import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, NetworkError } from "@/lib/api";
import { AUDIT_EXPORT_FAILED, AUDIT_EXPORT_TOO_LARGE } from "@/lib/auditExport";
import { historyPageOf } from "@/lib/historyPage";
import type { AuditEntry } from "@/lib/types";
import * as utils from "@/lib/utils";
import { formatDateTime, titleCase } from "@/lib/utils";
import { AuditPage } from "./AuditPage";

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: unit.id } }),
}));
const unit = vi.hoisted(() => ({ id: "family-1" }));

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); unit.id = "family-1"; });

const rows = (count: number, from = 0): AuditEntry[] => Array.from({ length: count }, (_, i) => ({
  id: `e${from + i}`, action: "record_update", actor_type: "user", actor_label: "Alex",
  resource: null, reason: `Entry ${from + i}.`, created_at: "2026-10-18T12:00:00Z",
}));
/** A log of `total` entries, answered like the server: one page and the cursor of the next. */
const serve = (total: number) => vi.spyOn(api, "auditLog").mockImplementation(async (_family, _filters, page) => {
  const from = Number(page?.cursor ?? 0);
  const count = Math.min(page!.limit!, total - from);
  return historyPageOf(rows(count, from), from + count < total ? String(from + count) : null);
});
const mount = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const page = () => <QueryClientProvider client={client}><MemoryRouter><AuditPage /></MemoryRouter></QueryClientProvider>;
  const view = render(page());
  return { ...view, again: () => view.rerender(page()) };
};
const button = (name: string) => screen.findByRole("button", { name });

it("reads a log past 500 entries to its end, one page at a time, with its filters", async () => {
  const read = serve(620);
  mount();
  await screen.findByText(/Entry 0\./);
  fireEvent.click(screen.getByRole("tab", { name: "People" }));
  fireEvent.click(screen.getByRole("tab", { name: "30D" }));
  await waitFor(() => expect(read.mock.lastCall?.[1]).toMatchObject({ actor: "people", start: expect.any(String) }));
  const filters = read.mock.lastCall![1];
  read.mockClear();
  for (let loaded = 200; loaded < 800; loaded += 100) {
    fireEvent.click(await button("Load more"));
    await screen.findByText(new RegExp(`Entry ${Math.min(loaded, 620) - 1}\\.`));
  }
  expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  expect(screen.getAllByText(/Entry \d+\./)).toHaveLength(620);
  expect(read.mock.calls.map(([, sent, page]) => [sent, page?.cursor, page?.limit])).toEqual(
    [100, 200, 300, 400, 500, 600].map((from) => [filters, String(from), 100]),
  );
});

it("keeps the loaded entries when an older page fails, and retries that page", async () => {
  const read = serve(150);
  mount();
  await screen.findByText(/Entry 99\./);
  read.mockRejectedValueOnce(new NetworkError());
  fireEvent.click(await button("Load more"));
  expect((await screen.findByRole("alert")).textContent).toMatch(/Couldn't load older entries/);
  expect(screen.getByText(/Entry 0\./)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /Try again/ }));
  await screen.findByText(/Entry 149\./);
  expect(read.mock.lastCall?.[2]?.cursor).toBe("100");
});

describe("Export JSON", () => {
  const save = () => vi.spyOn(utils, "downloadGeneratedFile").mockImplementation(() => {});

  it("saves every matching entry, older pages included, in the phones' shape", async () => {
    const read = serve(1200);
    const saved = save();
    mount();
    await screen.findByText(/Entry 0\./);
    fireEvent.click(screen.getByRole("tab", { name: "System" }));
    fireEvent.click(await button("Export JSON"));
    await waitFor(() => expect(saved).toHaveBeenCalledOnce());
    expect(saved.mock.lastCall![1]).toBe("json");
    const file = JSON.parse(await saved.mock.lastCall![2].text());
    expect(Object.keys(file)).toEqual(["family_id", "filters", "entries"]);
    expect(file.family_id).toBe("family-1");
    expect(file.filters).toEqual({ actor: "system", end: expect.stringMatching(/Z$/) });
    expect(file.entries).toHaveLength(1200);
    expect(file.entries[1199]).toEqual({
      id: "e1199", action: "record_update", actor_type: "user", actor_label: "Alex",
      reason: "Entry 1199.", created_at: "2026-10-18T12:00:00Z",
    });
    const walk = read.mock.calls.filter(([, , page]) => page?.limit === 500);
    expect(walk.map(([, , page]) => page?.cursor)).toEqual([null, "500", "1000"]);
    expect(new Set(walk.map(([, sent]) => sent?.end))).toEqual(new Set([file.filters.end]));
  });

  it("uses the search box as it reads now, and a range that ends now", async () => {
    const read = serve(10);
    const saved = save();
    mount();
    await screen.findByText(/Entry 0\./);
    vi.setSystemTime("2026-10-18T09:00:00Z");
    fireEvent.click(screen.getByRole("tab", { name: "7D" }));
    await waitFor(() => expect(read.mock.lastCall?.[1]).toMatchObject({ start: "2026-10-11T09:00:00.000Z", end: undefined }));
    vi.setSystemTime("2026-10-18T15:00:00Z");
    fireEvent.change(screen.getByLabelText("Search the activity log"), { target: { value: " export " } });
    fireEvent.click(await button("Export JSON"));
    await waitFor(() => expect(saved).toHaveBeenCalledOnce());
    expect(JSON.parse(await saved.mock.lastCall![2].text()).filters)
      .toEqual({ start: "2026-10-11T15:00:00.000Z", end: "2026-10-18T15:00:00.000Z", query: "export" });
  });

  it("saves exactly 50,000 entries, and above that says so and saves nothing", async () => {
    const saved = save();
    serve(50_000);
    const { unmount } = mount();
    fireEvent.click(await button("Export JSON"));
    await waitFor(() => expect(saved).toHaveBeenCalledOnce(), { timeout: 5_000 });
    unmount();
    serve(50_001);
    mount();
    fireEvent.click(await button("Export JSON"));
    expect((await screen.findByRole("alert", {}, { timeout: 5_000 })).textContent).toBe(AUDIT_EXPORT_TOO_LARGE);
    expect(saved).toHaveBeenCalledOnce();
  });

  it("saves nothing when a page fails part-way, and says so", async () => {
    const read = serve(1200);
    const saved = save();
    mount();
    await screen.findByText(/Entry 0\./);
    const page = read.getMockImplementation()!;
    read.mockImplementation(async (...args) => {
      if (args[2]?.cursor === "500") throw new NetworkError();
      return page(...args);
    });
    fireEvent.click(await button("Export JSON"));
    expect((await screen.findByRole("alert")).textContent).toBe(AUDIT_EXPORT_FAILED);
    expect(saved).not.toHaveBeenCalled();
    expect(await button("Export JSON")).toHaveProperty("disabled", false);
  });

  it("drops an export when the family changes", async () => {
    const read = serve(10);
    const saved = save();
    const { again } = mount();
    await screen.findByText(/Entry 0\./);
    let answer!: (page: ReturnType<typeof historyPageOf<AuditEntry>>) => void;
    read.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
    fireEvent.click(await button("Export JSON"));
    const { signal } = read.mock.lastCall![2]!;
    unit.id = "family-2";
    again();
    await waitFor(() => expect(signal!.aborted).toBe(true));
    answer(historyPageOf(rows(1)));
    await button("Export JSON");
    expect(saved).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

/**
 * At 320 px the "Date range" wrapper was a plain flex
 * item, so it grew to the chips' full width and TimeRangeChips' own scroll container never
 * engaged — the page widened instead. jsdom has no layout, so this pins the class contract; the
 * real acceptance is a browser check at 320 px.
 */
describe("AuditPage date-range filter on narrow screens", () => {
  it("bounds the date-range wrapper so the chips scroll inside it", () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { staleTime: Infinity, retry: false } },
    });
    // Seed the page's initial query so nothing is fetched.
    queryClient.setQueryData(
      ["audit", "family-1", "log", {}],
      { pages: [historyPageOf([])], pageParams: [null] },
    );
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <AuditPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const wrapper = screen.getByText("Date range").parentElement!;
    expect(wrapper.classList.contains("min-w-0")).toBe(true);
    expect(wrapper.classList.contains("max-w-full")).toBe(true);
  });
});

it.each(["Action recorded.", "Legacy audit detail removed.", "2 key unwraps"])(
  "renders fixed audit reason through the activity page: %s",
  (reason) => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    queryClient.setQueryData(
      ["audit", "family-1", "log", {}],
      { pages: [historyPageOf([{ id: "safe-audit", action: "record_update", actor_type: "user", actor_label: "Alex", resource: null, reason, created_at: "2026-10-18T12:00:00Z" }])], pageParams: [null] },
    );
    render(<QueryClientProvider client={queryClient}><MemoryRouter><AuditPage /></MemoryRouter></QueryClientProvider>);
    expect(screen.getByText(reason, { exact: false })).toBeTruthy();
    expect(screen.getByText("Alex", { exact: false })).toBeTruthy();
    expect(screen.getByText(titleCase("record_update"))).toBeTruthy();
    expect(screen.getByText(formatDateTime("2026-10-18T12:00:00Z"), { exact: false })).toBeTruthy();
  },
);
