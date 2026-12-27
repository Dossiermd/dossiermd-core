import { useSyncExternalStore } from "react";
import { BROWSER_BOUNDARY_EVENT } from "@/lib/browserSession";

/**
 * Which reads came back without their private entries. A device that holds no private key (after a
 * 72-hour recovery) gets every list less its private entries, and the server says so in this
 * response header; a page then says so too, because a list that looks whole can hide a medicine.
 *
 * TWIN: Android `ui/PrivateOmitted.kt` ↔ iOS `UI/PrivateOmitted.swift`: the header, the copy, the
 * path rule and the reset, pinned by `tests/fixtures/private_omitted_v1.json`.
 */
export const PRIVATE_OMITTED_HEADER = "X-Vault-Private-Omitted";
export const PRIVATE_OMITTED_MESSAGE =
  "Private entries are left out, because this device doesn't have the key for them.";
/** For the scanned emergency summary (web only), where every character counts. */
export const PRIVATE_OMITTED_SHORT = "Private entries left out.";

const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

export interface OmittedRead {
  /** What was read: the last part of the path that isn't an id ("lab-panels"). */
  resource: string;
  /** Whose entries, or null for a read of the whole family. */
  memberId: string | null;
}

export function omittedRead(path: string): OmittedRead | null {
  const [clean, query = ""] = path.split("?");
  const parts = clean.split("/").filter(Boolean);
  const resource = parts.filter((p) => !UUID.test(p)).pop();
  if (!resource) return null;
  const at = parts.indexOf("members");
  const inPath = at >= 0 && at + 1 < parts.length ? parts[at + 1] : null;
  return { resource, memberId: (new URLSearchParams(query).get("member_id") ?? inPath)?.toLowerCase() ?? null };
}

let reads: ReadonlyMap<string, OmittedRead> = new Map();
const listeners = new Set<() => void>();

function publish(next: ReadonlyMap<string, OmittedRead>) {
  reads = next;
  for (const l of listeners) l();
}

/** Remember what the latest answer to this read said. A condition page's tiles are one address
 *  for every page of a person, so they are kept by page: resource `hub-data/<hub id>`. */
export function notePrivateOmitted(path: string, omitted: boolean, hubId?: string): void {
  const key = hubId ? `${path}#${hubId}` : path;
  if (reads.has(key) === omitted) return;
  const read = omittedRead(path);
  if (!read) return;
  const next = new Map(reads);
  if (omitted) next.set(key, hubId ? { ...read, resource: `${read.resource}/${hubId}` } : read);
  else next.delete(key);
  publish(next);
}

/** Forget everything, or one family's reads once this device holds its private key. */
export function clearPrivateOmitted(familyId?: string): void {
  const kept = familyId
    ? [...reads].filter(([key]) => !key.toLowerCase().startsWith(`/families/${familyId.toLowerCase()}/`))
    : [];
  if (kept.length !== reads.size) publish(new Map(kept));
}

/** Whether a read of one of `resources` left private entries out. With a person, only reads of
 *  that person count: a whole-family read can't say whose entries are missing, so a page that
 *  reads the whole family asks without one. */
export function hasPrivateOmitted(resources: readonly string[], memberId?: string | null): boolean {
  const person = memberId?.toLowerCase();
  for (const r of reads.values()) {
    if (resources.includes(r.resource) && (!person || r.memberId === person)) return true;
  }
  return false;
}

export function usePrivateOmitted(resources: readonly string[], memberId?: string | null): boolean {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => hasPrivateOmitted(resources, memberId),
  );
}

if (typeof window !== "undefined") {
  window.addEventListener(BROWSER_BOUNDARY_EVENT, () => clearPrivateOmitted());
}
