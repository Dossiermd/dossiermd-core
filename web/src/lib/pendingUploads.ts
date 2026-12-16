// Twin: android data/PendingUploads.kt ↔ ios Data/PendingUploads.swift. Change all three.
// The uploader's in-memory local copy of a file still being virus-checked, so they can open
// what they just uploaded. Never persisted; cleared on sign-out (api.ts session boundary).
// Caps are identical everywhere: 25 MB per file, 100 MB in total, oldest evicted first.
export const PENDING_UPLOAD_MAX_BYTES = 25 * 1024 * 1024;
export const PENDING_UPLOADS_TOTAL_BYTES = 100 * 1024 * 1024;

interface Entry {
  url: string;
  blob: Blob;
  bytes: number;
}

// Map iteration order is insertion order, so the first key is always the oldest.
const entries = new Map<string, Entry>();

function drop(id: string) {
  const e = entries.get(id);
  if (!e) return;
  entries.delete(id);
  URL.revokeObjectURL(e.url);
}

/** Keep a local copy; false when it exceeds the per-file cap (nothing is stored). */
export function put(id: string, blob: Blob): boolean {
  if (blob.size > PENDING_UPLOAD_MAX_BYTES) return false;
  drop(id);
  let total = blob.size;
  for (const e of entries.values()) total += e.bytes;
  for (const oldest of [...entries.keys()]) {
    if (total <= PENDING_UPLOADS_TOTAL_BYTES) break;
    total -= entries.get(oldest)!.bytes;
    drop(oldest);
  }
  entries.set(id, { url: URL.createObjectURL(blob), blob, bytes: blob.size });
  return true;
}

/** An object URL for an `<img>` (the CSP's img-src allows blob:). */
export function urlFor(id: string): string | null {
  return entries.get(id)?.url ?? null;
}

/** The stored Blob itself, for reading the bytes. Never `fetch(urlFor(id))`: the production
 *  CSP's connect-src has no blob:, so that fetch is refused. */
export function blobFor(id: string): Blob | null {
  return entries.get(id)?.blob ?? null;
}

export function evict(id: string) {
  drop(id);
}

export function clear() {
  for (const id of [...entries.keys()]) drop(id);
}
