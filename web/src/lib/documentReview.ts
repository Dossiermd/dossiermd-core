// Document review: the one explicit "Mark review complete" action and its copy.
// The server (app/api/documents.py update_document) accepts `extraction_reviewed: true` only with
// `review_version` equal to the document's current content version, and refuses otherwise with one
// of two 409 codes. The client pins the version when the review opens, from a FRESH document read,
// before its suggestions mount; saves, refetches and live updates never replace it. A suggestion
// response stamped with another version retires the action until the person refreshes. Nothing
// is queued offline or retried automatically.
// Twins: Android ui/DocumentReview.kt ↔ iOS UI/DocumentReview.swift.
// Vectors: tests/fixtures/document_review_v1.json (copy also pinned against the server by
// tests/test_document_review_copy.py).
// Pure on purpose: no api.ts / query / toast import (web/src/lib is a viewer build input).

export const MARK_REVIEW_COMPLETE = "Mark review complete";
export const REVIEW_MARKED_COMPLETE = "Review marked complete";
export const PREVIOUSLY_REVIEWED = "Previously marked reviewed";
export const REOPEN_REVIEW = "Reopen review";
export const REFRESH_SUGGESTIONS = "Refresh suggestions";
/** The document page's refresh: re-reads the document metadata only, never a suggestion. */
export const REFRESH_REVIEW = "Refresh review";
export const REVIEW_HELPER = "This clears the review reminder; it does not save any more results.";
export const REVIEW_CHANGED_MESSAGE = "This document changed. Refresh suggestions and review it again.";
export const REVIEW_UPGRADE_MESSAGE = "Update the app, then mark review complete.";
export const REVIEW_MARK_FAILED = "Couldn't mark review complete. Try again.";
export const REVIEW_REOPEN_FAILED = "Couldn't reopen review. Try again.";
export const PANEL_SAVED_REVIEW_OPEN = "Lab panel saved. Document review is still open.";
export const PANEL_SAVED = "Lab panel saved.";

export type DocumentReviewRefusal = "document_review_changed" | "review_upgrade_required";

/** The version a review was opened at (null = unknown: never sent) and whether it was retired. */
export interface ReviewPin {
  version: number | null;
  stale: boolean;
}

export const UNKNOWN_REVIEW_PIN: ReviewPin = { version: null, stale: false };

interface ReviewMeta {
  parse_status?: string | null;
  extraction_review_version?: number | null;
}

interface ReviewStamp {
  extraction_reviewed_at?: string | null;
  extraction_review_method?: string | null;
}

/** The server marks review only on a parsed or skipped document. */
export function isReviewable(parseStatus: string | null | undefined): boolean {
  return parseStatus === "parsed" || parseStatus === "skipped";
}

/** Pin from a fresh document read: its version only when it is reviewable and the version is a
 *  whole number ≥ 1; otherwise unknown, which never sends. */
export function pinReview(doc: ReviewMeta): ReviewPin {
  const v = doc.extraction_review_version;
  const known = isReviewable(doc.parse_status) && typeof v === "number" && Number.isInteger(v) && v >= 1;
  return { version: known ? v : null, stale: false };
}

/** A suggestion response's stamped version: a different one retires the pinned review. A missing
 *  stamp says nothing. */
export function observePreviewVersion(pin: ReviewPin, version: number | null | undefined): ReviewPin {
  if (version == null || pin.stale || version === pin.version) return pin;
  return { ...pin, stale: true };
}

/** The server said `document_review_changed`: the pin stays retired until a refresh re-pins. */
export function retireReview(pin: ReviewPin): ReviewPin {
  return pin.stale ? pin : { ...pin, stale: true };
}

/** The exact body "Mark review complete" sends, or null when nothing may be sent. */
export function completeReviewBody(pin: ReviewPin): { extraction_reviewed: true; review_version: number } | null {
  return pin.version != null && !pin.stale ? { extraction_reviewed: true, review_version: pin.version } : null;
}

/** "Reopen review" sends only this; no version is needed. */
export function reopenReviewBody(): { extraction_reviewed: false } {
  return { extraction_reviewed: false };
}

/** Exact status + code pairs only; anything else is an ordinary failure. */
export function documentReviewRefusal(status: number, code: string | null | undefined): DocumentReviewRefusal | null {
  if (status !== 409) return null;
  return code === "document_review_changed" || code === "review_upgrade_required" ? code : null;
}

export function documentReviewRefusalMessage(refusal: DocumentReviewRefusal): string {
  return refusal === "document_review_changed" ? REVIEW_CHANGED_MESSAGE : REVIEW_UPGRADE_MESSAGE;
}

/** Structural adapter (no runtime import of api.ts): the refusal an error carries, if any. */
export function documentReviewRefusalOf(error: unknown): DocumentReviewRefusal | null {
  const e = error as { status?: unknown; detail?: unknown } | null;
  const code = (e?.detail as { code?: unknown } | null | undefined)?.code;
  return typeof e?.status === "number" && typeof code === "string" ? documentReviewRefusal(e.status, code) : null;
}

/** The status line for a stamped review: explicit → complete; any other stamp is a legacy mark
 *  that never claims a full review; no stamp → none. */
export function reviewStatusLabel(doc: ReviewStamp): string | null {
  if (!doc.extraction_reviewed_at) return null;
  return doc.extraction_review_method === "explicit" ? REVIEW_MARKED_COMPLETE : PREVIOUSLY_REVIEWED;
}

/** A lab-panel save never changes review; say so while it is still open. */
export function panelSavedMessage(doc: ReviewStamp | null | undefined): string {
  return doc?.extraction_reviewed_at ? PANEL_SAVED : PANEL_SAVED_REVIEW_OPEN;
}
