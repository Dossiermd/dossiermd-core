// Twins: Android HistoryContinuation (ui/HistoryContinuation.kt) ↔ iOS UI/HistoryContinuation.swift.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import type { CompleteHistory, HistoryPageRequest } from "@/lib/historyPage";
import { clearPrivateOmitted, notePrivateOmitted, privateKeyArrived } from "@/lib/privateOmitted";
import { HistoryContinuation, HistoryTotalsUnavailable } from "./HistoryContinuation";

type Row = { id: string };
const KEY = ["episodes", "fam", "m1"];
afterEach(() => cleanup());

function setup(history: CompleteHistory<Row>, read: (page: HistoryPageRequest) => Promise<{ items: Row[]; nextCursor: string | null }>) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  qc.setQueryData(KEY, history);
  const view = render(
    <QueryClientProvider client={qc}>
      <HistoryContinuation queryKey={KEY} history={qc.getQueryData<CompleteHistory<Row>>(KEY)} read={read} />
    </QueryClientProvider>,
  );
  return { qc, view };
}

describe("HistoryContinuation", () => {
  it("renders nothing for a complete history", () => {
    setup({ items: [{ id: "a" }], complete: true, nextCursor: null }, vi.fn());
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("loads further pages from the cursor and appends them, dedup by id", async () => {
    const read = vi.fn().mockResolvedValue({ items: [{ id: "b" }, { id: "c" }], nextCursor: null });
    const { qc } = setup({ items: [{ id: "a" }, { id: "b" }], complete: false, nextCursor: "c1" }, read);
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() => expect(qc.getQueryData<CompleteHistory<Row>>(KEY)?.complete).toBe(true));
    expect(read).toHaveBeenCalledWith({ cursor: "c1" });
    expect(qc.getQueryData<CompleteHistory<Row>>(KEY)?.items.map((r) => r.id)).toEqual(["a", "b", "c"]);
  });

  it("drops a page asked for before a private key arrived", async () => {
    let land!: (page: { items: Row[]; nextCursor: null }) => void;
    const read = vi.fn(() => new Promise<{ items: Row[]; nextCursor: null }>((done) => { land = done; }));
    const history = { items: [{ id: "a" }], complete: false, nextCursor: "c1" };
    const { qc } = setup(history, read);
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    notePrivateOmitted("/families/fam/episodes", true);
    privateKeyArrived("fam");
    await act(async () => land({ items: [{ id: "b" }], nextCursor: null }));
    expect(qc.getQueryData(KEY)).toBe(history);
    expect(await screen.findByRole("button", { name: "Load more" })).toBeTruthy();
    clearPrivateOmitted();
  });

  it("says Loading… while it walks, and keeps what is shown on failure", async () => {
    let fail!: (e: unknown) => void;
    const read = vi.fn(() => new Promise<never>((_, reject) => { fail = reject; }));
    const history = { items: [{ id: "a" }], complete: false, nextCursor: "c1" };
    const { qc } = setup(history, read);
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect((await screen.findByRole("button", { name: "Loading…" })).hasAttribute("disabled")).toBe(true);
    await act(async () => fail(new Error("offline")));
    expect(await screen.findByText("Could not load more history. Try again.")).toBeTruthy();
    expect(qc.getQueryData(KEY)).toBe(history);
    expect(screen.getByRole("button", { name: "Load more" })).toBeTruthy();
  });

  it("names a changed list and reloads from the start on the next click", async () => {
    const read = vi.fn().mockRejectedValue(new ApiError(422, "x", { code: "invalid_history_cursor" }, true));
    const { qc } = setup({ items: [{ id: "a" }], complete: false, nextCursor: "stale" }, read);
    const refetch = vi.spyOn(qc, "refetchQueries").mockResolvedValue();
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect(await screen.findByText("This list changed. Reload it from the start.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() => expect(refetch).toHaveBeenCalledWith({ queryKey: KEY, exact: true }));
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("never lands a late answer in a cache entry that moved on", async () => {
    let finish!: (v: { items: Row[]; nextCursor: string | null }) => void;
    const read = vi.fn(() => new Promise<{ items: Row[]; nextCursor: string | null }>((resolve) => { finish = resolve; }));
    const { qc } = setup({ items: [{ id: "a" }], complete: false, nextCursor: "c1" }, read);
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    const replaced = { items: [{ id: "z" }], complete: true, nextCursor: null };
    qc.setQueryData(KEY, replaced);
    await act(async () => finish({ items: [{ id: "b" }], nextCursor: null }));
    expect(qc.getQueryData(KEY)).toEqual(replaced);
  });
});

it("states that totals need the rest of the history", () => {
  render(<HistoryTotalsUnavailable />);
  expect(screen.getByText("Load the rest of this history to calculate totals.")).toBeTruthy();
});
