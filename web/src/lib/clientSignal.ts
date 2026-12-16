/**
 * Client version + capability signal and the minimum-version floor (ADR-0062).
 *
 * Twins (same rules, pinned by `tests/fixtures/client_signal_v1.json`):
 * `app/services/client_signal.py` ↔ `web/src/lib/clientSignal.ts` ↔ Android
 * `data/ClientSignal.kt` ↔ iOS `Data/ClientSignal.swift`.
 *
 * Pure: no state, no storage, no network. Every request carries [clientSignalHeaders], which
 * hold build constants only, so they are identical for every user of one build. The store and
 * the wiring live in `clientUpgrade.ts`.
 */

export const CLIENT_KIND = "web";
/** The build's version (`__APP_VERSION__`, see `web/appVersion.ts`). */
export const CLIENT_VERSION: string = __APP_VERSION__;
export const CLIENT_CAPABILITIES: readonly string[] = ["upgrade_required", "vault_key_epoch"];

export const CLIENT_KIND_HEADER = "X-Client";
export const CLIENT_VERSION_HEADER = "X-Client-Version";
export const CLIENT_CAPABILITIES_HEADER = "X-Client-Capabilities";

export const CLIENT_KINDS: readonly string[] = ["web", "android", "ios"];
export const UPGRADE_STATUS = 426;
export const UPGRADE_CODE = "client_upgrade_required";
export const CLIENT_POLICY_PATH = "/client-policy";
/** The family's keys on the server are at another epoch than the bundle sealed into the grant. */
export const VAULT_KEY_EPOCH_STATUS = 428;
export const VAULT_KEY_EPOCH_CODE = "vault_key_epoch_mismatch";

export const VERSION_MAX_CHARS = 32;
export const VERSION_MAX_PARTS = 4;
export const VERSION_PART_MAX_DIGITS = 6;
export const CAPABILITY_MAX_CHARS = 32;
export const CAPABILITIES_MAX_COUNT = 32;
export const CAPABILITIES_HEADER_MAX_CHARS = 512;

export const UPDATE_REQUIRED_TITLE = "Update required";
export const UPDATE_REQUIRED_BODY_WEB =
  "This version of DossierMD is no longer supported. Reload the page to get the current version.";
export const UPDATE_REQUIRED_KEPT_NOTE =
  "Nothing saved on this device was removed. You stay signed in, and entries waiting to be sent are kept.";
export const UPDATE_REQUIRED_RELOAD = "Reload";
export const UPDATE_REQUIRED_CHECK_AGAIN = "Check again";
export const UPDATE_REQUIRED_STILL = "This version is still not supported.";
export const UPDATE_REQUIRED_CHECK_FAILED = "Couldn't check. Try again when you're connected.";
export const VAULT_KEYS_CHANGED = "This family's keys changed and this device could not get the new ones. Try again.";
export const SERVER_NEEDS_NEWER_APP = "This server needs a newer version of DossierMD.";

export type ClientVersion = [number, number, number, number];

// ASCII only, spelled out: `\d` and `\s` follow Unicode tables that differ per language.
const PART = /^[0-9]{1,6}$/;
const CAPABILITY = /^[a-z0-9_]{1,32}$/;
const trimAscii = (text: string) => text.replace(/^[ \t]+|[ \t]+$/g, "");
/** Code points, as the server counts them (a UTF-16 length would differ past the BMP). */
const chars = (text: string) => Array.from(text).length;

/** `"v1.4.2-rc1"` → `[1, 4, 2, 0]`; null when it cannot be read. Trim ASCII space/tab, refuse
 *  more than 32 characters, drop ONE leading `v`/`V`, cut at the first `-` or `+`, then 1 to 4
 *  dot-separated parts of 1 to 6 ASCII digits. Missing parts are zero. */
export function parseClientVersion(raw: unknown): ClientVersion | null {
  if (typeof raw !== "string") return null;
  let text = trimAscii(raw);
  if (!text || chars(text) > VERSION_MAX_CHARS) return null;
  if (text[0] === "v" || text[0] === "V") text = text.slice(1);
  const cut = text.search(/[-+]/);
  if (cut !== -1) text = text.slice(0, cut);
  const parts = text.split(".");
  if (parts.length > VERSION_MAX_PARTS || !parts.every((part) => PART.test(part))) return null;
  // Digits only (checked above), so add them up directly: no string-to-number conversion.
  const numbers = parts.map((part) => [...part].reduce((n, digit) => n * 10 + (digit.charCodeAt(0) - 48), 0));
  return [numbers[0], numbers[1] ?? 0, numbers[2] ?? 0, numbers[3] ?? 0];
}

export function compareClientVersions(a: ClientVersion, b: ClientVersion): -1 | 0 | 1 {
  for (let i = 0; i < VERSION_MAX_PARTS; i++) {
    if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
  }
  return 0;
}

/** Comma-separated lowercase tokens, in order, deduplicated; anything else is dropped. */
export function parseClientCapabilities(raw: unknown): string[] {
  if (typeof raw !== "string" || chars(raw) > CAPABILITIES_HEADER_MAX_CHARS) return [];
  const seen: string[] = [];
  for (const piece of raw.split(",")) {
    const token = trimAscii(piece);
    if (CAPABILITY.test(token) && !seen.includes(token)) {
      seen.push(token);
      if (seen.length === CAPABILITIES_MAX_COUNT) break;
    }
  }
  return seen;
}

/** The three headers every request carries. Build constants only: nothing read at run time. */
export function clientSignalHeaders(): Record<string, string> {
  return {
    [CLIENT_KIND_HEADER]: CLIENT_KIND,
    [CLIENT_VERSION_HEADER]: CLIENT_VERSION,
    [CLIENT_CAPABILITIES_HEADER]: CLIENT_CAPABILITIES.join(","),
  };
}

/** Whether `version` of `kind` is under the server's floor. Lenient: an unknown kind, an
 *  unreadable version, or no readable floor for the kind is never "below". */
export function clientBelowFloor(kind: string, version: string, minimumVersions: unknown): boolean {
  if (!CLIENT_KINDS.includes(kind)) return false;
  if (!minimumVersions || typeof minimumVersions !== "object") return false;
  const own = parseClientVersion(version);
  const floor = parseClientVersion((minimumVersions as Record<string, unknown>)[kind]);
  return own !== null && floor !== null && compareClientVersions(own, floor) < 0;
}

/** True ONLY for DossierMD's own 426 whose parsed JSON body is
 *  `{detail: {code: "client_upgrade_required"}}`. */
export function isClientUpgradeRequired(status: number, body: unknown): boolean {
  if (status !== UPGRADE_STATUS || !body || typeof body !== "object") return false;
  const detail = (body as { detail?: unknown }).detail;
  return !!detail && typeof detail === "object" && (detail as { code?: unknown }).code === UPGRADE_CODE;
}

/** True ONLY for a 428 whose parsed JSON body is `{detail: {code: "vault_key_epoch_mismatch"}}`. */
export function isVaultKeyEpochMismatch(status: number, body: unknown): boolean {
  if (status !== VAULT_KEY_EPOCH_STATUS || !body || typeof body !== "object") return false;
  const detail = (body as { detail?: unknown }).detail;
  return !!detail && typeof detail === "object" && (detail as { code?: unknown }).code === VAULT_KEY_EPOCH_CODE;
}

/** The server's `tno_mode`. A value this build does not know is never read as the older,
 *  weaker mode: it means this build is too old for the server. */
export function tnoModeOf(value: unknown): "compat" | "enforce" | "update_required" {
  return value === "compat" || value === "enforce" ? value : "update_required";
}
