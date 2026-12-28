// Twins: Android ui/ReadFailure.kt ↔ iOS UI/ReadFailure.swift. Keep this module pure:
// read-state helpers are also inputs to the offline archive viewer.
export interface ReadFailure {
  readonly kind: "connection" | "server" | "unavailable" | "denied" | "removed" | "keysChanged";
  readonly requestId?: string;
}

export function sanitizeRequestId(value: unknown): string | undefined {
  return typeof value === "string" && value.length === 36 &&
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(value)
    ? value : undefined;
}

/** `isVaultKeyEpochMismatch` (clientSignal.ts), restated: that module reads the web build's version,
 *  which the offline viewer does not have. `readFailure.test.ts` holds the two together. */
function familyKeysChanged(status: number, error: object): boolean {
  const detail = "detail" in error ? error.detail : undefined;
  return status === 428 && !!detail && typeof detail === "object" &&
    "code" in detail && detail.code === "vault_key_epoch_mismatch";
}

export function readFailure(error: unknown): ReadFailure {
  if (!error || typeof error !== "object") return { kind: "unavailable" };
  if ("networkFailure" in error && error.networkFailure === true) return { kind: "connection" };
  if (!("status" in error) || typeof error.status !== "number") return { kind: "unavailable" };
  if (!("isApiResponse" in error) || error.isApiResponse !== true) {
    return { kind: error.status >= 500 || error.status === 401 || error.status === 403 ? "connection" : "unavailable" };
  }
  const requestId = sanitizeRequestId("requestId" in error ? error.requestId : undefined);
  const kind = error.status >= 500 ? "server" :
    error.status === 401 || error.status === 403 ? "denied" :
    error.status === 404 || error.status === 410 ? "removed" :
    familyKeysChanged(error.status, error) ? "keysChanged" : "unavailable";
  return requestId ? { kind, requestId } : { kind };
}

/** Retryable HTTP answers; also used by RealtimeBridge's refusal gate. */
export function isRetryableStatus(status: number): boolean {
  return status >= 500 || status === 408 || status === 429;
}

/** Preserve the existing explanation-read retry gate without importing the API client. */
export function readDidNotComeBack(error: unknown): boolean {
  return !!error && typeof error === "object" && (
    ("networkFailure" in error && error.networkFailure === true) ||
    ("status" in error && typeof error.status === "number" &&
      "isApiResponse" in error && typeof error.isApiResponse === "boolean" &&
      isRetryableStatus(error.status))
  );
}
