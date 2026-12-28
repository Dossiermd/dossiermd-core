/**
 * Email-verification twin.
 * TWIN: android ui/EmailVerification.kt ↔ ios UI/EmailVerification.swift ↔ server
 * app/services/email_verification.py normalize_code. Change all of them together; the vectors
 * in emailVerification.test.ts ↔ TwinLogicTest.kt ↔ TwinLogicTests.swift pin them.
 */
import { ApiError } from "./api";

export const CODE_LENGTH = 6;

export type EmailStatus = "verified" | "unverified" | "unchecked";

export const CODE_INVALID_COPY = "That code is wrong or has expired.";
export const RESEND_COPY = "Didn't get it? Resend";
export const VERIFIED_COPY = "Verified";
export const UNVERIFIED_COPY = "Unverified";
export const PENDING_COPY = "Waiting for confirmation";
export const CANCEL_CHANGE_COPY = "Cancel change";
export const CHANGE_CANCELLED_COPY = "Email change cancelled.";
export const CANCEL_CHANGE_FAILED_COPY = "Couldn't cancel the change. Try again.";
export const codeSentCopy = (email: string) => `We sent a 6-digit code to ${email}.`;
// TWIN: android ui/EmailVerification.kt ↔ ios UI/EmailVerification.swift.
export const changeCodeSentCopy = (email: string) => `If this address can be used, we sent a 6-digit code to ${email}.`;

export function codeErrorMessage(err: unknown): string | null {
  if (!(err instanceof ApiError) || err.status !== 400) return null;
  const detail = typeof err.detail === "object" && err.detail !== null
    ? err.detail as { code?: unknown; message?: unknown }
    : null;
  if (typeof detail?.code !== "string" || detail.code === "code_invalid") return CODE_INVALID_COPY;
  return typeof detail.message === "string" ? detail.message : null;
}

/** Keep only ASCII digits: digit ranges agree across languages; whitespace does not. */
export function normalizeCode(s: string): string {
  return s.replace(/[^0-9]/g, "");
}

export function isCompleteCode(s: string): boolean {
  return /^[0-9]{6}$/.test(normalizeCode(s));
}

export function emailBadge(s: EmailStatus): string | null {
  return s === "verified" ? VERIFIED_COPY : s === "unverified" ? UNVERIFIED_COPY : null;
}

export function canVerify(s: EmailStatus): boolean {
  return s === "unverified";
}

export function isVerificationSent(x: unknown): x is { status: "verification_sent" } {
  return typeof x === "object" && x !== null && (x as { status?: unknown }).status === "verification_sent";
}
