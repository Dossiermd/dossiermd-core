import { authResponseRetry, type AuthRetry } from "@dossiermd/shared/authRetry";
export { parseAuthRetry, authResponseRetry, type AuthRetry } from "@dossiermd/shared/authRetry";
// TWIN: Android ui/AuthMessages.kt ↔ ios/DossierMD/UI/AuthMessages.swift.
// Copy/interpretation only: the server owns password screening.
export const PASSWORD_HINT = "Use at least 12 characters. Several unrelated words work well. Avoid common passwords and personal details.";
export const PASSWORD_PREDICTABLE_MESSAGE = "Choose a less predictable password. Avoid common passwords, your name, your email address and DossierMD.";
export const PASSWORD_LENGTH_MESSAGE = "Use 12 to 256 characters.";

export function passwordPolicyError(status: number, detail: unknown): { field: "password" | "new_password"; message: string } | null {
  if (status !== 422 || typeof detail !== "object" || detail === null || Array.isArray(detail)) return null;
  const { code, field } = detail as { code?: unknown; field?: unknown };
  if (field !== "password" && field !== "new_password") return null;
  if (code !== "password_too_common" && code !== "password_contains_context" && code !== "password_length") return null;
  return { field, message: code === "password_length" ? PASSWORD_LENGTH_MESSAGE : PASSWORD_PREDICTABLE_MESSAGE };
}
// Twins: Android ui/AuthMessages.kt ↔ iOS UI/AuthMessages.swift. Keep parsing, exact copy,
// upward rounding and receipt-anchored deadlines identical; tests read auth_messages_v1.json.
export const INVALID_SIGNIN = "We couldn't sign you in. Check your email and password, or reset your password.";
export const EMAIL_ALTERNATIVE = "For your security, open a fresh sign-in link from your email, or enter its sign-in code here.";
export const EMAIL_LINK_REQUESTED = "If this address can receive a sign-in link, we'll email one. You can also use a passkey or reset your password.";
export const PASSKEY_CANCELLED = "Passkey sign-in was cancelled or no passkey was available. Try again, or use your password.";
export const SECURITY_STORE_UNAVAILABLE = "Sign-in checks are temporarily unavailable. Try again in 5 seconds.";
/** 400 `reset_invalid`: the reset link was used, replaced or no longer matches the account. */
export const RESET_INVALID = "This reset link is no longer valid. Request a new one.";
/** 400 `totp_used`: one authenticator step authorises one change, once. */
export const TOTP_USED = "That code was already used. Wait for a new code and try again.";
// Account security notices (bell, lock screen). Twins: Android ui/AuthMessages.kt ↔ iOS
// UI/AuthMessages.swift; server mail copy app/services/auth_security_notices.NOTICE_COPY.
export const SESSION_REUSE_TITLE = "A DossierMD session was signed out";
export const SESSION_REUSE_NOTICE = "We signed out this session because its sign-in credential was used again. Sign in again and review Settings → Security if this wasn't you.";
export const TWOFA_ENABLED_TITLE = "Two-factor authentication turned on";
export const TWOFA_ENABLED_NOTICE = "Two-factor authentication was turned on for your DossierMD account. If this wasn't you, change your password and review your signed-in devices.";
export const TWOFA_DISABLED_TITLE = "Two-factor authentication turned off";
export const TWOFA_DISABLED_NOTICE = "Two-factor authentication was turned off for your DossierMD account. If this wasn't you, change your password and review your signed-in devices.";
export const TWOFA_REISSUE_TITLE = "New recovery codes created";
export const TWOFA_RECOVERY_REISSUE = "New recovery codes were created for your DossierMD account. All earlier recovery codes were replaced. If this wasn't you, change your password and review your signed-in devices.";
/** 409 `refresh_superseded`: a newer owner replaced this session; queued work is kept. */
export const REFRESH_SUPERSEDED = "Sign in again to continue. Your saved records are safe.";
// Recovery-code step (web lib/twoFactorRecovery.ts ↔ Android ui/TwoFactorRecovery.kt ↔ iOS
// UI/TwoFactorRecovery.swift); pinned by auth_messages_v1.json.
export const RECOVERY_SAVED_LABEL = "I saved these recovery codes somewhere safe.";
export const RECOVERY_FINISH = "Finish";
export const RECOVERY_REPLACED = "These recovery codes were replaced. Get new recovery codes to see the ones that work.";
export const RECOVERY_NOT_SHOWN = "Your recovery codes were created, but they never reached you. Get new recovery codes to see the ones that work.";
export const RECOVERY_ACK_RETRY = "We couldn't record that you saved these codes. They still work. Press Finish again.";
export const RECOVERY_REISSUE_WARNING = "New codes replace all earlier recovery codes.";
export const RECOVERY_GET_NEW = "Get new recovery codes";

// The `security_reset_hold` bell row. One row serves every hold, so its copy follows `/me`'s
// `reset_hold_kind`: `banner` is that hold's own sentence (`recoveryEscrow.ts` `holdBanner`).
// TWIN: Android ui/AuthMessages.kt ↔ iOS UI/AuthMessages.swift `resetHoldNotice`; pinned by
// auth_messages_v1.json `resetHoldNoticeCases`.
export const RESET_HOLD_TITLE = "A password reset is waiting";
export const RECOVERY_HOLD_TITLE = "An account recovery is waiting";
export const RESET_HOLD_NOTICE = "It takes effect after a waiting period. If this wasn't you, cancel it in Settings → Security.";
export function resetHoldNotice(kind: string | null | undefined, banner: string | null | undefined): { title: string; body: string } {
  const recovery = kind === "recovery" || kind === "recovery_ready";
  return { title: recovery ? RECOVERY_HOLD_TITLE : RESET_HOLD_TITLE, body: banner || RESET_HOLD_NOTICE };
}

/** Fixed title/body for a projected account-security bell kind; null for any other kind. */
export function securityNoticeCopy(kind: string): { title: string; body: string } | null {
  switch (kind) {
    case "session_reuse": return { title: SESSION_REUSE_TITLE, body: SESSION_REUSE_NOTICE };
    case "twofa_enable": return { title: TWOFA_ENABLED_TITLE, body: TWOFA_ENABLED_NOTICE };
    case "twofa_disable": return { title: TWOFA_DISABLED_TITLE, body: TWOFA_DISABLED_NOTICE };
    case "twofa_reissue": return { title: TWOFA_REISSUE_TITLE, body: TWOFA_RECOVERY_REISSUE };
    default: return null;
  }
}
/** 503 `security_store_unavailable` on a `/capabilities/*` link route: link, not sign-in, checks. */
export const LINK_CHECKS_UNAVAILABLE = "Link checks are temporarily unavailable. Try again in 5 seconds.";
/** A retired link format (HTTP 410 `legacy_link_retired`); the server sends the same words. */
export const LEGACY_LINK_RETIRED = "This link format has expired. Ask for a new link.";
/** The password step of an account whose factor is a passkey. */
export const PASSKEY_FACTOR_UNAVAILABLE = "This device can't use passkeys. Sign in on a device that can, reset your password, or add an authenticator app.";
export const PASSKEY_FACTOR_CANCELLED = "Passkey check was cancelled. Try again.";
/** 400 `passkey_required`: a passkey-only account confirms with its passkey, not the password alone. */
export const PASSKEY_REQUIRED = "Use your passkey to confirm it's you.";
/** 400 `reauth_required` on `DELETE /auth/reset-hold` without a proof. */
export const RESET_HOLD_PROOF_REQUIRED = "Enter your password or use a passkey to cancel the reset.";
/** 400 `passkey_too_new` on `DELETE /auth/reset-hold`. */
export const RESET_HOLD_PASSKEY_TOO_NEW = "That passkey was added after the reset was requested. Use your password or an older passkey.";
/** 400 `reauth_failed`: a bad, replayed or expired assertion (= recent_auth_v1 RECENT_AUTH_FAILED). */
export const REAUTH_FAILED = "Could not confirm it's you. Try again.";
/** A wrong current password in a re-auth: the server's 400 "current password is incorrect", and
 *  the same refusal the password-never-sent proof builds itself (`opaqueAccount.ts`). */
export const REAUTH_WRONG_PASSWORD = "That password didn't match.";
/** A sign-in refused because this device's clock puts the server's signed key epoch outside its
 *  validity window (`epochOutsideDeviceClock`). */
export const DEVICE_CLOCK_WRONG = "Check your device's date and time, then try again. Sign-in needs them to be set correctly.";
/** The grace either side of a signed grant epoch, the same 300 s as `verifyGrantEpoch`
 *  (`tnoCrypto.ts`) and the server's `vault_grant.py`. */
const EPOCH_CLOCK_GRACE_SEC = 300;

// TWIN: Android ui/AuthMessages.kt ↔ iOS UI/AuthMessages.swift epochOutsideDeviceClock.
/** True when the device's clock (`nowSec`, with any server-date correction already applied) lies
 *  outside a signed epoch's validity window, so the epoch check failed because of the clock. */
export function epochOutsideDeviceClock(nowSec: number, issuedAt: number, expiresAt: number): boolean {
  return nowSec < issuedAt - EPOCH_CLOCK_GRACE_SEC || nowSec > expiresAt + EPOCH_CLOCK_GRACE_SEC;
}
const REAUTH_CODES: Record<string, string> = {
  passkey_required: PASSKEY_REQUIRED,
  reauth_required: RESET_HOLD_PROOF_REQUIRED,
  passkey_too_new: RESET_HOLD_PASSKEY_TOO_NEW,
  reauth_failed: REAUTH_FAILED,
};

// TWIN: Android ui/AuthMessages.kt ↔ iOS UI/AuthMessages.swift reauthFactorMessage.
// verify_reauth sends exact string details (no detail.code); never infer the failure from form input.
// The coded cases: a spent authenticator step is 400 `totp_used`; the passkey
// re-auth codes map by `detail.code`, never by the server's text.
export function reauthFactorMessage(error: { status: number; message: string; detail?: unknown }): string | undefined {
  if (error.status !== 400) return undefined;
  const detail = error.detail ?? error.message;
  const code = (detail as { code?: unknown } | null)?.code;
  if (code === "totp_used") return TOTP_USED;
  if (typeof code === "string" && Object.prototype.hasOwnProperty.call(REAUTH_CODES, code)) return REAUTH_CODES[code];
  const message = typeof detail === "string" ? detail : (detail as { message?: unknown })?.message;
  switch (message) {
    case "two-factor code is required": return "Enter the 6-digit code from your app or a recovery code.";
    case "invalid two-factor code": return "Invalid code. Try again.";
    case "current password is incorrect":
    case "current password incorrect": return REAUTH_WRONG_PASSWORD;
    default: return undefined;
  }
}

export function remainingAuthRetry(retry: AuthRetry, nowEpochSeconds: number): AuthRetry {
  const seconds = Math.max(0, Math.ceil(retry.deadlineEpochSeconds - nowEpochSeconds));
  return { ...retry, retryAfterSeconds: seconds, afterDate: seconds > 86400 };
}

/** The duration/date sentence shared by auth and foreground retries: "Try again in 7
 *  seconds." or "Try again after <formattedDeadline>.". Twins: Android ui/AuthMessages.kt
 *  ↔ iOS UI/AuthMessages.swift `retryWaitText`. */
export function retryWaitText(wait: AuthRetry, formattedDeadline: string): string {
  if (wait.afterDate) return `Try again after ${formattedDeadline}.`;
  const seconds = Math.ceil(wait.retryAfterSeconds);
  const amount = seconds >= 60 ? Math.ceil(seconds / 60) : seconds;
  const unit = seconds >= 60 ? "minute" : "second";
  return `Try again in ${amount} ${unit}${amount === 1 ? "" : "s"}.`;
}

export function authWaitMessage(retry: AuthRetry, formattedDeadline: string): string {
  if (retry.securityStoreUnavailable) return SECURITY_STORE_UNAVAILABLE;
  if (retry.afterDate) return retryWaitText(retry, formattedDeadline);
  return `Too many attempts. ${retryWaitText(retry, formattedDeadline)}`;
}

/** Structural adapter avoids a runtime dependency on api.ts (and its NetworkError subclass). */
export function authRetryFromError(error: unknown, nowEpochSeconds = Date.now() / 1000): AuthRetry | undefined {
  const e = error as {
    retry?: AuthRetry; status?: number; detail?: unknown;
    retryAfterSeconds?: number; retryDeadlineEpochSeconds?: number;
  } | null;
  if (e?.retry) return e.retry;
  if (e?.retryAfterSeconds !== undefined) {
    const retry = authResponseRetry(e.status ?? 429, String(e.retryAfterSeconds), null, e.detail, nowEpochSeconds);
    if (retry && e.retryDeadlineEpochSeconds !== undefined) retry.deadlineEpochSeconds = e.retryDeadlineEpochSeconds;
    return retry;
  }
  return authResponseRetry(e?.status ?? 0, null, null, e?.detail, nowEpochSeconds);
}

/** Whole-input canonical 128-bit Crockford code. Not verification or recovery normalization. */
export function normalizeSigninCode(input: string): string | null {
  if (/[^A-Za-z0-9 -]/.test(input)) return null;
  const code = input.replace(/[ -]/g, "").toUpperCase();
  return /^[0-7][0-9A-HJKMNP-TV-Z]{25}$/.test(code) ? code : null;
}

// A change that replaces the session and whose answer was lost.
/** The server never saved it, and now never will. A password change has its own words
 *  (`PASSWORD_NOT_CHANGED`). */
export const CHANGE_NOT_SAVED = "The change wasn't saved. Check your connection and try again.";
/** Still unknown: the shown key may already be the one this account needs. */
export const SECRET_KEY_UNCONFIRMED = "We couldn't confirm the change. Keep this Secret Key: you may now need it to sign in.";
export const SECRET_KEY_SAVED = "I've saved this key";
