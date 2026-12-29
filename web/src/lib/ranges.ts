import type { MetricRange, MetricType } from "@/lib/types";
import { formatBand, formatReadingValue, type BandVerdict, type ResolvedBand } from "@/lib/schedule";
import { metricValueOrNull } from "@/lib/units";

/**
 * User-owned reference ranges. A reading is only ever compared with a range the person set or accepted; the product's
 * own proposal (`SeriesSummaryOut.suggested_range`) is a SUGGESTION they can accept or edit.
 *
 * ALL range copy lives in this ONE object. TWIN (byte-identical strings, same keys): Android
 * `ui/Ranges.kt` `RangeCopy` ↔ iOS `UI/Metrics.swift` `RangeCopy`. Never say Normal / In band /
 * Abnormal. Pure — the offline viewer bundles `web/src/lib` by source.
 */
export const RangeCopy = {
  CHOOSE_RANGE: "Choose a range",
  USE_SUGGESTED: "Use suggested range",
  REMOVE_RANGE: "Remove my range",
  SOURCE_GENERAL: "General adult reference",
  SOURCE_CONDITION: "Based on a condition in this person's record",
  FIELD_BLANK_NOTE: "Leave a field blank for no limit on that side.",
  WITHIN: "Within your range",
  ABOVE: "Above your range",
  BELOW: "Below your range",
  REMOVE_CONFIRM_TITLE: "Remove your range?",
  REMOVE_CONFIRM_BODY: "Readings will no longer be compared with a range until you choose one again.",
  KEEP_RANGE: "Keep it",
  NO_RANGE_YET: "No range set yet",
} as const;

/** `SUGGESTION_NOTE`: "Suggested: {band} {unit} — {source}. This is general information, not
 *  medical advice. Use the range your clinician gave you if you have one." `band` is the
 *  output of `formatBand` in the shown unit (e.g. "90–120/60–80"). */
export function suggestionNote(band: string, unit: string | null | undefined, source: string): string {
  const shown = unit ? `${band} ${unit}` : band;
  return `Suggested: ${shown} — ${source}. This is general information, not medical advice. Use the range your clinician gave you if you have one.`;
}

/**
 * The `{band}` of `SUGGESTION_NOTE` for a drawable suggestion (shown unit): `formatBand`'s
 * "90–120/60–80" when a series has both edges, else the available edge on its own ("≥ 3.9" /
 * "≤ 10", a missing first series reads "—" before a diastolic pair). Null when no edge is
 * available, so the note shows whenever the suggestion offers at least one edge.
 */
export function suggestionBandText(sug: {
  low?: number | null; high?: number | null; value2Low?: number | null; value2High?: number | null;
} | null | undefined): string | null {
  if (!sug) return null;
  const part = (lo?: number | null, hi?: number | null): string | null =>
    lo != null && hi != null ? formatBand(lo, hi)
      : lo != null ? `≥ ${formatReadingValue(lo)}`
        : hi != null ? `≤ ${formatReadingValue(hi)}` : null;
  const first = part(sug.low, sug.high);
  const second = part(sug.value2Low, sug.value2High);
  if (first === null && second === null) return null;
  return second === null ? first : `${first ?? "—"}/${second}`;
}

/** The source line for a suggestion's label: a condition-based one names the record, anything
 *  else is the general adult reference. */
export function suggestionSource(label: string | null | undefined): string {
  return label === "Condition-based target" ? RangeCopy.SOURCE_CONDITION : RangeCopy.SOURCE_GENERAL;
}

/** The ONE verdict wording behind every measurement status chip, row and report line. */
export function rangeVerdictLabel(verdict: NonNullable<BandVerdict>): string {
  return verdict === "high" ? RangeCopy.ABOVE : verdict === "low" ? RangeCopy.BELOW : RangeCopy.WITHIN;
}

const COMPONENTS = ["low", "high", "target", "value2_low", "value2_high"] as const;
type Component = (typeof COMPONENTS)[number];

/**
 * Whether the capture line offers "Choose a range": the policy was DELIVERED and its
 * resolved (personal-only) range holds no bound or target on any component. Never when the
 * policy is unavailable. TWIN: Android `ui/Ranges.kt` `offersRangeChoice` ↔ iOS
 * `UI/Metrics.swift` `offersRangeChoice`; shared vectors `offers_range_choice` in
 * tests/fixtures/lab_reference_ranges_v1.json.
 */
export function offersRangeChoice(delivered: boolean, resolved: ResolvedBand | null | undefined): boolean {
  return delivered && !(resolved && COMPONENTS.some((k) => resolved[k] != null));
}

/** True when the person has stored at least one bound or target (a favourite-only row has none). */
export function hasPersonalBounds(override: MetricRange | null | undefined): boolean {
  return !!override && COMPONENTS.some((k) => override[k] != null);
}

/**
 * EDITOR PRE-FILL RULE (owner-approved, twin of Android/iOS): the editor opens an EMPTY field on
 * the suggestion (or, with none delivered, the built-in band) ONLY while the person has no
 * personal bound at all. Once they have any bound or target, a side they left blank stays blank
 * (a high-only "≤ 10" must not reopen with a low of 3.9, whose Save would add an unwanted limit);
 * "Use suggested range" remains the explicit way to fill those sides.
 */
export function shouldPrefillFromSuggestion(override: MetricRange | null | undefined): boolean {
  return !hasPersonalBounds(override);
}

/**
 * The weight range a saved weight goal writes: the goal's target beside the person's own low and
 * high, which stay in the unit they were set in. Null when the target has no value in that unit:
 * then nothing is written, because the save replaces the whole range.
 * TWIN: Android ui/Ranges.kt ↔ iOS UI/Metrics.swift.
 */
export function weightTargetRange(
  mine: Pick<MetricRange, "low" | "high" | "unit"> | undefined,
  target: number,
  unit: string,
): { unit: string; low: number | null; high: number | null; target: number } | null {
  if (mine?.low == null && mine?.high == null) return { unit, low: null, high: null, target };
  const converted = mine.unit ? metricValueOrNull("weight", target, unit, mine.unit) : null;
  return converted === null ? null : { unit: mine.unit!, low: mine.low, high: mine.high, target: converted };
}

/**
 * The body of "Use suggested range": for every component the person has NOT set, the
 * suggestion's value exactly as received (in the suggestion's own, canonical unit); every
 * component they HAVE set (target included) is kept, converted into that unit. Null when the
 * suggestion fills nothing, or a kept value cannot be converted — then the action is not offered.
 */
export function suggestedUpsert(
  suggestion: ResolvedBand | null | undefined,
  override: MetricRange | null | undefined,
  metric: MetricType,
): ({ unit: string } & Record<Component, number | null>) | null {
  if (!suggestion) return null;
  const unit = suggestion.unit;
  let filled = 0;
  const out = { unit } as { unit: string } & Record<Component, number | null>;
  for (const k of COMPONENTS) {
    const mine = override?.[k] ?? null;
    if (mine != null) {
      const kept = override?.unit && override.unit !== unit ? metricValueOrNull(metric, mine, override.unit, unit) : mine;
      if (kept === null) return null;
      out[k] = kept;
      continue;
    }
    const sug = suggestion[k] ?? null;
    if (sug != null && suggestion.states?.[k] === "available") {
      out[k] = sug;
      filled += 1;
    } else out[k] = null;
  }
  return filled > 0 ? out : null;
}
