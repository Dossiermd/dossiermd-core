/**
 * What a write says when its answer was lost. Pure, with NO imports: api.ts imports the message
 * from here, so this file must never import api.ts.
 */

/** The copy for a write whose outcome is unknown.
 *  TWIN: Android `ui/FormWriteState.kt` `UNCONFIRMED_WRITE_MESSAGE` ↔ iOS `App/MainViewModel.swift`
 *  `unconfirmedWriteMessage` — the string must stay byte-identical on all three. */
export const UNCONFIRMED_WRITE_MESSAGE =
  "DossierMD didn't answer in time, so we can't tell whether this went through. Check before trying again.";

/** Bounded security-form writes ↔ Android ui/FormWriteState.kt ↔ iOS App/MainViewModel.swift. */
export const FORM_WRITE_TIMEOUT_MS = 20_000;

/** Whether a failed write may have happened anyway. A write that commits BEFORE it answers (a
 *  password change, a recovery-phrase reissue, a voice apply) tells us nothing about itself when
 *  the answer is lost — no network, the deadline, a 5xx — and reporting it as "could not" sends
 *  people to retry something the server already did. Only a 4xx is the server refusing up front.
 *  Deliberately over-cautious in one case: a 401 whose token refresh then goes unanswered also
 *  arrives as a NetworkError, although the handler never ran — "may have happened" is the safe
 *  wrong answer there, "nothing happened" would not be.
 *
 *  Structural, and the same as `!(err instanceof ApiError) || err.status >= 500`: only `ApiError`
 *  carries a numeric `status` (a `nothingSent` refusal is the one definite non-`ApiError`). */
export function outcomeUnknown(err: unknown): boolean {
  // A refusal raised before the request went out (`ReauthPasskeyRefusal`): nothing was sent.
  if ((err as { nothingSent?: unknown } | null)?.nothingSent === true) return false;
  const s = (err as { status?: unknown } | null)?.status;
  return typeof s !== "number" || s >= 500;
}
