import { addDaysIso, formatDecimalInput, parseNumber } from "@/lib/utils";

/**
 * What the medication and supplement forms check before they save: the dose pair, a course's
 * length and the review of an entry the person already has. TWIN: Android `ui/RegimenCreation.kt` ↔ iOS `UI/RegimenCreation.swift`, on the same
 * literal vectors (`regimenCreation.test.ts` ↔ `RegimenCreationTest.kt` ↔
 * `RegimenCreationTests.swift`). The dose rule is the server's `validate_regimen_dose`
 * (`app/services/supplement.py`).
 */

export const DOSE_NOT_KNOWN = "Dose not known";
/** The server's own sentence for a half-filled pair (422 `regimen_dose_invalid`). */
export const REGIMEN_DOSE_PROMPT = "Enter an amount and unit, or choose Dose not known.";
export const COURSE_DAYS_REQUIRED = "Enter how many days the course lasts.";

export type RegimenDose = { dose: number | null; dose_unit: string | null };

/** The pair to save: a positive amount with a unit, or two nulls when the dose isn't known. Null
 *  when it is neither, which holds Save. */
export function regimenDose(amount: string, unit: string, unknown: boolean): RegimenDose | null {
  if (unknown) return { dose: null, dose_unit: null };
  const dose = parseNumber(amount);
  const dose_unit = unit.trim();
  return dose !== null && Number.isFinite(dose) && dose > 0 && dose_unit ? { dose, dose_unit } : null;
}

/** A course's length in whole days, 1 to 9999: ASCII digits only. Null for anything else. */
export function parseCourseDays(raw: string): number | null {
  const text = raw.trim();
  return /^[0-9]{1,4}$/.test(text) && Number(text) > 0 ? Number(text) : null;
}

/** The day a course's length counts from: the start of its latest period, so a course started
 *  again counts from that day and not from its first start. ISO dates; null when none is known. */
export function courseStart(startedOn: string | null, spans: { started_on: string }[] | null | undefined): string | null {
  return (spans ?? []).reduce<string | null>((last, s) => (last === null || s.started_on > last ? s.started_on : last), null) ?? startedOn;
}

/** Whole days from one ISO date to another, both counted, as the length field shows them. Empty when
 *  either is missing or the end is before the start. */
export function courseLength(started: string | null, ended: string | null): string {
  if (!started || !ended) return "";
  const days = Math.round((Date.parse(ended) - Date.parse(started)) / 86_400_000) + 1;
  return days > 0 ? String(days) : "";
}

/** The last day of a course of `days` started again on `today`, the day of its own schedule. One
 *  whose planned start is still ahead begins then, as on the server. */
export function restartedCourseEnd(startedOn: string | null, today: string, days: number): string {
  return addDaysIso(startedOn && startedOn > today ? startedOn : today, days - 1);
}

// ---- a possible duplicate -------------------------------------------------------------------

/** The fixed copy of the duplicate review. TWIN: Android / iOS `DuplicateReviewCopy`. */
export const DUPLICATE_REVIEW_COPY = {
  createTitle: (what: string) => `You already have ${what}. Add another?`,
  restartTitle: "Start taking again?",
  person: (name: string) => `For ${name}`,
  personUnavailable: "Person unavailable. Try again.",
  support: "Use another entry for a different strength or course.",
  view: "View existing",
  add: "Add another",
  restart: "Start taking again",
  back: "Go back",
} as const;
/** The server's 409 `regimen_intent_changed`: this attempt was already saved, with other details. */
export const REGIMEN_INTENT_CHANGED = "This entry was already saved with different details.";

export interface DuplicateCandidate {
  id: string;
  member_id: string;
  kind: string;
  name: string;
  dose: number | null;
  dose_unit: string | null;
  is_course: boolean;
  started_on: string | null;
  ended_on: string | null;
}
export interface DuplicateReview {
  /** The entries changed after a confirmation: the new list needs its own. */
  changed: boolean;
  member_id: string;
  kind: string;
  candidates: DuplicateCandidate[];
  review_version: string;
}

/** `detail` of DossierMD's own JSON 409; null for anything else. */
function conflictDetail(error: unknown): Record<string, unknown> | null {
  const { status, isApiResponse, detail } = (error ?? {}) as { status?: unknown; isApiResponse?: unknown; detail?: unknown };
  return status === 409 && isApiResponse === true && detail !== null && typeof detail === "object"
    ? detail as Record<string, unknown> : null;
}

/** The server compared the entry with the person's list before it stored anything: the write's key
 *  is not spent, and the same key sends the confirmation. */
export function isDuplicateRefusal(error: unknown): boolean {
  const code = conflictDetail(error)?.code;
  return code === "regimen_duplicate_review_required" || code === "regimen_duplicate_review_changed";
}

/** The unit an item is counted in now, from the refusal of a stock amount typed in another one (409
 *  `supply_unit_changed`). The server reads its receipt for the key before it compares the units, so
 *  nothing is stored under this key and it sends the checked amount. TWIN: Android / iOS `supplyUnitNow`. */
export function supplyUnitNow(error: unknown): string | null {
  const detail = conflictDetail(error);
  return detail?.code === "supply_unit_changed" && typeof detail.unit === "string" ? detail.unit : null;
}

/** The review a duplicate refusal asks for, read from the error's body. Null when it is something
 *  else, carries no version to confirm with (an automated caller), or answers for another person or
 *  kind than was sent. */
export function duplicateReview(error: unknown, sent: { member_id?: string | null; kind?: string | null }): DuplicateReview | null {
  if (!isDuplicateRefusal(error)) return null;
  const { code, member_id, kind, candidates, review_version } = conflictDetail(error)!;
  if (member_id !== sent.member_id || kind !== sent.kind || typeof review_version !== "string" || !Array.isArray(candidates)) return null;
  return { changed: code === "regimen_duplicate_review_changed", member_id, kind, candidates, review_version } as DuplicateReview;
}

/** The entry a 409 `regimen_intent_changed` names. */
export function savedRegimenEntry(error: unknown): { id: string; member_id: string } | null {
  const detail = conflictDetail(error);
  return detail?.code === "regimen_intent_changed" && typeof detail.resource_id === "string" && typeof detail.member_id === "string"
    ? { id: detail.resource_id, member_id: detail.member_id } : null;
}

type Confirmable = { confirm_duplicate?: boolean; review_version?: string | null };

/** `body` with the person's confirmation of `review`, or without any. */
export function confirmingDuplicate<B extends object>(body: Readonly<B>, review: DuplicateReview | null): B {
  const { confirm_duplicate: _c, review_version: _v, ...rest } = body as B & Confirmable;
  return (review ? { ...rest, confirm_duplicate: true, review_version: review.review_version } : rest) as B;
}

/** Sends a create or restart. When the entries it was confirmed against are gone there is nothing
 *  left to review, so it goes once more as an ordinary one. */
export async function sendRegimen<B extends object, R>(body: B, send: (body: B) => Promise<R>): Promise<R> {
  try {
    return await send(body);
  } catch (error) {
    const none = isDuplicateRefusal(error) && (body as Confirmable).confirm_duplicate
      && (conflictDetail(error)!.candidates as unknown[] | undefined)?.length === 0;
    if (!none) throw error;
    return send(confirmingDuplicate(body, null));
  }
}

/** "5 mg", or "Dose not known" for a missing or half-filled one. */
export function candidateAmount(c: Pick<DuplicateCandidate, "dose" | "dose_unit">): string {
  return c.dose != null && c.dose > 0 && c.dose_unit ? `${formatDecimalInput(c.dose)} ${c.dose_unit}` : DOSE_NOT_KNOWN;
}

/** What the title says the person already has: the name, with the amount when it is known. */
export function candidateTitle(c: Pick<DuplicateCandidate, "name" | "dose" | "dose_unit">): string {
  const amount = candidateAmount(c);
  return amount === DOSE_NOT_KNOWN ? c.name : `${c.name} ${amount}`;
}

/** A course's dates in the account's format; null for an ongoing entry. */
export function candidateCourse(
  c: Pick<DuplicateCandidate, "is_course" | "started_on" | "ended_on">, format: (iso: string) => string,
): string | null {
  if (!c.is_course) return null;
  if (c.started_on && c.ended_on) return `Course, ${format(c.started_on)} to ${format(c.ended_on)}`;
  return c.started_on ? `Course from ${format(c.started_on)}` : "Course";
}
