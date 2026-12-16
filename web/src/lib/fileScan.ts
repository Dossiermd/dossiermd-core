// Twin: android ui/FileScan.kt ↔ ios UI/FileScan.swift. Change all three.
export const SCAN_PENDING_LABEL = "Checking file…";
export const SCAN_PENDING_HINT =
  "Every file is checked for viruses before it can be opened or shared. This usually takes a few seconds, or a minute or two if the checker was idle.";
export const SCAN_BLOCKED_LABEL = "Removed";
export const SCAN_BLOCKED_HINT =
  "This file didn't pass the security check, so it was removed. It was never shared.";
export const SCAN_PENDING_ERROR = "This file is still being checked. It'll be ready in a minute or two.";
export const SCAN_BLOCKED_ERROR = "This file was removed because it didn't pass the security check.";
export const FILE_BLOCKED_NOTIFICATION =
  "A file didn't pass the security check and was removed. It was never shared.";
export const FILE_BLOCKED_TITLE = "File removed";
export const SHARE_WAIT_ERROR = "You can share this file once it's been checked.";
// A metadata-only archive import (`file_available` false) never received its original.
// Final — never "checking", never "removed by the check". The server answers 410 file_unavailable.
export const FILE_UNAVAILABLE_LABEL = "Original not included";
export const FILE_UNAVAILABLE_ERROR = "Original file was not included in the archive.";

/** The row badge. `fileAvailable` false (a missing original) wins over any scan state. */
export function scanStatusLabel(
  status: string | null | undefined,
  fileAvailable: boolean | null | undefined = true,
): string | null {
  if (fileAvailable === false) return FILE_UNAVAILABLE_LABEL;
  if (status === "pending") return SCAN_PENDING_LABEL;
  if (status === "blocked") return SCAN_BLOCKED_LABEL;
  return null;
}

/** Missing/unknown approval is unavailable; hosted policy remains server-owned. A missing
 *  original (`fileAvailable` false) is never servable. */
export function isFileServable(
  status: string | null | undefined,
  fileAvailable: boolean | null | undefined = true,
): boolean {
  return fileAvailable !== false && (status === "clean" || status === "not_scanned");
}

export function scanErrorMessage(httpStatus: number, detail: string | null | undefined): string | null {
  if (httpStatus === 409 && detail === "file_scan_pending") return SCAN_PENDING_ERROR;
  if (httpStatus === 410 && detail === "file_blocked") return SCAN_BLOCKED_ERROR;
  if (httpStatus === 410 && detail === "file_unavailable") return FILE_UNAVAILABLE_ERROR;
  return null;
}

/**
 * `refetchInterval` for a list that may hold pending files: polls only while some loaded row is
 * pending, on `scanPollDelayMs` measured from when a pending row was first seen (`seen.at`, kept
 * in a ref by the caller; reset once nothing is pending).
 */
export function scanRefetchInterval(
  rows: ReadonlyArray<{ scan_status?: string | null; file_available?: boolean | null }> | undefined,
  seen: { at: number | null },
  now: number = Date.now(),
): number | false {
  // A missing original is never scanned, so it never keeps a list polling.
  if (!(rows ?? []).some((r) => r.scan_status === "pending" && r.file_available !== false)) {
    seen.at = null;
    return false;
  }
  seen.at ??= now;
  return scanPollDelayMs(now - seen.at) ?? false;
}

/** Refresh cadence while a pending file is on screen; null = stop polling. */
export function scanPollDelayMs(elapsedMs: number): number | null {
  if (elapsedMs < 120_000) return 5_000;
  if (elapsedMs < 600_000) return 30_000;
  return null;
}

/** Twin: Android/iOS FileScanGate.collectionScanStatus. A missing original (`file_available`
 *  false) counts as blocked — left out of the study, never "checking". */
export function collectionScanStatus(
  rows: ReadonlyArray<{ scan_status?: string | null; file_available?: boolean | null }>,
): string | null {
  const statuses = rows.map(r => (r.file_available === false ? "blocked" : r.scan_status));
  if (statuses.some(s => s === "pending")) return "pending";
  if (statuses.some(s => isFileServable(s))) return "clean";
  if (statuses.length && statuses.every(s => s === "blocked")) return "blocked";
  return null;
}
