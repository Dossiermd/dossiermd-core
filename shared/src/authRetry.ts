// Twins: Android ui/AuthMessages.kt ↔ iOS UI/AuthMessages.swift.
// Shared by browser cookie-session admission and the web authMessages re-exports.
export interface AuthRetry {
  retryAfterSeconds: number;
  deadlineEpochSeconds: number;
  afterDate: boolean;
  securityStoreUnavailable?: boolean;
}

// Shared representable calendar range, not a wait cap. Inputs outside it use the legacy fallback.
const MAX_EPOCH_SECONDS = 253402300799;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const trimHTTP = (s: string) => s.replace(/^[ \t\r\n]+|[ \t\r\n]+$/g, "");

function httpDate(raw: string | null | undefined, nowEpochSeconds: number): number | undefined {
  if (!raw) return undefined;
  const value = trimHTTP(raw);
  let day: string, month: string, year: string, hour: string, minute: string, second: string;
  const imf = /^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), ([0-9]{2}) ([A-Z][a-z]{2}) ([0-9]{4}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) (?:GMT|UTC)$/.exec(value);
  const rfc850 = /^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), ([0-9]{2})-([A-Z][a-z]{2})-([0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) (?:GMT|UTC)$/.exec(value);
  const asctime = /^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) ([A-Z][a-z]{2}) ( [0-9]|[0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) ([0-9]{4})$/.exec(value);
  if (imf) [, day, month, year, hour, minute, second] = imf;
  else if (rfc850) {
    [, day, month, year, hour, minute, second] = rfc850;
    const currentYear = new Date(nowEpochSeconds * 1000).getUTCFullYear();
    let candidate = Math.floor(currentYear / 100) * 100 + Number(year);
    if (candidate > currentYear + 50) candidate -= 100;
    year = String(candidate);
  } else if (asctime) [, month, day, hour, minute, second, year] = asctime;
  else return undefined;
  const m = MONTHS.indexOf(month), y = Number(year), d = Number(day);
  const h = Number(hour), min = Number(minute), sec = Number(second);
  if (m < 0 || y < 1 || d < 1 || d > 31 || h > 23 || min > 59 || sec > 59) return undefined;
  const date = new Date(0);
  date.setUTCFullYear(y, m, d);
  date.setUTCHours(h, min, sec, 0);
  if (date.getUTCFullYear() !== y || date.getUTCMonth() !== m || date.getUTCDate() !== d) return undefined;
  return date.getTime() / 1000;
}

/** `fallbackSeconds` (default 60, the unchanged auth meaning) applies only when the header
 *  is absent or invalid; a valid 60-second header is never mistaken for it (the busy-lane refusal passes
 *  1 for a busy lane and 5 for an unavailable one). */
export function parseAuthRetry(
  retryAfter: string | null | undefined, responseDate: string | null | undefined, nowEpochSeconds: number,
  fallbackSeconds = 60,
): AuthRetry {
  const value = retryAfter == null ? "" : trimHTTP(retryAfter);
  let seconds: number | undefined;
  if (/^[0-9]+$/.test(value)) seconds = Number(value);
  else {
    const date = httpDate(value, nowEpochSeconds);
    if (date !== undefined) seconds = Math.max(1, Math.ceil(date - (httpDate(responseDate, nowEpochSeconds) ?? nowEpochSeconds)));
  }
  if (seconds === undefined || !Number.isSafeInteger(seconds) || seconds <= 0 || nowEpochSeconds + seconds > MAX_EPOCH_SECONDS) {
    seconds = fallbackSeconds;
  }
  return { retryAfterSeconds: seconds, deadlineEpochSeconds: nowEpochSeconds + seconds, afterDate: seconds > 86400 };
}

/** Header presence is authoritative, even if invalid. Old bodies can still provide a duration. */
export function authResponseRetry(
  status: number, header: string | null | undefined, date: string | null | undefined,
  detail: unknown, nowEpochSeconds: number,
): AuthRetry | undefined {
  const fields = detail as { code?: unknown; retry_after_seconds?: unknown } | null;
  if (status === 503 && fields?.code === "security_store_unavailable") {
    return { ...parseAuthRetry("5", null, nowEpochSeconds), securityStoreUnavailable: true };
  }
  if (status !== 429) return undefined;
  const bodySeconds = fields?.retry_after_seconds;
  const duration = header ?? (typeof bodySeconds === "number" && Number.isSafeInteger(bodySeconds) && bodySeconds > 0
    ? String(bodySeconds) : null);
  return parseAuthRetry(duration, date, nowEpochSeconds);
}

