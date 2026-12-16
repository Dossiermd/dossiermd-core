/**
 * Report/link availability copy and retry timing. Display only, never authority:
 * the server decides; a client only says what it was told, in one fixed sentence.
 *
 * TWINS (copy byte-identical, change together): Android `ui/Roles.kt` ↔ iOS `UI/Roles.swift`;
 * server `app/services/report_share.py` REPORT_UNAVAILABLE + `app/services/share_link.py`
 * LINK_UNAVAILABLE.
 */

export const REPORT_UNAVAILABLE_MESSAGE = "This report is unavailable.";
export const LINK_UNAVAILABLE_MESSAGE = "This link has expired or is unavailable.";
export const RESTORE_REPLAY_MESSAGE = "Your records are being restored. Please try again shortly.";
export const RESTORE_GATE_BUSY_MESSAGE = "The service is busy. Please try again shortly.";
export const REPORT_RETRY_LABEL = "Try again";

export const RESTORE_REPLAY_CODE = "restore_replay_pending";
export const RESTORE_GATE_BUSY_CODE = "restore_gate_busy";

/** Fixed copy for a report/link operation's refusal, or null for an unrelated failure.
 *  404/410 are terminal (withdrawn); only the exact recovery and busy 503 codes are
 *  temporary. A scan `410 file_blocked` is never read as a report withdrawal. */
export function reportAvailabilityMessage(
  status: number,
  code: string | null,
  publicLink: boolean,
): string | null {
  if (status === 503 && code === RESTORE_REPLAY_CODE) return RESTORE_REPLAY_MESSAGE;
  if (status === 503 && code === RESTORE_GATE_BUSY_CODE) return RESTORE_GATE_BUSY_MESSAGE;
  if (status === 404 || (status === 410 && code !== "file_blocked")) {
    return publicLink ? LINK_UNAVAILABLE_MESSAGE : REPORT_UNAVAILABLE_MESSAGE;
  }
  return null;
}

/** Seconds before an explicit retry is offered: only the exact recovery/busy refusals, a
 *  finite positive delta rounded up, else the fallback (5 s replay, 1 s busy). Null for
 *  every other failure — a terminal refusal offers no retry at all. */
export function reportRetryDelaySeconds(
  status: number,
  code: string | null,
  retryAfterSeconds: number | null,
): number | null {
  const fallback =
    status === 503 && code === RESTORE_REPLAY_CODE
      ? 5
      : status === 503 && code === RESTORE_GATE_BUSY_CODE
        ? 1
        : null;
  if (fallback === null) return null;
  if (retryAfterSeconds === null || !Number.isFinite(retryAfterSeconds) || retryAfterSeconds <= 0) {
    return fallback;
  }
  return Math.ceil(retryAfterSeconds);
}

/** A Retry-After header as delta-seconds (ASCII digits only); an HTTP-date, a sign, a
 *  fraction or anything else is "not given", so the caller's fallback applies. */
export function retryAfterHeaderSeconds(header: string | null | undefined): number | null {
  const value = (header ?? "").trim();
  return /^[0-9]{1,9}$/.test(value) ? parseInt(value, 10) : null;
}

/** The structured `detail.code` of an error body, or a bare string detail token. */
export function errorDetailCode(detail: unknown): string | null {
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object" && "code" in detail) {
    const code = (detail as { code?: unknown }).code;
    return typeof code === "string" ? code : null;
  }
  return null;
}

/** The SSE stream's fixed recovery frame (`event: recovery`, app/api/events.py): the
 *  reconnect floor in seconds, or null for anything else. Only the two exact codes; a finite
 *  positive delay rounded up, else 5 s replay / 1 s busy. Twins: Android `ui/Roles.kt`
 *  `recoveryFrameDelaySeconds` ↔ iOS `UI/Roles.swift` `recoveryFrameDelaySeconds`. */
export function recoveryFrameDelaySeconds(data: unknown): number | null {
  let frame: unknown = data;
  if (typeof data === "string") {
    try {
      frame = JSON.parse(data);
    } catch {
      return null;
    }
  }
  if (!frame || typeof frame !== "object") return null;
  const { code, retry_after_seconds: delay } = frame as { code?: unknown; retry_after_seconds?: unknown };
  const status = code === RESTORE_REPLAY_CODE ? 503 : code === RESTORE_GATE_BUSY_CODE ? 503 : null;
  if (status === null) return null;
  return reportRetryDelaySeconds(status, code as string, typeof delay === "number" ? delay : null);
}

/** A refused stream-ticket mint's reconnect floor in seconds: the exact recovery or busy
 *  503 only (never a session-ending answer), else null. */
export function recoveryRefusalDelaySeconds(failure: {
  status: number;
  detail?: unknown;
  retryAfterSeconds?: number;
}): number | null {
  return reportRetryDelaySeconds(
    failure.status,
    errorDetailCode(failure.detail),
    failure.retryAfterSeconds ?? null,
  );
}
