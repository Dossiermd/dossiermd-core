/**
 * Intake admission copy: the fixed sentences for intake link limits, the pending-review
 * queue limit, saved-questionnaire refusals and review-list paging. Every refusal maps from a
 * FIXED code or an allowlisted validation location only — never the server's text, a pydantic
 * `input`/`ctx`, or a legacy stored value.
 *
 * Twins (keep every string and rule byte-identical): Android `ui/IntakeMessages.kt` ↔ iOS
 * `UI/IntakeMessages.swift`. Pinned by `intakeMessages.test.ts` ↔ `IntakeAdmissionTest.kt` ↔
 * `IntakeAdmissionTests.swift`.
 */

export const INTAKE_PENDING_LIMIT_MESSAGE =
  "This questionnaire cannot be submitted yet. Ask the sender to review pending questionnaires, then try again.";
export const INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE =
  "This saved questionnaire cannot be applied. Review it and add its details manually.";
export const INTAKE_MAX_USES_INVALID_MESSAGE = "Choose a use limit from 1 to 100.";
export const INTAKE_CODE_SYSTEM_INVALID_MESSAGE = "Choose a listed code system or leave the item uncoded.";
export const INTAKE_INVALID_SUBMISSION_MESSAGE = "We couldn't accept these answers. Check the form and try again.";
export const INTAKE_ALREADY_REVIEWED_MESSAGE = "This questionnaire has already been reviewed. Refresh the list.";
export const INTAKE_LINK_UNAVAILABLE_MESSAGE =
  "This intake link is unavailable. It may have expired, been revoked or reached its submission limit. Ask the sender for a new link.";
export const INTAKE_LINK_EXHAUSTED_MESSAGE =
  "This link has reached its submission limit. Create a new link to accept more questionnaires.";
export const INTAKE_DETAIL_UNAVAILABLE_MESSAGE = "We couldn't load these answers. Try again.";

function detailCode(detail: unknown): string | null {
  if (!detail || typeof detail !== "object" || Array.isArray(detail)) return null;
  const code = (detail as { code?: unknown }).code;
  return typeof code === "string" ? code : null;
}

/** True when any validation item's `loc` ends with `field` (nothing else of the item is read). */
function validationAt(detail: unknown, field: string): boolean {
  if (!Array.isArray(detail)) return false;
  return detail.some((item) => {
    const loc = item && typeof item === "object" ? (item as { loc?: unknown }).loc : undefined;
    return Array.isArray(loc) && loc.length > 0 && loc[loc.length - 1] === field;
  });
}

/** The fixed sentence for an intake refusal, else null (the caller keeps its generic copy).
 *  A validation list naming both fields reads as the use limit first. */
export function intakeErrorMessage(status: number, detail: unknown): string | null {
  const code = detailCode(detail);
  if (status === 409 && code === "intake_pending_limit") return INTAKE_PENDING_LIMIT_MESSAGE;
  if (status === 422 && code === "intake_answers_unprocessable") return INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE;
  if (status === 422 && validationAt(detail, "max_uses")) return INTAKE_MAX_USES_INVALID_MESSAGE;
  if (status === 422 && validationAt(detail, "code_system")) return INTAKE_CODE_SYSTEM_INVALID_MESSAGE;
  if (status === 400 && detail === "invalid submission") return INTAKE_INVALID_SUBMISSION_MESSAGE;
  if (status === 409 && detail === "submission already processed") return INTAKE_ALREADY_REVIEWED_MESSAGE;
  return null;
}

/** A link stops accepting submissions once it has been used `maxUses` times. */
export function intakeLinkExhausted(useCount: number, maxUses: number): boolean {
  return useCount >= maxUses;
}

export function maxUsesHint(n: number): string {
  return `This link can accept up to ${n} ${n === 1 ? "submission" : "submissions"}.`;
}

/** "Used X of Y" — a grandfathered limit above 100 is shown as it is. */
export function usageLine(useCount: number, maxUses: number): string {
  return `Used ${useCount} of ${maxUses}`;
}

/** Shown ONLY while older pages remain — a loaded-page count is never a total. */
export function loadedCountLabel(n: number): string {
  return `Loaded ${n} ${n === 1 ? "questionnaire" : "questionnaires"}`;
}
