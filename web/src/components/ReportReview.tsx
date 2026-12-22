import { type ReactNode, useCallback, useEffect, useId, useRef, useState } from "react";
import { ReportView } from "@/components/ReportView";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { reportIsEmpty, reportRendererComplete, reportSectionLabel, REPORT_SECTION_KEYS } from "@/lib/report";
import {
  acknowledgeHereditary,
  applyPreview,
  canContinueReview,
  canFinishReview,
  changeReviewScope,
  continueReview,
  currentReviewToken,
  initialReviewState,
  invalidateReview,
  REPORT_REVIEW_COPY,
  type ReportReviewState,
  reviewNeedsAcknowledgment,
  type ReviewRefusalKind,
  reviewRefusalMessage,
  reviewRefusalOf,
  type ReviewScope,
  startReview,
} from "@/lib/reportReview";
import type { ReportPreview, ReportPreviewRequest, ReportSection } from "@/lib/types";
import { formatDate } from "@/lib/utils";

export type ReportReviewHandle = ReturnType<typeof useReportReview>;

/** The 409 review refusal kind of a failed mint / reviewed template save, if it is one. */
export function reviewRefusalOfError(error: unknown): ReviewRefusalKind | null {
  return error instanceof ApiError && error.isApiResponse ? reviewRefusalOf(error.status, error.detail) : null;
}

/**
 * The ONE review state per consumer (person share dialog, hub share, Reports
 * builder). Owns the in-memory receipt: a preview response is applied only to the scope and
 * generation it was asked for, any scope change (owner, family, person, sections, window,
 * conditions, hub, expiry, display format) drops it, and a local PHI clear (sign-out, account
 * switch) drops it too. Twin of Android `ui/ReportReview.kt` ↔ iOS `UI/ReportReview.swift`.
 */
export function useReportReview(scope: ReviewScope | null, onStateChange?: (state: ReportReviewState<ReportPreview>) => void) {
  const [state, setState] = useState<ReportReviewState<ReportPreview>>(initialReviewState);
  const stateRef = useRef(state);
  const [refusal, setRefusal] = useState<ReviewRefusalKind | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const notify = useRef(onStateChange);
  notify.current = onStateChange;
  const update = useCallback((f: (s: ReportReviewState<ReportPreview>) => ReportReviewState<ReportPreview>) => {
    stateRef.current = f(stateRef.current);
    setState(stateRef.current);
    notify.current?.(stateRef.current);
  }, []);
  const scopeRef = useRef(scope);
  scopeRef.current = scope;

  const scopeKey = scope ? JSON.stringify(scope) : "";
  useEffect(() => {
    const current = scopeRef.current;
    if (current && stateRef.current.scope) {
      const before = stateRef.current.generation;
      update((s) => changeReviewScope(s, current));
      if (stateRef.current.generation !== before) {
        setRefusal(null);
        setError(null);
        setLoading(false);
      }
    }
  }, [scopeKey, update]);

  useEffect(() => {
    const clear = () => {
      update(invalidateReview);
      setRefusal(null);
      setError(null);
      setLoading(false);
    };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, [update]);

  const start = useCallback(async () => {
    const captured = scopeRef.current;
    if (!captured) return;
    update((s) => startReview(s, captured));
    const generation = stateRef.current.generation;
    setRefusal(null);
    setError(null);
    setLoading(true);
    const body: ReportPreviewRequest = {
      sections: captured.hubRef ? [] : [...captured.sections],
      condition_ids: captured.hubRef ? [] : [...captured.conditionIds],
      window_days: captured.windowDays,
      hub_ref: captured.hubRef,
      expires_in_days: captured.expiresInDays,
    };
    try {
      const preview = await api.previewReport(captured.familyId, captured.memberId, body);
      update((s) => applyPreview(s, captured, generation, preview));
    } catch (err) {
      if (stateRef.current.generation === generation) setError(err);
    } finally {
      if (stateRef.current.generation === generation) setLoading(false);
    }
  }, [update]);

  const edit = useCallback(() => {
    update(invalidateReview);
    setRefusal(null);
    setError(null);
    setLoading(false);
  }, [update]);

  /** A final action came back 409 review-required / changed: drop the receipt, keep the draft. */
  const refuse = useCallback((kind: ReviewRefusalKind) => {
    update(invalidateReview);
    setError(null);
    setLoading(false);
    setRefusal(kind);
  }, [update]);

  return {
    state,
    refusal,
    error,
    loading,
    start,
    edit,
    refuse,
    reset: edit,
    acknowledge: (on: boolean) => update((s) => acknowledgeHereditary(s, on)),
    proceed: () => update(continueReview),
    token: currentReviewToken(state),
    active: state.phase !== "selection" || refusal !== null,
    rendererComplete: state.preview ? reportRendererComplete(state.preview.report) : false,
    canFinish: canFinishReview(state, state.preview ? reportRendererComplete(state.preview.report) : false),
  };
}

function previewErrorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  return "Couldn't load the review. Check your connection and try again.";
}

/**
 * The canonical review panel: what the doctor will see, the explicit exclusions, the relatives
 * acknowledgment (only when the report really carries relatives' rows), the renderer hold and the
 * announced 409 recovery. `children` is the delivery step (link options / template name), shown
 * only once Continue was chosen AND this renderer shows everything the preview returned.
 */
export function ReportReview({
  review,
  memberName,
  available,
  onEdit,
  continueLabel = REPORT_REVIEW_COPY.CONTINUE,
  testIdPrefix,
  children,
}: {
  review: ReportReviewHandle;
  memberName: string;
  available: readonly ReportSection[];
  onEdit: () => void;
  /** The review → delivery button (the doctor flow says "Continue to delivery").
   *  Twin: Android ui/ReportReview.kt ↔ iOS UI/ReportReview.swift continue label. */
  continueLabel?: string;
  /** The doctor flow passes "doctor": the test ids `doctor.edit` / `doctor.renderer-hold` its
   *  Android and iOS twins carry. */
  testIdPrefix?: string;
  children?: ReactNode;
}) {
  const headingRef = useRef<HTMLHeadingElement>(null);
  const againRef = useRef<HTMLButtonElement>(null);
  const ackId = useId();
  const { state, refusal } = review;
  const preview = state.preview;

  useEffect(() => {
    if (state.phase === "review") headingRef.current?.focus();
  }, [state.phase, state.generation, preview === null]);
  useEffect(() => {
    if (refusal) againRef.current?.focus();
  }, [refusal]);

  if (refusal && state.phase === "selection") {
    return (
      <section className="space-y-3" aria-label={REPORT_REVIEW_COPY.REVIEW_HEADING}>
        <div role="alert" aria-atomic="true" className="space-y-2 rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm">
          <p>{reviewRefusalMessage(refusal)}</p>
          <div className="flex flex-wrap gap-2">
            <Button ref={againRef} onClick={() => void review.start()}>
              {REPORT_REVIEW_COPY.REVIEW_AGAIN}
            </Button>
            <Button variant="outline" onClick={onEdit}>
              {REPORT_REVIEW_COPY.EDIT_SECTIONS}
            </Button>
          </div>
        </div>
      </section>
    );
  }

  const report = preview?.report;
  const included = report ? report.sections : [];
  const excluded = REPORT_SECTION_KEYS.filter((k) => available.includes(k) && !included.includes(k));
  const needsAck = reviewNeedsAcknowledgment(state);
  const complete = review.rendererComplete;

  return (
    <section className="space-y-4" aria-labelledby={`${ackId}-heading`}>
      <h3 id={`${ackId}-heading`} ref={headingRef} tabIndex={-1} className="text-base font-semibold outline-none">
        {REPORT_REVIEW_COPY.REVIEW_HEADING}
      </h3>
      <Button variant="outline" size="sm" onClick={onEdit} data-testid={testIdPrefix && `${testIdPrefix}.edit`}>
        {REPORT_REVIEW_COPY.EDIT_SECTIONS}
      </Button>
      {review.loading && (
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Spinner className="size-4" /> Assembling the report…
        </p>
      )}
      {review.error != null && !review.loading && (
        <p role="alert" className="text-sm text-destructive">{previewErrorMessage(review.error)}</p>
      )}
      {report && (
        <>
          <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-sm">
            <dt className="text-muted-foreground">Person</dt>
            <dd>{memberName}</dd>
            <dt className="text-muted-foreground">Window</dt>
            <dd>{report.window_days ? `Last ${report.window_days} days` : "Default windows"}</dd>
            <dt className="text-muted-foreground">Included</dt>
            <dd>{report.hub ? report.hub.title : included.map((k) => reportSectionLabel(k)).join(", ")}</dd>
            {!report.hub && excluded.length > 0 && (
              <>
                <dt className="text-muted-foreground">{REPORT_REVIEW_COPY.EXCLUDED_HEADING}</dt>
                <dd>{excluded.map((k) => reportSectionLabel(k)).join(", ")}</dd>
              </>
            )}
          </dl>
          <p className="text-xs text-muted-foreground">{REPORT_REVIEW_COPY.UNSUPPORTED_DOMAINS}</p>
          <div className="max-h-[50vh] overflow-y-auto rounded-md border bg-background p-4">
            {reportIsEmpty(report) ? (
              <p className="text-sm text-muted-foreground">{REPORT_REVIEW_COPY.EMPTY_REPORT}</p>
            ) : (
              <ReportView report={report} metaLine={`Preview · ${formatDate(report.generated_at)}`} forPrint showPrint={false} />
            )}
          </div>
          {!complete && (
            <p role="status" aria-live="polite" data-testid={testIdPrefix && `${testIdPrefix}.renderer-hold`} className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/40 dark:text-amber-200">
              {REPORT_REVIEW_COPY.WEB_RENDERER_HOLD}
            </p>
          )}
          {complete && needsAck && (
            <label htmlFor={`${ackId}-ack`} className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/40 dark:text-amber-200">
              <input
                id={`${ackId}-ack`}
                type="checkbox"
                className="mt-0.5"
                checked={state.acknowledgedHereditary}
                onChange={(e) => review.acknowledge(e.target.checked)}
              />
              <span>{REPORT_REVIEW_COPY.HEREDITARY_ACK}</span>
            </label>
          )}
          {complete && state.phase === "review" && (
            <Button className="w-full" disabled={!canContinueReview(state)} onClick={review.proceed}>
              {continueLabel}
            </Button>
          )}
          {complete && state.phase === "delivery" && canFinishReview(state, complete) && children}
        </>
      )}
    </section>
  );
}
