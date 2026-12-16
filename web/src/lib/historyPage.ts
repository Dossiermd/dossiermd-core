/**
 * History pages. Every history list (newborn, pregnancies + logs, episodes, genetics,
 * care team, insurance, food, workouts, lab panels and results) answers ONE newest-first page;
 * `X-Next-Cursor` names the next, older page and is absent on the last one. There is no total.
 *
 * Twins (keep the caps, the stop rules and the copy identical): Android `data/HistoryPage.kt` +
 * `ui/HistoryContinuation.kt` ↔ iOS `Data/HistoryPage.swift` + `UI/HistoryContinuation.swift`.
 * Server: `app/services/history_pages.py` (`HISTORY_MAX_LIMIT` = 500 in `app/services/read_budgets.py`).
 *
 * `collectHistoryWindow` is for a bounded window a screen shows or totals — never an unbounded
 * drain: at most 20 pages / 10,000 rows / 8 MiB of UTF-8 JSON, after which it stops with
 * `complete: false` and keeps the unconsumed cursor for "Load more" (the page that reached the
 * budget is consumed, so a walk always progresses). A short page that still carries a cursor
 * continues — the server may end a page early. A read that fails after the first page (including
 * a 422 `history_page_too_large`) returns what it already had, again `complete: false`, with the
 * FAILED page's cursor left unconsumed so "Load more" retries exactly it — a prefix is never
 * presented as the whole history. A first page that fails rejects (nothing was read, so it is a failed
 * read, never an empty list), and a cancellation always propagates.
 */

export interface HistoryPage<T> {
  items: T[];
  nextCursor: string | null;
}

export interface CompleteHistory<T> {
  items: T[];
  /** True only when the walk reached the page with no continuation. */
  complete: boolean;
  /** Where "Load more" resumes; null when complete, or when the server repeated a cursor. */
  nextCursor: string | null;
}

export interface HistoryWindowOptions {
  maxPages?: number;
  maxBytes?: number;
  signal?: AbortSignal;
}

/** The page size every collector asks for (the server's maximum). */
export const HISTORY_PAGE_LIMIT = 500;
export const HISTORY_MAX_PAGES = 20;
export const HISTORY_MAX_ROWS = 10_000;
export const HISTORY_MAX_BYTES = 8_388_608;

export const HISTORY_LOAD_MORE = "Load more";
export const HISTORY_LOADING = "Loading…";
export const HISTORY_LOAD_FAILED = "Could not load more history. Try again.";
/** Shown instead of any total, maximum or trend computed from an incomplete history. */
export const HISTORY_TOTALS_UNAVAILABLE = "Load the rest of this history to calculate totals.";

const encoder = new TextEncoder();

function isAbort(e: unknown, signal?: AbortSignal): boolean {
  return Boolean(signal?.aborted) || (e instanceof DOMException && e.name === "AbortError");
}

/** Walk sequential pages from the newest (or from `startCursor`), dedup by `id` (first seen wins). */
async function walk<T extends { id: string }>(
  fetchPage: (cursor: string | null) => Promise<HistoryPage<T>>,
  startCursor: string | null,
  seed: readonly T[],
  options: HistoryWindowOptions,
): Promise<CompleteHistory<T>> {
  const maxPages = options.maxPages ?? HISTORY_MAX_PAGES;
  const maxBytes = options.maxBytes ?? HISTORY_MAX_BYTES;
  const byId = new Map<string, T>(seed.map((row) => [row.id, row]));
  const seen = new Set<string>();
  if (startCursor !== null) seen.add(startCursor);
  let cursor = startCursor;
  let pages = 0;
  let rows = 0;
  let bytes = 0;
  for (;;) {
    let page: HistoryPage<T>;
    try {
      page = await fetchPage(cursor);
    } catch (e) {
      if (isAbort(e, options.signal) || pages === 0) throw e;
      return { items: [...byId.values()], complete: false, nextCursor: cursor };
    }
    // A page that landed is always consumed — even one that alone passes the byte budget — so
    // "Load more" always makes progress; the walk stops AFTER it, at its continuation (the
    // Android/iOS twins' rule). A page that FAILED is the one left unconsumed (above).
    bytes += encoder.encode(JSON.stringify(page.items)).length;
    pages += 1;
    rows += page.items.length;
    for (const row of page.items) if (!byId.has(row.id)) byId.set(row.id, row);
    const next = page.nextCursor;
    if (next === null) return { items: [...byId.values()], complete: true, nextCursor: null };
    // A cursor the walk already used would loop: stop, and offer no cursor to resume from.
    if (seen.has(next)) return { items: [...byId.values()], complete: false, nextCursor: null };
    seen.add(next);
    if (pages >= maxPages || rows >= HISTORY_MAX_ROWS || bytes >= maxBytes) {
      return { items: [...byId.values()], complete: false, nextCursor: next };
    }
    cursor = next;
  }
}

export function collectHistoryWindow<T extends { id: string }>(
  fetchPage: (cursor: string | null) => Promise<HistoryPage<T>>,
  options: HistoryWindowOptions = {},
): Promise<CompleteHistory<T>> {
  return walk(fetchPage, null, [], options);
}

/** "Load more": a further bounded walk from `prev.nextCursor`, appended to what is shown (dedup by
 *  `id`). Without a cursor (a repeated one) the walk restarts from the newest page. A failure of
 *  the walk's first page rejects and leaves `prev` as it was. */
export function continueHistory<T extends { id: string }>(
  prev: CompleteHistory<T>,
  fetchPage: (cursor: string | null) => Promise<HistoryPage<T>>,
  options: HistoryWindowOptions = {},
): Promise<CompleteHistory<T>> {
  return walk(fetchPage, prev.nextCursor, prev.items, options);
}

/** What a page read takes: the cursor from the previous page (null for the newest), the page
 *  size (defaults to `HISTORY_PAGE_LIMIT`) and the caller's cancellation. */
export interface HistoryPageRequest {
  cursor?: string | null;
  limit?: number;
  signal?: AbortSignal;
}

/** One page read with its filters already bound, e.g. `(page) => api.listNewbornLogs(fid, filters, page)`. */
export type HistoryRead<T> = (page: HistoryPageRequest) => Promise<HistoryPage<T>>;

/** `collectHistoryWindow` over a bound page read — the queryFn every history list uses. */
export function historyWindow<T extends { id: string }>(read: HistoryRead<T>, signal?: AbortSignal): Promise<CompleteHistory<T>> {
  return collectHistoryWindow((cursor) => read({ cursor, signal }), { signal });
}

/** A one-page history, for fixtures and Storybook mocks. */
export function historyPageOf<T>(items: T[], nextCursor: string | null = null): HistoryPage<T> {
  return { items, nextCursor };
}

/** A complete history of `items`, for fixtures and seeded caches. */
export function completeHistoryOf<T>(items: T[]): CompleteHistory<T> {
  return { items, complete: true, nextCursor: null };
}
