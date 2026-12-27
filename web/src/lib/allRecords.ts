/**
 * Every record of a family, or of one person. `GET /families/{id}/records` answers at most 2,000
 * rows unless the caller pages, newest first, so one request can silently leave out the oldest.
 *
 * TWINS: Android `ui/FamilyRecords.kt` ↔ iOS `Data/AllRecords.swift`. Pages are read until a short
 * one, under one deadline, and a page that fails fails the whole read: a part of the list is never
 * handed out as all of it. Each page starts on the last row of the one before: when that row has
 * moved, a deletion may have pushed another out of sight, and the read starts again.
 */
import { api } from "./api";
import type { MedicalRecord } from "./types";

export const ALL_RECORDS_PAGE = 2_000;
export const ALL_RECORDS_TIMEOUT_MS = 60_000;

export async function collectAllRecords(
  readPage: (limit: number, offset: number, signal: AbortSignal) => Promise<MedicalRecord[]>,
  signal?: AbortSignal,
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
    for (let offset = 0, restarts = 0; ; ) {
      controller.signal.throwIfAborted();
      const page = await readPage(ALL_RECORDS_PAGE, offset, controller.signal);
      if (offset > 0 && !(page.length && byId.has(page[0].id))) {
        if (++restarts > 2) throw new Error("Records changed while they were being read. Try again.");
        byId.clear();
        offset = 0;
        continue;
      }
      for (const record of page) byId.set(record.id, record);
      if (page.length < ALL_RECORDS_PAGE) return [...byId.values()];
      offset += page.length - 1;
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

/** The query every screen that needs the whole list shares. Refreshed by `["records", familyId]`. */
export const allRecordsQuery = (familyId: string, memberId?: string) => ({
  queryKey: ["records", familyId, "complete", memberId ?? "all"],
  queryFn: ({ signal }: { signal: AbortSignal }) =>
    collectAllRecords(
      (limit, offset, pageSignal) => api.listRecords(familyId, { ...(memberId && { member_id: memberId }), limit, offset }, pageSignal),
      signal,
    ),
});
