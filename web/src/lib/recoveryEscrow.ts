/**
 * The 72-hour recovery escrow's client rules and ALL its copy (server: `app/api/opaque_auth.py`
 * `start_recovery_escrow` / `release_recovery_escrow`, `password_reset_hold.hold_kind`).
 *
 * Twins: Android `ui/RecoveryEscrow.kt` ↔ iOS `UI/RecoveryEscrow.swift`. All three read ONE
 * fixture, `tests/fixtures/recovery_escrow_v1.json` (`recoveryEscrow.test.ts` ↔
 * `RecoveryEscrowTest.kt` ↔ `RecoveryEscrowTests.swift`), as does
 * `tests/test_recovery_escrow_contract.py` for the server half. Pure: no I/O, no clock, no
 * storage; the device record and the crypto live in `lib/recoveryEscrowDevice.ts`.
 */

/** The wait, in hours. Fixed server-side; shown, never computed from. */
export const RECOVERY_ESCROW_HOLD_HOURS = 72;
/** How long a released grant lets the device finish (`_RECOVERY_GRANT_TTL_S`). */
export const RECOVERY_GRANT_MINUTES = 60;
/** The device's X-Wing key seed. */
export const RECOVERY_DEVICE_SEED_BYTES = 32;

export const RECOVERY_ESCROW_COPY = {
  page_title: "72-hour recovery",
  entry_body:
    "If you've lost your recovery phrase, this device can ask for your family's keys back. The request waits 72 hours before anything is released, so the account's owner has time to stop it.",
  start_title: "Start a 72-hour recovery",
  start_points: [
    "The wait is 72 hours and can't be shortened.",
    "We send a notice with a cancel link to the account's email address. Anyone who opens that link, or who signs in to this account, can cancel the request.",
    "Finish on this device, in the same browser or app. No other device can finish it.",
    "Until you finish, nothing changes: your current password and passkeys keep working.",
    "When you finish, every device is signed out and your passkeys are removed.",
    "Private items and sealed journal entries can't be recovered this way.",
    "This uses your reset link. Once the recovery starts, the same link can't also reset your password.",
  ],
  start_button: "Start the 72-hour recovery",
  start_unavailable: "72-hour recovery isn't switched on for your family, so it can't be used here.",
  waiting_title: "Recovery requested",
  waiting_body: "Your family's keys can be released to this device from {release}.",
  waiting_keep_browser:
    "Keep this browser or app. Clearing its data, closing a private window or removing the app can lose the request on this device, and you would have to start again.",
  waiting_cancel_note:
    "Didn't ask for this? Sign in and cancel it in Settings → Security, or use the cancel link in the notice we email to the account's address.",
  check_button: "Check again",
  forget_button: "Forget this request on this device",
  forget_confirm:
    "This device will no longer be able to finish the recovery. Forgetting it doesn't cancel the request: use the cancel link in the notice, or sign in and cancel it.",
  ready_title: "Set your new password",
  ready_body: "The 72 hours have passed. Choose a new password to finish the recovery on this device.",
  ready_retry_note:
    "If finishing fails, try again within an hour. After that you would need to start a new recovery.",
  finish_button: "Finish recovery",
  ready_effect: "When you finish, every device is signed out and your passkeys are removed.",
  forget_confirm_button: "Forget it here",
  help_link: "Recovery help",
  none_title: "No recovery is waiting on this device",
  none_body:
    "To start one, open the reset link from your email on the device you'll finish on, then choose \"I don't have my recovery phrase\".",
  closed_title: "This recovery request has ended",
  closed_body:
    "It was cancelled, replaced by a newer request, or it ran out of time. Nothing was released to this device. To try again, request a new reset link.",
  signin_waiting: "A 72-hour recovery is waiting on this device.",
  signin_continue: "Continue the recovery",
  banner_reset: "A password reset is waiting. It takes effect on {release}. If this wasn't you, cancel it.",
  banner_recovery:
    "A 72-hour account recovery was requested. On {release}, your family's keys will be released to the device that asked, and it can then set a new password. If this wasn't you, cancel it.",
  banner_recovery_ready:
    "A 72-hour account recovery has finished waiting. The device that asked can set a new password now. If this wasn't you, cancel it now.",
  banner_cancel_reset: "Cancel reset",
  banner_cancel_recovery: "Cancel recovery",
  cancelled_reset: "Password reset cancelled",
  cancelled_recovery: "Recovery cancelled",
  cancelled_keys_released: "Recovery stopped, but the keys were already released",
  released_notice: "On {date}, a 72-hour recovery gave a device a copy of {family}'s keys.",
  released_change: "If that wasn't you, change this family's keys now, on this page. If it was you, changing them is still the safest choice.",
  released_switch: "Switch to {family} first.",
  released_cannot_change:
    "This login can't change them, because it doesn't have all of the family's keys. Another owner can, or you can after you reset your password with the recovery phrase.",
  released_change_off: "Changing keys is switched off on this server. Ask the person who runs it.",
  error_disabled: "72-hour recovery isn't available on this server.",
  error_refused:
    "A 72-hour recovery can't be started with this link. The link may already be used or expired, or recovery isn't switched on for your family. Request a new reset link to try again.",
  error_unavailable: "The recovery service isn't answering right now. Nothing has changed. Try again in a few minutes.",
  error_pending: "The recovery isn't ready yet. Try again after the time shown.",
  error_key_required:
    "The recovery didn't return the key for every family only you can open, so your password wasn't changed.",
  error_stale: "Your sign-in settings changed while the recovery was finishing. Try again.",
  error_key_mismatch: "The released key didn't match your family, so nothing was changed.",
  error_device_key:
    "This device's copy of the request can't be read, so it can't finish the recovery. Start a new recovery from a fresh reset link.",
  error_storage:
    "This device can't keep the request here (private browsing, or storage is blocked), so nothing was started. Use a normal browser window or the app, on the device you'll finish on.",
  ready_now: "Ready now",
  start_unconfirmed:
    "We couldn't confirm that the 72-hour recovery started. Try again. If the reset link no longer works, request a new one and start again on this device: a new request replaces any earlier one, and its 72 hours start again.",
  escrow_stale:
    "Your sign-in email changed, so your 72-hour recovery needs updating before it can be used. It updates by itself the next time you sign in or unlock your vault.",
} as const;

export type RecoveryEscrowCopyKey = keyof typeof RECOVERY_ESCROW_COPY;
type TextCopyKey = Exclude<RecoveryEscrowCopyKey, "start_points">;

/** Fill `{release}` in a copy template. */
export function withRelease(template: string, release: string): string {
  return template.replace("{release}", release);
}

/** One family whose keys a recovery gave out (`/me` `keys_released`), told until they change.
 *  `active`: it is the family the page's key change acts on. */
export function keysReleasedNotice(date: string, family: string, active: boolean, canChange: boolean, changeOff: boolean): string {
  const copy = RECOVERY_ESCROW_COPY;
  return [
    copy.released_notice.replace("{date}", date),
    changeOff ? copy.released_change_off : canChange ? copy.released_change : copy.released_cannot_change,
    ...(active || changeOff || !canChange ? [] : [copy.released_switch]),
  ].map((sentence) => sentence.replace("{family}", () => family)).join(" ");
}

/** What the screens do with a refusal:
 *  - `wait`: not ready; keep the request and show the release time;
 *  - `retry`: nothing changed; the same action may be tried again;
 *  - `closed`: the request is over (cancelled, replaced, used, expired); forget it on this device;
 *  - `new_link`: a start was refused; only a fresh reset link can try again;
 *  - `unavailable`: this server has no 72-hour recovery;
 *  - `failed`: the finish was refused for a reason a retry can't fix; keep the request. */
export type RecoveryEscrowOutcome = "wait" | "retry" | "closed" | "new_link" | "unavailable" | "failed";

/** The ONE table: `[status, detail.code]` → copy + outcome. Anything else is null (the caller's
 *  generic network/auth handling owns it). */
const REFUSALS: ReadonlyArray<readonly [number, string, TextCopyKey, RecoveryEscrowOutcome]> = [
  [404, "recovery_escrow_disabled", "error_disabled", "unavailable"],
  [400, "recovery_escrow_refused", "error_refused", "new_link"],
  [503, "recovery_escrow_unavailable", "error_unavailable", "retry"],
  [425, "recovery_hold_pending", "error_pending", "wait"],
  [404, "recovery_hold_not_found", "closed_body", "closed"],
  [409, "recovery_hold_closed", "closed_body", "closed"],
  [409, "recovery_hold_superseded", "closed_body", "closed"],
  // At the finish: the grant is spent, expired, or its hold was cancelled after the release.
  [400, "reset_unavailable", "closed_body", "closed"],
  [409, "recovery_key_required", "error_key_required", "failed"],
  [409, "stale_credential_version", "error_stale", "retry"],
  [400, "possession_proof_invalid", "error_key_mismatch", "failed"],
];

function detailCode(detail: unknown): string | null {
  if (!detail || typeof detail !== "object" || Array.isArray(detail)) return null;
  const code = (detail as { code?: unknown }).code;
  return typeof code === "string" ? code : null;
}

/** A DossierMD refusal of a recovery-escrow call, by `detail.code` only (never its words). */
export function recoveryEscrowRefusal(
  status: number,
  detail: unknown,
): { copy: TextCopyKey; message: string; outcome: RecoveryEscrowOutcome } | null {
  const code = detailCode(detail);
  if (code === null) return null;
  const row = REFUSALS.find(([s, c]) => s === status && c === code);
  if (!row) return null;
  return { copy: row[2], message: RECOVERY_ESCROW_COPY[row[2]], outcome: row[3] };
}

/** The release time a 425 `recovery_hold_pending` names (epoch seconds), else null. */
export function pendingReleaseAt(detail: unknown): number | null {
  if (detailCode(detail) !== "recovery_hold_pending") return null;
  const at = (detail as { release_at?: unknown }).release_at;
  return typeof at === "number" && Number.isInteger(at) ? at : null;
}

export type RecoveryEscrowPhase = "waiting" | "ready";

/** Whole seconds until `releaseAt` (epoch seconds), rounded up, never negative. */
export function remainingSeconds(releaseAt: number, nowMs: number): number {
  return Math.max(0, Math.ceil((releaseAt * 1000 - nowMs) / 1000));
}

/** `waiting` before the release time, `ready` from it (the server still decides: a release
 *  can answer 425 after it, e.g. while its warning mail is undelivered). */
export function recoveryEscrowPhase(releaseAt: number, nowMs: number): RecoveryEscrowPhase {
  return remainingSeconds(releaseAt, nowMs) > 0 ? "waiting" : "ready";
}

const plural = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

/** "2 days 5 hours left" / "5 hours 12 minutes left" / "12 minutes left" / "Ready now".
 *  A day or more: whole hours rounded UP; under a day: whole minutes rounded UP. Never shows
 *  less time than is left. */
export function timeRemainingLabel(seconds: number): string {
  if (seconds <= 0) return RECOVERY_ESCROW_COPY.ready_now;
  if (seconds >= 86_400) {
    const hours = Math.ceil(seconds / 3600);
    const days = Math.floor(hours / 24);
    const rest = hours % 24;
    return `${plural(days, "day")}${rest ? ` ${plural(rest, "hour")}` : ""} left`;
  }
  const minutes = Math.ceil(seconds / 60);
  if (minutes < 60) return `${plural(minutes, "minute")} left`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return `${plural(hours, "hour")}${rest ? ` ${plural(rest, "minute")}` : ""} left`;
}

/** Offer the 72-hour recovery only when the server runs it (`vault-epoch`
 *  `recovery_escrow_enabled`) AND a family in the reset says its key can come back that way. */
export function recoveryEscrowOffered(
  serverEnabled: boolean,
  families: ReadonlyArray<{ recovery_escrow?: boolean | null }>,
): boolean {
  return serverEnabled && families.some((f) => f.recovery_escrow === true);
}

/** Web only, for the pages the mailed cancel links open: the keys went out before the cancel. */
export const RECOVERY_TOO_LATE = {
  title: "This recovery already went through",
  subtitle: "Your family's keys were released before you cancelled.",
  body: "We've blocked that device from setting a new password, if it hadn't already. It still has a copy of your family's keys. Secure your email account first. Then sign in, change your password, and change the keys of each family you own on the Security page. If another warning email arrives, use its link too: a new request needs its own.",
};

export type ResetHoldKind = "reset" | "recovery" | "recovery_ready";

/** The signed-in banner for `/me` `reset_hold_kind`: its sentence and its cancel button. A
 *  kind that needs a release time and has none, or an unknown kind, shows nothing. */
export function holdBanner(
  kind: string | null | undefined,
  release: string | null,
): { text: string; button: string } | null {
  if (kind === "reset" && release) {
    return { text: withRelease(RECOVERY_ESCROW_COPY.banner_reset, release), button: RECOVERY_ESCROW_COPY.banner_cancel_reset };
  }
  if (kind === "recovery" && release) {
    return { text: withRelease(RECOVERY_ESCROW_COPY.banner_recovery, release), button: RECOVERY_ESCROW_COPY.banner_cancel_recovery };
  }
  if (kind === "recovery_ready") {
    return { text: RECOVERY_ESCROW_COPY.banner_recovery_ready, button: RECOVERY_ESCROW_COPY.banner_cancel_recovery };
  }
  return null;
}
