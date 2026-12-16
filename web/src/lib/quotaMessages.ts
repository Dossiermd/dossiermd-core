// Quota, family and person-churn refusals. Capacity, never authority: none is a
// JSON 401/403, so none may end a session, wipe a vault or drop a queued write. Exact status +
// code pairs only — the same code at another status, an unknown code, a role 403 or a proxy's
// HTML page is not a quota refusal.
// Twins: Android ui/QuotaMessages.kt ↔ iOS UI/QuotaMessages.swift; server app/schemas/quota.py.
// Vectors: tests/fixtures/quota_messages_v1.json.
import type { AuthRetry } from "@dossiermd/shared/authRetry";
import { retryWaitText } from "./authMessages";

export const MEMBER_LIMIT_MESSAGE =
  "This family has reached its person limit. Remove a person you no longer track, or ask your operator to raise the limit.";
export const USER_LIMIT_MESSAGE = "This family has reached its login limit. Ask your operator to raise the limit.";
export const STORAGE_LIMIT_MESSAGE =
  "This family has reached its storage limit. Free up space or ask your operator to raise the limit.";
export const FAMILY_ALREADY_EXISTS_MESSAGE =
  "This account already belongs to a family. To join or manage a different household, use a separate login.";
export const PERSON_CREATION_LIMIT_MESSAGE = "You have reached today's limit of 20 new people.";

const REFUSALS: ReadonlyMap<string, readonly [number, string]> = new Map([
  ["member_limit_reached", [409, MEMBER_LIMIT_MESSAGE]],
  ["user_limit_reached", [409, USER_LIMIT_MESSAGE]],
  ["storage_limit_reached", [413, STORAGE_LIMIT_MESSAGE]],
  ["family_already_exists", [409, FAMILY_ALREADY_EXISTS_MESSAGE]],
  ["person_creation_limit", [429, PERSON_CREATION_LIMIT_MESSAGE]],
]);

/** The fixed sentence for an exact quota refusal, else undefined. */
export function quotaMessage(status: number, code: string | null | undefined): string | undefined {
  const entry = code == null ? undefined : REFUSALS.get(code);
  return entry && entry[0] === status ? entry[1] : undefined;
}

/** The sentence a form shows: the fixed message and, for the daily person limit only, the
 *  server's own wait in the shared wording. Never a hard-coded wait; nothing is resent. */
export function quotaRefusalText(
  status: number, code: string | null | undefined, wait: AuthRetry | undefined, formattedDeadline: string,
): string | undefined {
  const message = quotaMessage(status, code);
  return message && status === 429 && wait ? `${message} ${retryWaitText(wait, formattedDeadline)}` : message;
}

/** Structural adapter (no runtime import of api.ts): an error carrying an exact quota refusal.
 *  Nothing was stored, so a keyed form keeps its values and key — the 409s are not a spent key. */
export function quotaRefusalOf(error: unknown): string | undefined {
  const e = error as { status?: unknown; detail?: unknown } | null;
  const code = (e?.detail as { code?: unknown } | null | undefined)?.code;
  return typeof e?.status === "number" && typeof code === "string" ? quotaMessage(e.status, code) : undefined;
}
