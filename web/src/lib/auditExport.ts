import type { AuditFilters } from "@/lib/api";
import { HISTORY_PAGE_LIMIT, type HistoryPage } from "@/lib/historyPage";
import type { AuditEntry } from "@/lib/types";

/**
 * The activity log as one JSON file: every entry matching the filters, or an error and no file.
 * TWIN: Android `ui/AuditScreen.kt` `readAuditExport` ↔ iOS `Screens/AuditExport.swift` (the limit,
 * the copy and the file's shape are identical).
 */
export const AUDIT_EXPORT_MAX_ROWS = 50_000;
export const AUDIT_EXPORT_TOO_LARGE = "Narrow the date range for this export.";
export const AUDIT_EXPORT_FAILED = "Export couldn't finish. Narrow the date range or try again.";

export class AuditExportTooLarge extends Error {}

export type AuditExportFilters = Pick<AuditFilters, "actor" | "q" | "start"> & { end: string };

/** `filters.end` is fixed by the caller, so entries recorded while the pages load stay out. */
export async function readAuditExport(
  familyId: string,
  filters: AuditExportFilters,
  readPage: (cursor: string | null, limit: number) => Promise<HistoryPage<AuditEntry>>,
): Promise<string> {
  const entries: AuditEntry[] = [];
  let cursor: string | null = null;
  do {
    const page: HistoryPage<AuditEntry> = await readPage(cursor, HISTORY_PAGE_LIMIT);
    entries.push(...page.items);
    if (entries.length > AUDIT_EXPORT_MAX_ROWS) throw new AuditExportTooLarge();
    cursor = page.nextCursor;
  } while (cursor !== null);
  const { q: query, ...bounds } = filters;
  return JSON.stringify(
    { family_id: familyId, filters: { ...bounds, query }, entries },
    // The phones leave an absent resource or reason out of the file.
    (_key, value: unknown) => value ?? undefined,
    2,
  );
}
