/**
 * Every record of a family, or of one person. `GET /families/{id}/records` answers at most 2,000
 * rows unless the caller pages, newest first, so one request can silently leave out the oldest.
 *
 * TWINS: Android `ui/FamilyRecords.kt` ↔ iOS `Data/AllRecords.swift`. Pages are read until a short
 * one, under one deadline, and a page that fails fails the whole read: a part of the list is never
 * handed out as all of it. Each page starts on the last row of the one before: when that row has
 * moved, a deletion may have pushed another out of sight, and the read starts again. A page that left
 * private entries out can be short, or empty, without being the last, and may lack that row: then the
 * page before is read once more, and a row on it that is new means the rows moved.
 */
import { api } from "./api";
import { notePrivateLeftOut, privateOmittedAnswers, type NotedRows } from "./privateOmitted";
import type { MedicalRecord } from "./types";

export const ALL_RECORDS_PAGE = 2_000;
export const ALL_RECORDS_TIMEOUT_MS = 60_000;

export async function collectAllRecords(
  readPage: (limit: number, offset: number, signal: AbortSignal) => Promise<MedicalRecord[]>,
  signal?: AbortSignal,
  /** Rises when an answer left private entries out. */
  leftOutAnswers: () => number = () => 0,
): Promise<MedicalRecord[]> {
  const controller = new AbortController();
  const stop = () => controller.abort(signal?.reason);
  if (signal?.aborted) stop();
  signal?.addEventListener("abort", stop, { once: true });
  let timedOut = false;
  const deadline = setTimeout(() => { timedOut = true; controller.abort(); }, ALL_RECORDS_TIMEOUT_MS);
  try {
    // A record added while the pages are read moves the later ones along, so a row can repeat.
    const byId = new Map<string, MedicalRecord>();
    for (let offset = 0, restarts = 0, shortBefore = false; ; ) {
      controller.signal.throwIfAborted();
      const answers = leftOutAnswers();
      const page = await readPage(ALL_RECORDS_PAGE, offset, controller.signal);
      const short = leftOutAnswers() !== answers;
      const joins = offset === 0 || (page.length > 0 && byId.has(page[0].id));
      for (const record of page) byId.set(record.id, record);
      if (!joins && (!(short || shortBefore)
        || (await readPage(ALL_RECORDS_PAGE, offset - (ALL_RECORDS_PAGE - 1), controller.signal)).some((r) => !byId.has(r.id)))) {
        if (++restarts > 2) throw new Error("Records changed while they were being read. Try again.");
        byId.clear();
        offset = 0;
        shortBefore = false;
        continue;
      }
      if (page.length < ALL_RECORDS_PAGE && !short) return [...byId.values()];
      offset += ALL_RECORDS_PAGE - 1;
      shortBefore = short;
    }
  } catch (error) {
    // Our own deadline is a failed read, not a cancelled one.
    if (timedOut) throw new Error("Reading every record took too long.");
    throw error;
  } finally {
    clearTimeout(deadline);
    signal?.removeEventListener("abort", stop);
  }
}

const readAllRecords = (familyId: string, memberId: string | null, signal: AbortSignal) =>
  collectAllRecords(
    (limit, offset, pageSignal) => api.listRecords(familyId, { ...(memberId && { member_id: memberId }), limit, offset }, pageSignal),
    signal,
    () => privateOmittedAnswers("records", memberId),
  );

/** Every record of the family. Refreshed, like the next one, by `["records", familyId]`. */
export const allRecordsQuery = (familyId: string) => ({
  queryKey: ["records", familyId, "complete", "all"],
  queryFn: ({ signal }: { signal: AbortSignal }) => readAllRecords(familyId, null, signal),
});

/** Every record of one person, and whether private ones are missing. */
export const personRecordsQuery = (familyId: string, memberId: string) => ({
  queryKey: ["records", familyId, "complete", memberId],
  queryFn: ({ signal }: { signal: AbortSignal }) =>
    notePrivateLeftOut("records", memberId, () => readAllRecords(familyId, memberId, signal)),
});

/** `select` for `personRecordsQuery` on a page that says elsewhere that private entries are missing. */
export const recordRows = (read: NotedRows<MedicalRecord>) => read.rows;
