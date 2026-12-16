import { ArrowDown, ArrowUp, Check } from "lucide-react";
import { useMemo } from "react";
import { captureStatus, type CaptureDraft, type SummaryState } from "@/lib/measurementSummary";
import { drawableBand, effectiveRange, formatBand, isCumulativeMetric, measurementSeriesKey, seriesLabel, type BandVerdict } from "@/lib/schedule";
import type { Member } from "@/lib/types";
import { EditRangeDialog } from "@/components/EditRangeDialog";
import { Button } from "@/components/ui/button";
import { offersRangeChoice, RangeCopy } from "@/lib/ranges";
import { measurementFetchBounds } from "@/lib/timeRange";
import { summaryScope, useMeasurementSummary } from "@/lib/useMeasurementSummary";
import { effectiveTimeZone, isoDateInZone } from "@/lib/utils";

/**
 * The ONE capture comparison for manual entry, voice review and document review. The
 * draft's own entered values are compared (`captureStatus`) with the SERVER-RESOLVED policy of
 * the draft's person, series and proposed account date (a label-only summary, hist 12 / AGP 0).
 * No local default, override or condition matching: without a delivered policy the comparison
 * says it is unavailable. It never gates Save/Confirm/Import.
 *
 * TWIN: Android `ui/CaptureRangeContext.kt` ↔ iOS `UI/CaptureRangeContext.swift`.
 */
export const CAPTURE_UNAVAILABLE = "Target comparison unavailable";
export const CAPTURE_LABELS: Record<NonNullable<BandVerdict>, string> = {
  high: RangeCopy.ABOVE,
  low: RangeCopy.BELOW,
  normal: RangeCopy.WITHIN,
};

/** The label-only policy for a draft's person/series/proposed account date; null draft → none. */
export function useCapturePolicy(familyId: string | undefined, draft: CaptureDraft | null): SummaryState {
  const tz = effectiveTimeZone();
  const day = draft ? isoDateInZone(draft.measuredAt, tz) : null;
  const scope = useMemo(() => {
    if (!draft || !day) return null;
    try {
      const window = measurementFetchBounds({ preset: "custom", start: day, end: day }, tz);
      return summaryScope(draft.memberId, draft.metric, draft.customMetric, draft.unit, window);
    } catch {
      return null;
    }
    // The scope is the draft's identity and day, not its values.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft?.memberId, draft?.metric, draft?.customMetric, draft?.metric === "other" ? draft?.unit : null, day, tz]);
  return useMeasurementSummary(familyId, scope).state;
}

export interface CaptureComparison {
  status: BandVerdict;
  /** "Personal target 3.9–10 mmol/L", in the draft's unit; null without a drawable band. */
  band: string | null;
}

/** Pure: the comparison a capture surface shows for this draft and policy. */
export function captureComparison(draft: CaptureDraft, policy: SummaryState): CaptureComparison {
  const status = captureStatus(draft, policy);
  const range = policy.status === "ready" ? policy.summary.resolved_range : null;
  const shown = drawableBand(effectiveRange(range, draft.metric, draft.unit));
  // Without a draft unit the band stays in the delivered range's own unit, so name that one.
  const shownUnit = draft.unit || range?.unit;
  const unit = shownUnit ? ` ${shownUnit}` : "";
  const band = status !== null && range && shown.low != null && shown.high != null
    ? `${range.label} ${formatBand(shown.low, shown.high, shown.value2Low, shown.value2High)}${unit}`
    : null;
  return { status, band };
}

export function CaptureRangeContext({ familyId, draft, compact = false, offerRangeFor }: {
  familyId: string | undefined;
  /** Null while the entry is blank or invalid: nothing to compare. */
  draft: CaptureDraft | null;
  /** One line (document review rows); the dialog shows the band beneath the verdict. */
  compact?: boolean;
  /** Single-entry log dialog only: the person a "Choose a range" offer would save the range for.
   *  Shown when the policy was delivered and holds no personal bound; never gates Save. */
  offerRangeFor?: Member;
}) {
  const policy = useCapturePolicy(familyId, draft);
  if (!draft) return null;
  const { status, band } = captureComparison(draft, policy);
  // The log dialog's line is ONE polite live region whatever it shows (every branch renders the
  // same root span, so React keeps the element): saving a range from the offer unmounts the
  // focused "Choose a range" button, and the verdict that replaces it must still be heard. Review
  // rows have no offer to replace and stay quiet. TWIN: Android `liveRegion` ↔ iOS announcement.
  const live = offerRangeFor && !compact ? { "aria-live": "polite" as const, "aria-atomic": true } : {};
  if (status === null && offerRangeFor && !compact && policy.status === "ready"
      && !isCumulativeMetric(draft.metric, draft.customMetric) && !policy.summary.daily_totals
      && offersRangeChoice(true, policy.summary.resolved_range)) {
    // (A cumulative series has no per-reading verdict — `captureStatus` stays null after a save —
    // so no offer there.)
    const series = seriesLabel(measurementSeriesKey({ metric_type: draft.metric, custom_metric: draft.customMetric }));
    return (
      <span className="flex flex-wrap items-center gap-2" data-testid="capture-range" {...live}>
        <span className="text-xs text-muted-foreground">{RangeCopy.NO_RANGE_YET}</span>
        <EditRangeDialog familyId={familyId ?? ""} member={offerRangeFor} metric={draft.metric}
          customMetric={draft.customMetric} unit={draft.unit} override={undefined}
          suggested={policy.summary.suggested_range ?? null}
          trigger={<Button type="button" variant="outline" size="sm" aria-label={`Choose a range for ${series}`}>{RangeCopy.CHOOSE_RANGE}</Button>} />
      </span>
    );
  }
  if (status === null) {
    return <span className="text-xs text-muted-foreground" data-testid="capture-range" {...live}>{CAPTURE_UNAVAILABLE}</span>;
  }
  const Icon = status === "high" ? ArrowUp : status === "low" ? ArrowDown : Check;
  const tone = status === "normal" ? "text-sage" : "text-clay";
  return (
    <span className={compact ? "inline-flex items-center gap-1" : "flex flex-col gap-0.5"} data-testid="capture-range" {...live}>
      <span className={`inline-flex items-center gap-1 text-xs font-semibold ${tone}`}>
        <Icon className="size-3.5" aria-hidden /> {CAPTURE_LABELS[status]}
      </span>
      {band && !compact && <span className="text-xs text-muted-foreground">{band}</span>}
    </span>
  );
}
