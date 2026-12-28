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

/** What a page changes while it asks the same question. */
const MOVING = ["start", "end", "since", "until", "q"];

/** The same question asked again, whatever its dates or search words are now: the same list, person,
 *  filters and page. */
export function omittedReadShape(key: string): string {
  const [address, hub = ""] = key.split("#");
  const [path, query = ""] = address.split("?");
  const names = [...new URLSearchParams(query)].map(([name, value]) =>
    MOVING.includes(name) ? name : `${name}=${value}`);
  return `${path}?${names.sort().join("&")}#${hub}`.toLowerCase();
}

let reads: ReadonlyMap<string, OmittedRead> = new Map();
/** The reads above that were answered before the private key arrived: their rows are still short. */
const beforeKey = new Set<string>();
const listeners = new Set<() => void>();
const answers = new Map<string, number>();
const answerKey = (resource: string, memberId: string | null) => `${resource}|${memberId?.toLowerCase() ?? ""}`;

function publish(next: ReadonlyMap<string, OmittedRead>) {
  reads = next;
  for (const l of listeners) l();
}

let arrivals = 0;
/** How often a private key has arrived: taken when a read is sent, for [notePrivateOmitted]. */
export const privateKeyArrivals = () => arrivals;

/** Remember what the latest answer to this read said. A condition page's tiles are one address
 *  for every page of a person, so they are kept by page: resource `hub-data/<hub id>`. `sentAt`:
 *  [privateKeyArrivals] when it was sent. A read sent without the key that has arrived since is
 *  short too, so it is asked for again. */
export function notePrivateOmitted(path: string, omitted: boolean, hubId?: string, sentAt = arrivals): void {
  const key = hubId ? `${path}#${hubId}` : path;
  const read = omittedRead(path);
  if (!read) return;
  if (omitted) {
    const count = answerKey(read.resource, read.memberId);
    answers.set(count, (answers.get(count) ?? 0) + 1);
  }
  if (omitted) {
    const late = sentAt !== arrivals;
    if (late) beforeKey.add(key);
    else beforeKey.delete(key);
    if (!reads.has(key)) {
      publish(new Map(reads).set(key, hubId ? { ...read, resource: `${read.resource}/${hubId}` } : read));
    }
    if (late) for (const reread of rereads) reread();
    return;
  }
  // A page can ask again with other dates, and never repeat the address noted before the key.
  const again = beforeKey.size ? omittedReadShape(key) : null;
  const ended = [...reads.keys()].filter((k) => k === key || (beforeKey.has(k) && omittedReadShape(k) === again));
  if (!ended.length) return;
  const next = new Map(reads);
  for (const k of ended) {
    next.delete(k);
    beforeKey.delete(k);
  }
  publish(next);
}

/** How many answers so far left something out of this read of one person's `resource` (null: of the
 *  whole family's). A rise across a fetch means that fetch did, or one beside it, which errs towards
 *  saying so. */
export const privateOmittedAnswers = (resource: string, memberId: string | null) =>
  answers.get(answerKey(resource, memberId)) ?? 0;

/** Rows with whether private entries are missing from them, for a page that must never show one
 *  without the other: the note of a read ends with its next whole answer, whoever asked. */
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

/** Forget everything: another login's lists. */
export function clearPrivateOmitted(): void {
  beforeKey.clear();
  if (reads.size) publish(new Map());
}

const rereads = new Set<() => void>();
/** `reread` runs when lists on screen can be read again with a private key that has arrived. */
export function onPrivateKeyArrived(reread: () => void): () => void {
  rereads.add(reread);
  return () => rereads.delete(reread);
}

/** This device now holds a family's private key. Rows already read are still short, so each note
 *  stays until its list is read again, which is asked for here. */
export function privateKeyArrived(familyId: string): void {
  arrivals += 1;
  const short = [...reads.keys()].filter((key) => isOf(familyId, key));
  if (!short.length) return;
  for (const key of short) beforeKey.add(key);
  for (const reread of rereads) reread();
}

/** Every list still open has been read again since the key arrived: the notes from before it are
 *  about rows no page shows. */
export function forgetReadsBeforeKey(): void {
  if (!beforeKey.size) return;
  const next = new Map([...reads].filter(([key]) => !beforeKey.has(key)));
  beforeKey.clear();
  publish(next);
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
