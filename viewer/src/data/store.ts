/**
 * The viewer's one piece of mutable state: what has been delivered so far.
 *
 * Deliberately not a React context — data arrives from classic `<script>` tags outside
 * React's control, so the store is a plain module the loader writes into and components
 * read through `useSyncExternalStore` (see `./hooks.ts`). One store, one snapshot per
 * dataset key, so two components asking for the same dataset share one load.
 *
 * Snapshots are IMMUTABLE and identity-stable: `getSnapshot` must return the same object
 * until something actually changes, or `useSyncExternalStore` re-renders forever.
 */
import type { BootPayload } from "./contract";

export type DatasetStatus = "idle" | "loading" | "ready" | "missing" | "error";

export interface DatasetState {
  status: DatasetStatus;
  /** Delivered rows, concatenated in part order. Present once `status` is "ready". */
  rows?: unknown[];
  /** True when a deliberate subset of the dataset's files was loaded (a windowed read
   *  that skipped shards outside the range), so callers know the rows aren't everything. */
  truncated?: boolean;
  /** Why the load failed — shown, never swallowed. */
  error?: string;
}

/** Boot either arrived, never arrived (broken/truncated archive), or speaks a protocol
 *  this build predates. The last one is a friendly message, not a crash. */
export type BootState =
  | { status: "ready"; boot: BootPayload }
  | { status: "missing" }
  | { status: "mismatch"; protocol: number | null };

const IDLE: DatasetState = Object.freeze({ status: "idle" });
const MISSING_BOOT: BootState = Object.freeze({ status: "missing" });

let bootState: BootState = MISSING_BOOT;
let version = 0;
const datasets = new Map<string, DatasetState>();
const listeners = new Set<() => void>();

function emit(): void {
  version += 1;
  for (const listener of [...listeners]) listener();
}

/** Bumped on every change. `useSyncExternalStore` reads THIS as the snapshot (one number,
 *  always comparable) and the hooks then read the per-key states directly — the
 *  alternative, a fresh snapshot object per key, re-renders forever. */
export function getVersion(): number {
  return version;
}

/** Subscribe to any change (boot or dataset). Returns the unsubscribe function. */
export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function getSnapshot(key: string): DatasetState {
  return datasets.get(key) ?? IDLE;
}

export function getBootState(): BootState {
  return bootState;
}

export function setDatasetState(key: string, state: DatasetState): void {
  datasets.set(key, Object.freeze(state));
  emit();
}

export function setBootState(state: BootState): void {
  bootState = Object.freeze(state);
  emit();
}

/** Wipe everything — for tests only, so each case starts from a cold archive. */
export function resetStore(): void {
  bootState = MISSING_BOOT;
  datasets.clear();
  emit();
  listeners.clear();
}
