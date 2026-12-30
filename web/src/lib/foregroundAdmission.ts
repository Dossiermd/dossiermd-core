// Foreground admission retries: a bounded server lane (password KDF, ZIP builds,
// the parser, or the restore gate) refused with an exact JSON 503 and a Retry-After.
// The kind is decided by the CODE, never by the wait: busy and unavailable can carry the
// same wait and still say different things.
// Twins: Android ui/ForegroundAdmission.kt ↔ iOS UI/ForegroundAdmission.swift.
import { parseAuthRetry, type AuthRetry } from "@dossiermd/shared/authRetry";
import { remainingAuthRetry, retryWaitText, SECURITY_STORE_UNAVAILABLE } from "./authMessages";
import { RESTORE_GATE_BUSY_MESSAGE, reportRetryDelaySeconds, retryAfterHeaderSeconds } from "./reportAvailability";
import { policyDeniedMessage } from "./targetPolicy";
import { MEMBER_LIMIT_MESSAGE, PERSON_CREATION_LIMIT_MESSAGE, STORAGE_LIMIT_MESSAGE } from "./quotaMessages";

export type ForegroundCode =
  | "kdf_busy"
  | "zip_busy"
  | "parser_busy"
  | "catalogue_busy"
  | "parser_unavailable"
  | "security_store_unavailable"
  | "restore_gate_busy"
  | "kms_busy";

export type ForegroundRetryKind = "busy" | "unavailable" | "security_store_unavailable";

export interface ForegroundRetry {
  kind: ForegroundRetryKind;
  code: ForegroundCode;
  wait: AuthRetry;
}

export const FOREGROUND_BUSY_PREFIX = "This is busy. ";
export const FOREGROUND_UNAVAILABLE_PREFIX = "This is temporarily unavailable. ";

// `catalogue_busy` is the catalogue typeahead's bounded search lane.
// `kms_busy` is the key service's fair-admission refusal (per family, per login, or
// server-wide). A 503: never a session end, a vault wipe or a dropped capture.
const BUSY_CODES: ReadonlySet<string> = new Set(["kdf_busy", "zip_busy", "parser_busy", "catalogue_busy", "kms_busy"]);

/** The copy for a PERSISTED job's busy failure code. A stored job has no live
 *  Retry-After, so it never invents a timer; unknown codes are undefined (the caller keeps
 *  its own text). Twins: Android `foregroundJobMessage` ↔ iOS `foregroundJobMessage`. */
export const FOREGROUND_JOB_BUSY_MESSAGE = "This is busy. Try again shortly.";

export function foregroundJobMessage(code: string | null | undefined): string | undefined {
  return code && BUSY_CODES.has(code) ? FOREGROUND_JOB_BUSY_MESSAGE : undefined;
}

/** The copy for a FAILED background export, backup or import row. The server stores a
 *  fixed value (`export_failed`, `kms_busy`, `zip_busy`, `policy_denied`,
 *  `export_authorization_changed`, `recovery_cancelled`, `export_too_large`, `backup_too_large`, and for an import `archive_invalid`,
 *  `archive_unsupported`, `archive_too_large`, `archive_source_gone` or a quota code); anything else (an older row's exception
 *  text, or no value) reads as one fixed sentence. The stored value itself is never rendered.
 *  An older server stored the build-busy sentence instead of `zip_busy`; it reads
 *  as the same busy copy.
 *  Twins: Android `exportJobErrorMessage` ↔ iOS `exportJobErrorMessage`. */
export const EXPORT_JOB_FAILED_MESSAGE = "This couldn't be completed. Try again.";
export const LEGACY_BUILD_BUSY_ERROR = "Build is busy. Try again shortly.";
export const EXPORT_JOB_AUTHORITY_CHANGED_MESSAGE = "Prepare a new archive.";
export const EXPORT_JOB_RECOVERY_CANCELLED_MESSAGE = "Cancelled during a service restore. Try again.";
export const EXPORT_JOB_ARCHIVE_INVALID_MESSAGE = "This archive couldn't be read. Export a new archive and try again.";
export const EXPORT_JOB_ARCHIVE_UNSUPPORTED_MESSAGE =
  "This isn't an archive this version of DossierMD can import. Check you chose a DossierMD archive.";
export const EXPORT_JOB_ARCHIVE_TOO_LARGE_MESSAGE = "This archive is too large to import here. Ask your operator to raise the limit.";
export const EXPORT_JOB_SOURCE_GONE_MESSAGE = "The uploaded archive is no longer available. Upload it again.";
export const EXPORT_JOB_TOO_LARGE_MESSAGE = "This is too large to prepare in the background. Download it directly, or ask your operator to raise the limit.";
export const EXPORT_JOB_BACKUP_TOO_LARGE_MESSAGE = "This family has more data than one backup can hold. Ask your operator for help.";

const IMPORT_QUOTA_MESSAGES: ReadonlyMap<string, string> = new Map([
  ["member_limit_reached", MEMBER_LIMIT_MESSAGE],
  ["storage_limit_reached", STORAGE_LIMIT_MESSAGE],
  ["person_creation_limit", PERSON_CREATION_LIMIT_MESSAGE],
]);

export function exportJobErrorMessage(error: string | null | undefined): string {
  const known = foregroundJobMessage(error) ?? policyDeniedMessage(error);
  if (known) return known;
  if (error === LEGACY_BUILD_BUSY_ERROR) return FOREGROUND_JOB_BUSY_MESSAGE;
  if (error === "export_authorization_changed") return EXPORT_JOB_AUTHORITY_CHANGED_MESSAGE;
  if (error === "recovery_cancelled") return EXPORT_JOB_RECOVERY_CANCELLED_MESSAGE;
  if (error === "archive_invalid") return EXPORT_JOB_ARCHIVE_INVALID_MESSAGE;
  if (error === "archive_unsupported") return EXPORT_JOB_ARCHIVE_UNSUPPORTED_MESSAGE;
  if (error === "archive_too_large") return EXPORT_JOB_ARCHIVE_TOO_LARGE_MESSAGE;
  if (error === "archive_source_gone") return EXPORT_JOB_SOURCE_GONE_MESSAGE;
  if (error === "export_too_large") return EXPORT_JOB_TOO_LARGE_MESSAGE;
  if (error === "backup_too_large") return EXPORT_JOB_BACKUP_TOO_LARGE_MESSAGE;
  return (error && IMPORT_QUOTA_MESSAGES.get(error)) || EXPORT_JOB_FAILED_MESSAGE;
}

/** Exact status + code only; anything else (unknown 503, HTML 503, 409, 429) is not a
 *  foreground retry. Waits are normalized at receipt (`nowEpochSeconds`). */
export function foregroundRetry(
  status: number,
  code: string | null | undefined,
  retryAfter: string | null | undefined,
  responseDate: string | null | undefined,
  nowEpochSeconds: number,
): ForegroundRetry | undefined {
  if (status !== 503 || !code) return undefined;
  if (BUSY_CODES.has(code)) {
    return { kind: "busy", code: code as ForegroundCode, wait: parseAuthRetry(retryAfter, responseDate, nowEpochSeconds, 1) };
  }
  if (code === "parser_unavailable") {
    return { kind: "unavailable", code, wait: parseAuthRetry(retryAfter, responseDate, nowEpochSeconds, 5) };
  }
  if (code === "security_store_unavailable") {
    // The fixed five-second wait and sentence, whatever an incidental header says.
    return {
      kind: "security_store_unavailable",
      code,
      wait: { ...parseAuthRetry("5", null, nowEpochSeconds), securityStoreUnavailable: true },
    };
  }
  if (code === "restore_gate_busy") {
    // positive delta-seconds, else 1 second (an HTTP-date or invalid header included).
    const seconds = reportRetryDelaySeconds(status, code, retryAfterHeaderSeconds(retryAfter)) ?? 1;
    return { kind: "busy", code, wait: parseAuthRetry(String(seconds), null, nowEpochSeconds) };
  }
  return undefined;
}

export function foregroundWaitMessage(retry: ForegroundRetry, formattedDeadline: string): string {
  if (retry.kind === "security_store_unavailable") return SECURITY_STORE_UNAVAILABLE;
  if (retry.code === "restore_gate_busy") return RESTORE_GATE_BUSY_MESSAGE;
  const prefix = retry.kind === "busy" ? FOREGROUND_BUSY_PREFIX : FOREGROUND_UNAVAILABLE_PREFIX;
  return `${prefix}${retryWaitText(retry.wait, formattedDeadline)}`;
}

/** Remaining time from the ORIGINAL receipt deadline; the kind and code never change. */
export function remainingForegroundRetry(retry: ForegroundRetry, nowEpochSeconds: number): ForegroundRetry {
  return { ...retry, wait: remainingAuthRetry(retry.wait, nowEpochSeconds) };
}

/** Structural adapter (no runtime import of api.ts): only DossierMD's own JSON 503 with an
 *  exact code qualifies, and the deadline captured at receipt is kept. */
export function foregroundRetryFromError(error: unknown, nowEpochSeconds = Date.now() / 1000): ForegroundRetry | undefined {
  const e = error as {
    foregroundRetry?: ForegroundRetry; status?: number; detail?: unknown; isApiResponse?: boolean;
  } | null;
  if (!e || e.isApiResponse !== true) return undefined;
  if (e.foregroundRetry) return e.foregroundRetry;
  const code = (e.detail as { code?: unknown } | null)?.code;
  return foregroundRetry(e.status ?? 0, typeof code === "string" ? code : null, null, null, nowEpochSeconds);
}
