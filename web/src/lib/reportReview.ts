/**
 * The report review state, a pure in-memory reducer (no API, storage, query or
 * toast import: viewer-reachable). Twin of Android `ui/ReportReview.kt` ↔ iOS
 * `UI/ReportReview.swift`; copy and refusal vectors pinned by `tests/fixtures/report_review_v1.json`.
 *
 * The receipt (`preview.review_token`) lives ONLY in this state: never a URL, persistent query
 * cache, storage, clipboard, analytics, offline queue or vault. `invalidateReview` drops it.
 */

/** The canonical copy (byte-identical on web, Android and iOS). */
export const REPORT_REVIEW_COPY = {
  REVIEW_HEADING: "Review what your doctor will see",
  REVIEW_ACTION: "Review what your doctor will see",
  SECTIONS_HEADING: "Sections to include",
  SENSITIVE_GROUP: "Only include these if you want to share them.",
  UNSUPPORTED_DOMAINS: "Journal entries and sexual-activity logs are not included in reports.",
  HEREDITARY_ACK:
    "I understand this includes health information about relatives. Their names are hidden, but their relationship may identify them.",
  LIVE_LINK_WARNING:
    "This link shows the selected sections as they change until it expires. Anyone with the link and password can open it. Revoking it stops future access; it cannot remove copies already saved.",
  EMPTY_REPORT: "No data in these sections",
  REVIEW_REQUIRED: "Review this report before sharing. Update the app if you cannot see a review step.",
  REPORT_CHANGED: "This report changed. Review it again before sharing.",
  WEB_RENDERER_HOLD: "A complete preview is not available here yet. You can still manage existing links.",
  NATIVE_RENDERER_HOLD:
    "Use the web app to review and share this report. You can still manage existing links here.",
  VIEWER_RENDERER_HOLD:
    "A complete preview is not available here yet. Edit the sections to print a report without documents.",
  LEGACY_LINK_REVIEW: "Review this link’s sections",
  EDIT_SECTIONS: "Edit sections",
  CONTINUE: "Continue",
  REVIEW_AGAIN: "Review again",
  EXCLUDED_HEADING: "Not included",
  LABEL_FIELD: "Label (optional)",
  LABEL_HINT: "Don't include health details in the label.",
} as const;

export type ReviewRefusalKind = "review_required" | "report_changed";

/** A 409 review refusal of a mint / reviewed template save, by its `detail.code` only. Anything
 *  else (private_source, the legacy string detail, other codes or statuses) is not a review
 *  refusal and keeps its existing handling. */
export function reviewRefusalOf(status: number, detail: unknown): ReviewRefusalKind | null {
  if (status !== 409 || detail === null || typeof detail !== "object") return null;
  const code = (detail as { code?: unknown }).code;
  if (code === "report_review_required") return "review_required";
  if (code === "report_changed") return "report_changed";
  return null;
}

export function reviewRefusalMessage(kind: ReviewRefusalKind): string {
  return kind === "review_required" ? REPORT_REVIEW_COPY.REVIEW_REQUIRED : REPORT_REVIEW_COPY.REPORT_CHANGED;
}

/** Everything a receipt is bound to, as the client sees it. Any change invalidates a review. */
export interface ReviewScope {
  /** Session generation + user id: a sign-out, account switch or lock changes it. */
  owner: string;
  familyId: string;
  memberId: string;
  sections: readonly string[];
  windowDays: number | null;
  conditionIds: readonly string[];
  hubRef: string | null;
  expiresInDays: number;
  /** The reviewer's resolved display context (country/date/time styles/timezone). */
  format: string;
}

export type ReviewPhase = "selection" | "review" | "delivery";

export interface ReviewPreview {
  review_token: string;
  review_expires_at: string;
  report: { hereditary?: readonly unknown[] | null };
}

export interface ReportReviewState<P extends ReviewPreview = ReviewPreview> {
  scope: ReviewScope | null;
  generation: number;
  preview: P | null;
  acknowledgedHereditary: boolean;
  phase: ReviewPhase;
}

export function initialReviewState<P extends ReviewPreview = ReviewPreview>(): ReportReviewState<P> {
  return { scope: null, generation: 0, preview: null, acknowledgedHereditary: false, phase: "selection" };
}

export function sameReviewScope(a: ReviewScope | null, b: ReviewScope | null): boolean {
  if (a === null || b === null) return a === b;
  const list = (x: readonly string[]) => [...x].join(",");
  const set = (x: readonly string[]) => [...x].sort().join(",");
  return (
    a.owner === b.owner &&
    a.familyId === b.familyId &&
    a.memberId === b.memberId &&
    list(a.sections) === list(b.sections) &&
    a.windowDays === b.windowDays &&
    set(a.conditionIds) === set(b.conditionIds) &&
    a.hubRef === b.hubRef &&
    a.expiresInDays === b.expiresInDays &&
    a.format === b.format
  );
}

/** Drop the preview, receipt and acknowledgment; any in-flight preview is now stale. */
export function invalidateReview<P extends ReviewPreview>(state: ReportReviewState<P>): ReportReviewState<P> {
  return { ...state, generation: state.generation + 1, preview: null, acknowledgedHereditary: false, phase: "selection" };
}

/** Begin a review of [scope]; the returned state's generation is what the preview must match. */
export function startReview<P extends ReviewPreview>(
  state: ReportReviewState<P>,
  scope: ReviewScope,
): ReportReviewState<P> {
  return { scope, generation: state.generation + 1, preview: null, acknowledgedHereditary: false, phase: "review" };
}

/** Apply a preview only to the scope and generation it was requested for. */
export function applyPreview<P extends ReviewPreview>(
  state: ReportReviewState<P>,
  scope: ReviewScope,
  generation: number,
  preview: P,
): ReportReviewState<P> {
  if (state.phase !== "review" || generation !== state.generation || !sameReviewScope(state.scope, scope)) {
    return state;
  }
  return { ...state, preview };
}

/** The scope on screen changed: a review of another scope is no longer valid. */
export function changeReviewScope<P extends ReviewPreview>(
  state: ReportReviewState<P>,
  scope: ReviewScope,
): ReportReviewState<P> {
  if (state.scope === null || sameReviewScope(state.scope, scope)) return state;
  return { ...invalidateReview(state), scope };
}

export function acknowledgeHereditary<P extends ReviewPreview>(
  state: ReportReviewState<P>,
  on: boolean,
): ReportReviewState<P> {
  return state.preview ? { ...state, acknowledgedHereditary: on } : state;
}

export function reviewNeedsAcknowledgment(state: ReportReviewState): boolean {
  return (state.preview?.report.hereditary ?? []).length > 0;
}

/** Review → delivery: a landed preview, and the relatives warning ticked when it applies. */
export function canContinueReview(state: ReportReviewState): boolean {
  return (
    state.phase === "review" &&
    state.preview !== null &&
    (!reviewNeedsAcknowledgment(state) || state.acknowledgedHereditary)
  );
}

export function continueReview<P extends ReviewPreview>(state: ReportReviewState<P>): ReportReviewState<P> {
  return canContinueReview(state) ? { ...state, phase: "delivery" } : state;
}

/** The receipt a final action may send, or null. */
export function currentReviewToken(state: ReportReviewState): string | null {
  return state.phase !== "selection" ? (state.preview?.review_token ?? null) : null;
}

/** A final action (link, reviewed template, print) is allowed only from delivery AND only when
 *  this surface actually renders everything the preview returned. */
export function canFinishReview(state: ReportReviewState, rendererComplete: boolean): boolean {
  return (
    state.phase === "delivery" &&
    state.preview !== null &&
    rendererComplete &&
    (!reviewNeedsAcknowledgment(state) || state.acknowledgedHereditary)
  );
}
