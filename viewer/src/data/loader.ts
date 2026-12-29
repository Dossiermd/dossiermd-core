/**
 * How the archive's data actually gets into the app.
 *
 * Nothing here fetches: under `file://` a browser refuses to read a sibling file over XHR
 * or `fetch`, so every dataset is a classic script that PUSHES itself onto
 * `window.__DMD_DELIVER__` (see `./contract.ts`). This module drains that queue, replaces
 * it with a live sink so late-arriving scripts land the same way, and injects the shard
 * files a section asks for.
 *
 * Two deliberate choices:
 *
 * * **`ensureDataset` never rejects.** A missing/broken shard is a state the UI renders
 *   ("couldn't load this"), not an exception every call site has to catch — the archive is
 *   a static folder a user may have half-copied, so partial failure is ordinary.
 * * **Script sources are RELATIVE** (`viewer/data/…`). An absolute path would resolve to
 *   the filesystem root of whatever machine opened the archive.
 */
import {
  BOOT_KEY,
  BOOT_PROTOCOL,
  DATA_DIR,
  type BootPayload,
  type DatasetIndexEntry,
  type DeliverEntry,
  type ShardPayload,
} from "./contract";
import { getBootState, getSnapshot, setBootState, setDatasetState } from "./store";

declare global {
  interface Window {
    __DMD_DELIVER__?: DeliverEntry[] | { push: (entry: DeliverEntry) => void };
  }
}

/** How long a shard script may take before the load is called failed. Generous: this is a
 *  local file read, but a multi-gigabyte archive on a slow disk is a real thing. */
export const SHARD_TIMEOUT_MS = 10_000;

/** Rows delivered so far, per key, indexed by their part number. */
const delivered = new Map<string, Map<number, unknown[]>>();
/** Files whose rows are in hand, per key. */
const loadedFiles = new Map<string, Set<string>>();
/** In-flight loads, so two sections asking at once share one set of `<script>` tags. */
const inflight = new Map<string, Promise<void>>();
const inflightFiles = new Map<string, Set<string>>();
/** Per-key "has everything I asked for arrived yet?" checks, re-run on every delivery. */
const waiting = new Map<string, Set<() => void>>();

let drained = false;

/** A time window a caller cares about, matched against the dataset's shard spans. */
export interface LoadRange {
  /** Inclusive ISO lower bound (same spelling as the dataset's span field). */
  start?: string;
  /** Inclusive ISO upper bound. */
  end?: string;
}

// --- delivery ---------------------------------------------------------------------

/** Accept one `[key, part, payload]` delivery. Exported as the test seam: jsdom never
 *  executes an injected script, so tests deliver by calling this directly. */
export function ingest(entry: DeliverEntry): void {
  if (!Array.isArray(entry) || entry.length < 3) return;
  const [key, part, payload] = entry;
  if (key === BOOT_KEY) {
    ingestBoot(payload);
    return;
  }
  const rows = (payload as ShardPayload | null)?.rows;
  if (!Array.isArray(rows)) return;
  const parts = delivered.get(key) ?? new Map<number, unknown[]>();
  parts.set(Number(part) || 0, rows);
  delivered.set(key, parts);
  for (const check of [...(waiting.get(key) ?? [])]) check();
  publish(key);
}

function ingestBoot(payload: unknown): void {
  const boot = payload as BootPayload | null;
  if (!boot || typeof boot !== "object") return;
  if (boot.boot_protocol !== BOOT_PROTOCOL) {
    // Not a crash: the archive is fine, this VIEWER is the wrong one for it. The shell
    // renders "made by a newer version — data/ is still readable".
    setBootState({
      status: "mismatch",
      protocol: typeof boot.boot_protocol === "number" ? boot.boot_protocol : null,
    });
    return;
  }
  setBootState({ status: "ready", boot });
}

/**
 * Drain the queue `index.html` primed, then REPLACE it with a sink so any shard script
 * that runs later (including the ones this module injects) is ingested on arrival rather
 * than piling up in an array nobody reads again. Idempotent — safe to call at every boot.
 */
export function drainDeliverQueue(): void {
  if (drained) return;
  drained = true;
  const queue = globalThis.window?.__DMD_DELIVER__;
  if (Array.isArray(queue)) for (const entry of queue) ingest(entry);
  if (globalThis.window) globalThis.window.__DMD_DELIVER__ = { push: ingest };
}

// --- boot -------------------------------------------------------------------------

export { getBootState } from "./store";

/** The boot payload, or a clear error. Ordering is guaranteed by `<script defer>` in
 *  `index.html`, so reaching this without boot means the archive itself is incomplete. */
export function getBoot(): BootPayload {
  const state = getBootState();
  if (state.status === "ready") return state.boot;
  if (state.status === "mismatch") {
    throw new Error(
      `this archive speaks boot protocol ${state.protocol} and this viewer speaks ` +
        `${BOOT_PROTOCOL} — open it with the viewer that shipped inside it`,
    );
  }
  throw new Error(
    "viewer/data/boot.js delivered nothing — this archive looks incomplete; the data is " +
      "still readable in its data/ and documents/ folders",
  );
}

export function bootOrNull(): BootPayload | null {
  const state = getBootState();
  return state.status === "ready" ? state.boot : null;
}

function indexEntry(key: string): DatasetIndexEntry | null {
  return bootOrNull()?.datasets.find((d) => d.key === key) ?? null;
}

// --- dataset loading --------------------------------------------------------------

/** Which files a range needs. Spans are an optimisation the exporter provides only for
 *  sorted datasets, and only for the shards it could bound, so ANY gap in them means
 *  "load everything" — skipping a file we can't place would silently drop rows. */
function filesForRange(entry: DatasetIndexEntry, range?: LoadRange): string[] {
  if (!range || (!range.start && !range.end)) return entry.files;
  const spans = entry.spans;
  if (!spans || spans.length !== entry.files.length) return entry.files;
  const byFile = new Map(spans.map((s) => [s.file, s]));
  if (entry.files.some((f) => !byFile.has(f))) return entry.files;
  return entry.files.filter((file) => {
    const span = byFile.get(file)!;
    if (range.end && span.start > range.end) return false;
    if (range.start && span.end < range.start) return false;
    return true;
  });
}

/**
 * Has every shard `range` needs been delivered? This asks whether the rows in the store are the
 * WHOLE window, which the dataset's status can't tell you. The status describes the last load,
 * and that load may have been for another window: a chip change renders once before its load
 * starts, and a load still in flight ignores a new range. Or the load may still be arriving.
 */
export function rangeDelivered(key: string, range?: LoadRange): boolean {
  const entry = indexEntry(key);
  if (!entry) return false;
  const have = delivered.get(key);
  return filesForRange(entry, range).every((file) => have?.has(entry.files.indexOf(file)) === true);
}

/** The days of this dataset the export had to leave out, as the app itself lists such a day: with
 *  no content and marked `unreadable`, so no page takes it for a day with nothing logged. */
function leftOutRows(key: string): unknown[] {
  return (bootOrNull()?.manifest.unreadable_days ?? [])
    .filter((day) => day.dataset === key)
    .map((day) => ({
      id: `${key}:${day.member_id}:${day.date}`,
      member_id: day.member_id,
      unreadable: day.reason,
      ...(day.dataset === "cycle_logs"
        ? { logged_on: day.date, symptoms: [], exclude_from_processing: day.private }
        : { entry_date: day.date, text: "", tags: [], record_ids: [] }),
    }));
}

function rowsFor(key: string): unknown[] {
  const parts = delivered.get(key);
  const rows = parts ? [...parts.entries()].sort((a, b) => a[0] - b[0]).flatMap(([, part]) => part) : [];
  return [...rows, ...leftOutRows(key)];
}

/** Refresh a key's rows in the store. Status only moves to "ready" here for a dataset
 *  that arrived without anyone asking (every file delivered, no load in flight). */
function publish(key: string): void {
  const state = getSnapshot(key);
  const rows = rowsFor(key);
  if (state.status === "loading") {
    setDatasetState(key, { status: "loading", rows });
    return;
  }
  const entry = indexEntry(key);
  const have = delivered.get(key)?.size ?? 0;
  const complete = entry ? have >= entry.files.length : false;
  setDatasetState(key, {
    status: complete ? "ready" : state.status,
    rows,
    truncated: entry ? !complete : undefined,
  });
}

function finish(key: string, truncated: boolean): void {
  const state = getSnapshot(key);
  const rows = rowsFor(key);
  // Don't churn the store (and every subscriber) when nothing actually changed — parts
  // are delivered once each, so the row count is a faithful "same data" test.
  if (
    state.status === "ready" &&
    state.truncated === truncated &&
    state.rows?.length === rows.length
  ) {
    return;
  }
  setDatasetState(key, { status: "ready", rows, truncated });
}

/**
 * Make sure `key`'s rows are in the store, injecting the shard files that carry them.
 *
 * No-ops when the dataset is already loaded (or loading), so a page full of sections can
 * each ask without coordinating. `range` narrows the load to the shards whose span
 * crosses it — the rest are left on disk and the state reports itself `truncated`.
 * Resolves (never rejects) once the rows are in the store or the load has failed.
 */
export function ensureDataset(key: string, range?: LoadRange): Promise<void> {
  const pending = inflight.get(key);
  if (pending) {
    const entry = indexEntry(key);
    if (entry && filesForRange(entry, range).every(file =>
      inflightFiles.get(key)?.has(file) || delivered.get(key)?.has(entry.files.indexOf(file)))) return pending;
    return pending.then(() => {
      if (!rangeDelivered(key, range) && getSnapshot(key).status !== "error") return ensureDataset(key, range);
    });
  }

  const entry = indexEntry(key);
  if (!entry) {
    // No boot payload, or an archive that simply doesn't carry this dataset.
    if (getSnapshot(key).status !== "missing") setDatasetState(key, { status: "missing" });
    return Promise.resolve();
  }

  const loaded = loadedFiles.get(key) ?? new Set<string>();
  loadedFiles.set(key, loaded);
  const wanted = filesForRange(entry, range).filter((f) => !loaded.has(f));
  if (wanted.length === 0) {
    finish(key, loaded.size < entry.files.length);
    return Promise.resolve();
  }

  // The promise is registered BEFORE the first check, because an already-delivered
  // dataset settles synchronously — leaving a resolved promise behind in `inflight`
  // would make every later call a no-op.
  let resolve!: () => void;
  const promise = new Promise<void>((res) => {
    resolve = res;
  });
  inflight.set(key, promise);
  inflightFiles.set(key, new Set(wanted));

  setDatasetState(key, { status: "loading", rows: rowsFor(key) });
  const parts = wanted.map((f) => entry.files.indexOf(f));
  let settled = false;

  const done = (failure?: string) => {
    if (settled) return;
    settled = true;
    clearTimeout(timer);
    waiting.get(key)?.delete(check);
    inflight.delete(key);
    inflightFiles.delete(key);
    if (failure) {
      setDatasetState(key, { status: "error", error: failure, rows: rowsFor(key) });
    } else {
      finish(key, loaded.size < entry.files.length);
    }
    resolve();
  };

  const check = () => {
    const have = delivered.get(key);
    if (!have || parts.some((part) => !have.has(part))) return;
    for (const file of wanted) loaded.add(file);
    done();
  };

  const timer = setTimeout(
    () => done(`${key}: shard files did not load within ${SHARD_TIMEOUT_MS / 1000}s`),
    SHARD_TIMEOUT_MS,
  );
  const watchers = waiting.get(key) ?? new Set<() => void>();
  watchers.add(check);
  waiting.set(key, watchers);

  for (const file of wanted) {
    const script = document.createElement("script");
    script.src = `${DATA_DIR}${file}`;
    // Dynamically-created scripts default to async; the parts must arrive in order.
    script.async = false;
    script.addEventListener("error", () =>
      done(`${key}: ${DATA_DIR}${file} could not be read from this archive`),
    );
    document.head.appendChild(script);
  }
  // A script that already ran (or a dataset delivered eagerly) settles this right away.
  check();
  return promise;
}

export { getSnapshot as datasetState } from "./store";

/** Forget everything — tests only. */
export function resetLoader(): void {
  delivered.clear();
  loadedFiles.clear();
  inflight.clear();
  inflightFiles.clear();
  waiting.clear();
  drained = false;
}
