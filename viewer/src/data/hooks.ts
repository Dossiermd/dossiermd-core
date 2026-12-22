/**
 * React's view of the archive.
 *
 * The data lives in a plain module (`./store.ts`) because it arrives from classic scripts
 * outside React's control, so these hooks bridge it with `useSyncExternalStore`. The
 * snapshot is the store's VERSION COUNTER, not a per-key object: a hook that built a fresh
 * snapshot object each read would re-render on every tick.
 *
 * Asking for a dataset loads it — `useDataset` fires `ensureDataset` on mount, so a
 * section just declares what it needs and renders the state it gets back (idle → loading →
 * ready / missing / error).
 */
import { useEffect, useMemo, useSyncExternalStore } from "react";
import type { BootPayload, DatasetKey, ViewerContext } from "./contract";
import { hasMemberId, type DatasetRows, type LoadedRows } from "./datasets";
import { bootOrNull, datasetState, ensureDataset, rangeDelivered, type LoadRange } from "./loader";
import { archiveMeasurementPolicy, legacyMeasurementBuckets } from "./measurement";
import { getBootState, getVersion, subscribe, type BootState, type DatasetStatus } from "./store";

/** One frozen empty array, so a dataset with no rows keeps a stable identity across
 *  renders (a fresh `[]` would defeat every downstream `useMemo`). */
const NO_ROWS: readonly never[] = Object.freeze([]);

export interface DatasetView<K extends DatasetKey> {
  status: DatasetStatus;
  rows: DatasetRows[K][];
  /** True when only part of the dataset was loaded (a windowed read). */
  truncated: boolean;
  error?: string;
}

/** Re-render this component whenever anything in the store changes. */
function useStoreVersion(): number {
  return useSyncExternalStore(subscribe, getVersion, getVersion);
}

/** The boot payload, or null when the archive is broken / speaks another protocol. */
export function useBoot(): BootPayload | null {
  useStoreVersion();
  return bootOrNull();
}

/** Boot including WHY it isn't there — the shell renders the friendly explanation. */
export function useBootState(): BootState {
  useStoreVersion();
  return getBootState();
}

/** The exporting user's feature snapshot; null = no signed-in requester, show everything. */
export function useViewerContext(): ViewerContext | null {
  return useBoot()?.viewer_context ?? null;
}

/** Load (once) and read one dataset. `range` narrows a sharded dataset to the window a
 *  chart actually draws; omit it for everything. */
export function useDataset<K extends DatasetKey>(key: K, range?: LoadRange, enabled = true): DatasetView<K> {
  useStoreVersion();
  const start = range?.start;
  const end = range?.end;
  useEffect(() => {
    if (enabled) void ensureDataset(key, start || end ? { start, end } : undefined);
  }, [key, start, end, enabled]);

  const state = datasetState(key);
  return useMemo(
    () => ({
      status: state.status,
      rows: (state.rows ?? NO_ROWS) as DatasetRows[K][],
      truncated: state.truncated === true,
      error: state.error,
    }),
    [state],
  );
}

/** Load several datasets at once — for a page that needs a handful before it can render.
 *  `ready` means every one settled (loaded, or absent from this archive). */
export function useDatasets(keys: readonly DatasetKey[]): {
  ready: boolean;
  errors: DatasetKey[];
} {
  const version = useStoreVersion();
  const signature = keys.join("|");
  useEffect(() => {
    for (const key of signature.split("|").filter(Boolean)) void ensureDataset(key);
  }, [signature]);

  return useMemo(() => {
    const list = signature.split("|").filter(Boolean) as DatasetKey[];
    const settled = (s: DatasetStatus) => s === "ready" || s === "missing" || s === "error";
    return {
      ready: list.every((key) => settled(datasetState(key).status)),
      errors: list.filter((key) => datasetState(key).status === "error"),
    };
    // `version` is the dependency that matters: it changes on every store write.
  }, [signature, version]);
}

/** Whether any of these datasets failed to load. Only watches: it asks for nothing, so a page
 *  that reads a dataset lazily (one night's sensors) isn't made to load all of it. */
export function useAnyFailed(keys: readonly DatasetKey[]): boolean {
  useStoreVersion();
  return keys.some((key) => datasetState(key).status === "error");
}

/**
 * Load a RUNTIME-CHOSEN set of datasets and read them all back at once.
 *
 * A fixed list of `useDataset` calls is right for a page that always needs the same data. The
 * report is the case where it isn't: which datasets it needs depends on which sections the
 * reader ticked, and a fixed list would pull every reading in the archive off disk to build a
 * report that only asked for conditions. `loaded`/`total` are for showing honest progress
 * instead of a spinner — this is the one place in the viewer where waiting is expected.
 */
export function useLoadedRows(keys: readonly DatasetKey[]): {
  rows: LoadedRows;
  ready: boolean;
  errors: DatasetKey[];
  loaded: number;
  total: number;
} {
  const version = useStoreVersion();
  const signature = keys.join("|");
  useEffect(() => {
    for (const key of signature.split("|").filter(Boolean)) void ensureDataset(key);
  }, [signature]);

  return useMemo(() => {
    const list = signature.split("|").filter(Boolean) as DatasetKey[];
    const settled = (s: DatasetStatus) => s === "ready" || s === "missing" || s === "error";
    const rows: Record<string, unknown[]> = {};
    const errors: DatasetKey[] = [];
    let loaded = 0;
    for (const key of list) {
      const state = datasetState(key);
      const complete = rangeDelivered(key);
      if (settled(state.status) && (state.status !== "ready" || complete)) loaded += 1;
      if (state.status === "error") errors.push(key);
      rows[key] = (complete ? state.rows ?? NO_ROWS : NO_ROWS) as unknown[];
    }
    return { rows: rows as LoadedRows, ready: loaded === list.length, errors, loaded, total: list.length };
    // `version` is the dependency that matters: it changes on every store write.
  }, [signature, version]);
}

/** Schema-4 caches are canonical. Legacy caches must be rebuilt from complete originals. */
export function useMeasurementBuckets(memberId: string | null): DatasetView<"measurements_daily"> {
  const boot = useBoot();
  const policy = useMemo(() => archiveMeasurementPolicy(boot), [boot]);
  const daily = useDataset("measurements_daily");
  const raw = useDataset("measurements", undefined, policy.schema <= 3);
  const legacy = policy.schema <= 3;
  const source = legacy ? raw : daily;
  const complete = rangeDelivered(legacy ? "measurements" : "measurements_daily");
  const rows = useMemo(() => {
    if (!complete) return [];
    const buckets = legacy ? legacyMeasurementBuckets(raw.rows, policy) : daily.rows;
    return memberId == null ? buckets : buckets.filter(b => b.member_id === memberId);
  }, [complete, legacy, raw.rows, daily.rows, policy, memberId]);
  return { ...source, rows, status: !complete && source.status === "ready" ? "loading" : source.status };
}

/**
 * One dataset narrowed to a person. `memberId` null = everyone.
 *
 * Rows with no `member_id` (routines, meal presets, plans — family-wide things) are kept
 * in both cases: they apply to whoever is selected, and dropping them would make a
 * person's page look emptier than their data is.
 */
export function useMemberRows<K extends DatasetKey>(
  key: K,
  memberId: string | null,
): DatasetView<K> {
  const view = useDataset(key);
  return useMemo(
    () => ({
      ...view,
      rows:
        memberId == null
          ? view.rows
          : view.rows.filter((r) => !hasMemberId(r) || r.member_id === memberId),
    }),
    // `view` is rebuilt only when the store changes, so it and the person are the inputs.
    [view, memberId],
  );
}
