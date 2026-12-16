/**
 * `localStorage` that can never throw.
 *
 * The viewer runs from `file://`, where the origin is opaque: Chrome refuses
 * `window.localStorage` outright in some configurations, Firefox partitions it per file,
 * and a private window can throw on write. None of that is worth an exception — every
 * value stored here is a convenience (which person was selected, which tab was open), so
 * a failure degrades to an in-memory map that lasts the session.
 *
 * Web's equivalent guard lives in `web/src/lib/utils.ts`; this is the offline twin, kept
 * separate because it must not drag the app's storage keys or providers into this bundle.
 */
const memory = new Map<string, string>();

function backing(): Storage | null {
  try {
    const store = globalThis.localStorage;
    // Touch it: merely reading the property can throw, and so can the first access.
    const probe = "__dmd_probe__";
    store.setItem(probe, "1");
    store.removeItem(probe);
    return store;
  } catch {
    return null;
  }
}

export const safeStorage = {
  get(key: string): string | null {
    const store = backing();
    if (!store) return memory.get(key) ?? null;
    try {
      return store.getItem(key);
    } catch {
      return memory.get(key) ?? null;
    }
  },
  set(key: string, value: string): void {
    memory.set(key, value);
    try {
      backing()?.setItem(key, value);
    } catch {
      /* memory already holds it — a persistence failure is not an error here */
    }
  },
  remove(key: string): void {
    memory.delete(key);
    try {
      backing()?.removeItem(key);
    } catch {
      /* as above */
    }
  },
};
