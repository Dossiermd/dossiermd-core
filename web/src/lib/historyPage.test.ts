// Twin vectors: Android data/HistoryPaginationTest.kt ↔ iOS HistoryPaginationTests.swift.
import { describe, expect, it, vi } from "vitest";
import {
  HISTORY_LOAD_FAILED,
  HISTORY_LOAD_MORE,
  HISTORY_LOADING,
  HISTORY_TOTALS_UNAVAILABLE,
  collectHistoryWindow,
  continueHistory,
  type HistoryPage,
} from "./historyPage";

type Row = { id: string; note?: string };
const rows = (prefix: string, n: number): Row[] => Array.from({ length: n }, (_, i) => ({ id: `${prefix}${i}` }));

describe("collectHistoryWindow", () => {
  it("keeps an incomplete prefix when page two fails", async () => {
    const fetchPage = vi.fn()
      .mockResolvedValueOnce({ items: [{ id: "a" }], nextCursor: "older" })
      .mockRejectedValueOnce(new Error("read failed"));
    const result = await collectHistoryWindow<Row>(fetchPage, { maxPages: 20, maxBytes: 8_388_608 });
    expect(result.items.map((row) => row.id)).toEqual(["a"]);
    expect(result.complete).toBe(false);
    expect(result.nextCursor).toBe("older");
  });

  it("rejects when the first page fails (never an empty success)", async () => {
    const fetchPage = vi.fn().mockRejectedValueOnce(new Error("read failed"));
    await expect(collectHistoryWindow<Row>(fetchPage)).rejects.toThrow("read failed");
  });

  it("propagates a cancellation even after the first page", async () => {
    const ctrl = new AbortController();
    const fetchPage = vi.fn()
      .mockResolvedValueOnce({ items: [{ id: "a" }], nextCursor: "older" })
      .mockImplementationOnce(() => {
        ctrl.abort();
        return Promise.reject(new DOMException("aborted", "AbortError"));
      });
    await expect(collectHistoryWindow<Row>(fetchPage, { signal: ctrl.signal })).rejects.toThrow("aborted");
  });

  it("walks 500/500/1 to the end, sending each cursor back", async () => {
    const pages: Record<string, HistoryPage<Row>> = {
      start: { items: rows("a", 500), nextCursor: "c1" },
      c1: { items: rows("b", 500), nextCursor: "c2" },
      c2: { items: rows("c", 1), nextCursor: null },
    };
    const fetchPage = vi.fn((cursor: string | null) => Promise.resolve(pages[cursor ?? "start"]));
    const result = await collectHistoryWindow(fetchPage);
    expect(fetchPage.mock.calls.map((c) => c[0])).toEqual([null, "c1", "c2"]);
    expect(result.items).toHaveLength(1001);
    expect(result.items[result.items.length - 1]?.id).toBe("c0");
    expect(result).toMatchObject({ complete: true, nextCursor: null });
  });

  it("treats an empty terminal page as complete", async () => {
    const result = await collectHistoryWindow<Row>(() => Promise.resolve({ items: [], nextCursor: null }));
    expect(result).toEqual({ items: [], complete: true, nextCursor: null });
  });

  it("follows a short page that still carries a cursor", async () => {
    const fetchPage = vi.fn()
      .mockResolvedValueOnce({ items: [{ id: "a" }], nextCursor: "more" })
      .mockResolvedValueOnce({ items: [{ id: "b" }], nextCursor: null });
    const result = await collectHistoryWindow<Row>(fetchPage);
    expect(result.items.map((r) => r.id)).toEqual(["a", "b"]);
    expect(result.complete).toBe(true);
  });

  it("dedups rows by id across pages (first seen wins)", async () => {
    const fetchPage = vi.fn()
      .mockResolvedValueOnce({ items: [{ id: "a", note: "first" }, { id: "b" }], nextCursor: "c1" })
      .mockResolvedValueOnce({ items: [{ id: "b", note: "repeat" }, { id: "c" }], nextCursor: null });
    const result = await collectHistoryWindow<Row>(fetchPage);
    expect(result.items).toEqual([{ id: "a", note: "first" }, { id: "b" }, { id: "c" }]);
  });

  it("stops on a repeated cursor without claiming completeness", async () => {
    const fetchPage = vi.fn()
      .mockResolvedValueOnce({ items: [{ id: "a" }], nextCursor: "loop" })
      .mockResolvedValueOnce({ items: [{ id: "b" }], nextCursor: "loop" });
    const result = await collectHistoryWindow<Row>(fetchPage);
    expect(fetchPage).toHaveBeenCalledTimes(2);
    expect(result).toMatchObject({ complete: false, nextCursor: null });
    expect(result.items.map((r) => r.id)).toEqual(["a", "b"]);
  });

  it("stops at the page cap and keeps the unconsumed cursor", async () => {
    let n = 0;
    const fetchPage = vi.fn(() => {
      n += 1;
      return Promise.resolve({ items: rows(`p${n}-`, 1), nextCursor: `c${n}` });
    });
    const result = await collectHistoryWindow<Row>(fetchPage, { maxPages: 3 });
    expect(fetchPage).toHaveBeenCalledTimes(3);
    expect(result).toMatchObject({ complete: false, nextCursor: "c3" });
    expect(result.items).toHaveLength(3);
  });

  it("stops at the default 20-page / 10,000-row budget", async () => {
    let n = 0;
    const fetchPage = vi.fn(() => {
      n += 1;
      return Promise.resolve({ items: rows(`p${n}-`, 500), nextCursor: `c${n}` });
    });
    const result = await collectHistoryWindow<Row>(fetchPage);
    expect(fetchPage).toHaveBeenCalledTimes(20);
    expect(result.items).toHaveLength(10_000);
    expect(result).toMatchObject({ complete: false, nextCursor: "c20" });
  });

  // Shared vectors: Android HistoryPaginationTest.kt ↔ iOS HistoryPaginationTests.swift.
  it("consumes the page that reaches the byte budget, then stops at its cursor", async () => {
    const page = (i: number) => ({ items: [{ id: `p${i}`, note: "é".repeat(60) }], nextCursor: `c${i + 1}` });
    const size = new TextEncoder().encode(JSON.stringify(page(0).items)).length; // é is 2 bytes
    const fetchPage = vi.fn((cursor: string | null) => Promise.resolve(page(cursor ? Number(cursor.slice(1)) : 0)));
    const result = await collectHistoryWindow<Row>(fetchPage, { maxBytes: 2 * size });
    expect(fetchPage).toHaveBeenCalledTimes(2);
    expect(result.items.map((r) => r.id)).toEqual(["p0", "p1"]);
    expect(result).toMatchObject({ complete: false, nextCursor: "c2" });
  });

  it("consumes an oversized first page, so Load more always makes progress", async () => {
    const big = [{ id: "x", note: "é".repeat(60) }];
    const fetchPage = vi.fn().mockResolvedValueOnce({ items: big, nextCursor: "c1" });
    const result = await collectHistoryWindow<Row>(fetchPage, { maxBytes: 10 });
    expect(fetchPage).toHaveBeenCalledTimes(1);
    expect(result).toMatchObject({ items: big, complete: false, nextCursor: "c1" });
  });

  it("an oversized last page is still the end of the history", async () => {
    const big = [{ id: "x", note: "é".repeat(60) }];
    const result = await collectHistoryWindow<Row>(() => Promise.resolve({ items: big, nextCursor: null }), { maxBytes: 10 });
    expect(result).toEqual({ items: big, complete: true, nextCursor: null });
  });

  it("a refused later page (422 history_page_too_large) keeps the prefix and leaves its cursor unconsumed", async () => {
    const refusal = Object.assign(new Error("refused"), {
      status: 422,
      detail: { code: "history_page_too_large", message: "Choose fewer items per page." },
    });
    const fetchPage = vi.fn()
      .mockResolvedValueOnce({ items: [{ id: "a" }], nextCursor: "c1" })
      .mockResolvedValueOnce({ items: [{ id: "b" }], nextCursor: "c2" })
      .mockRejectedValueOnce(refusal);
    const result = await collectHistoryWindow<Row>(fetchPage);
    expect(fetchPage.mock.calls.map((c) => c[0])).toEqual([null, "c1", "c2"]);
    expect(result).toEqual({ items: [{ id: "a" }, { id: "b" }], complete: false, nextCursor: "c2" });
  });
});

describe("continueHistory", () => {
  it("appends further pages from the cursor and dedups by id", async () => {
    const fetchPage = vi.fn()
      .mockResolvedValueOnce({ items: [{ id: "b" }, { id: "c" }], nextCursor: null });
    const result = await continueHistory<Row>({ items: [{ id: "a" }, { id: "b" }], complete: false, nextCursor: "c1" }, fetchPage);
    expect(fetchPage).toHaveBeenCalledWith("c1");
    expect(result).toEqual({ items: [{ id: "a" }, { id: "b" }, { id: "c" }], complete: true, nextCursor: null });
  });

  it("rejects when its first page fails, so what is shown stays as it was", async () => {
    const fetchPage = vi.fn().mockRejectedValueOnce(new Error("offline"));
    await expect(continueHistory<Row>({ items: [{ id: "a" }], complete: false, nextCursor: "c1" }, fetchPage)).rejects.toThrow();
  });
});

it("pins the continuation copy", () => {
  expect(HISTORY_LOAD_MORE).toBe("Load more");
  expect(HISTORY_LOADING).toBe("Loading…");
  expect(HISTORY_LOAD_FAILED).toBe("Could not load more history. Try again.");
  expect(HISTORY_TOTALS_UNAVAILABLE).toBe("Load the rest of this history to calculate totals.");
});
