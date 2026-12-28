import { useSyncExternalStore } from "react";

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
/** What an empty list says then: nothing found is no proof that there is nothing. */
export const PRIVATE_NONE_SHOWN = "None shown. Private entries are left out.";

const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

const LINKS = "document-links";
/** The resource of one record's linked files. */
export const linkedDocumentsOf = (recordId: string) => `${LINKS}/${recordId.toLowerCase()}`;

/** The records read narrowed to hereditary ones. */
export const HEREDITARY_RECORDS = "hereditary-records";

export interface OmittedRead {
  /** What was read: the last part of the path that isn't an id ("lab-panels"). */
  resource: string;
  /** Whose entries, or null for a read of the whole family. */
  memberId: string | null;
}

export function omittedRead(path: string): OmittedRead | null {
  const [clean, query = ""] = path.split("?");
  const parts = clean.split("/").filter(Boolean);
  const last = parts.filter((p) => !UUID.test(p)).pop();
  if (!last) return null;
  const params = new URLSearchParams(query);
  // One record's linked files say so on that record only, and the pedigree's own read (web only)
  // holds hereditary records alone, so another list's private records don't count there.
  const resource = last === LINKS ? linkedDocumentsOf(parts[parts.indexOf("records") + 1])
    : params.get("is_hereditary") === "true" ? HEREDITARY_RECORDS : last;
  const at = parts.indexOf("members");
  const inPath = at >= 0 && at + 1 < parts.length ? parts[at + 1] : null;
  return { resource, memberId: (params.get("member_id") ?? inPath)?.toLowerCase() ?? null };
}

let reads: ReadonlyMap<string, OmittedRead> = new Map();
const listeners = new Set<() => void>();
const answers = new Map<string, number>();
const answerKey = (resource: string, memberId: string | null) => `${resource}|${memberId?.toLowerCase() ?? ""}`;

function publish(next: ReadonlyMap<string, OmittedRead>) {
  reads = next;
  for (const l of listeners) l();
}

/** Remember what the latest answer to this read said. A condition page's tiles are one address
 *  for every page of a person, so they are kept by page: resource `hub-data/<hub id>`. */
export function notePrivateOmitted(path: string, omitted: boolean, hubId?: string): void {
  const key = hubId ? `${path}#${hubId}` : path;
  const read = omittedRead(path);
  if (!read) return;
  if (omitted) {
    const count = answerKey(read.resource, read.memberId);
    answers.set(count, (answers.get(count) ?? 0) + 1);
  }
  if (reads.has(key) === omitted) return;
  const next = new Map(reads);
  if (omitted) next.set(key, hubId ? { ...read, resource: `${read.resource}/${hubId}` } : read);
  else next.delete(key);
  publish(next);
}

/** How many answers so far left something out of this read of one person's `resource` (null: of the
 *  whole family's). A rise across a fetch means that fetch did, or one beside it, which errs towards
 *  saying so. */
export const privateOmittedAnswers = (resource: string, memberId: string | null) =>
  answers.get(answerKey(resource, memberId)) ?? 0;

/** Rows with whether private entries are missing from them, for a page that must never show one
 *  without the other: the note of a read ends when the key arrives, before the rows are read again. */
export interface NotedRows<T> {
  rows: T[];
  privateLeftOut: boolean;
}

export async function notePrivateLeftOut<T>(
  resource: string, memberId: string | null, read: () => Promise<T[]>,
): Promise<NotedRows<T>> {
  const before = privateOmittedAnswers(resource, memberId);
  const rows = await read();
  return { rows, privateLeftOut: privateOmittedAnswers(resource, memberId) !== before };
}

const isOf = (familyId: string, key: string) =>
  key.toLowerCase().startsWith(`/families/${familyId.toLowerCase()}/`);

/** Forget everything, or one family's reads once this device holds its private key. */
export function clearPrivateOmitted(familyId?: string): void {
  const kept = familyId ? [...reads].filter(([key]) => !isOf(familyId, key)) : [];
  if (kept.length !== reads.size) publish(new Map(kept));
}

/** Whether a read of one of `resources` left private entries out. With a person, only reads of
 *  that person count: a whole-family read can't say whose entries are missing, so a page that
 *  reads the whole family asks without one, and names the family it shows. */
export function hasPrivateOmitted(resources: readonly string[], memberId?: string | null, familyId?: string): boolean {
  const person = memberId?.toLowerCase();
  for (const [key, r] of reads) {
    if (!resources.includes(r.resource)) continue;
    if (person ? r.memberId === person : !familyId || isOf(familyId, key)) return true;
  }
  return false;
}

/** Whether the page of `resource` at `offset` left private entries out: it can then be short, or
 *  empty, without being the last. */
export function pageLeftPrivateOut(familyId: string, resource: string, offset: number): boolean {
  for (const [key, r] of reads) {
    if (r.resource !== resource || !isOf(familyId, key)) continue;
    if ((new URLSearchParams(key.split("?")[1]).get("offset") ?? "0") === String(offset)) return true;
  }
  return false;
}

export function usePrivateOmitted(resources: readonly string[], memberId?: string | null, familyId?: string): boolean {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => hasPrivateOmitted(resources, memberId, familyId),
  );
}
