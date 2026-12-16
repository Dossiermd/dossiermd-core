import { convertMetricValueChecked, metricDefinition, metricValueOrNull, MEASUREMENT_REGISTRY_V1 } from "@/lib/units";
import { DECIMAL_HINT, parseNumber } from "./utils";
import { metricLabel } from "./schedule";
import type { MeasurementRefusal, MetricBounds, MetricType } from "@/lib/types";

/**
 * Plausibility bounds for a metric.
 *
 * The numbers come from `GET /measurement-bounds` rather than being duplicated here, so the
 * client and the server can't drift: a limit one enforces and the other doesn't is how an
 * ingress hole opens. Two strengths, and the difference matters:
 *
 * * **hard** — physiologically impossible. Mirrored onto the input's `min`/`max` so the
 *   obvious case never round-trips; the server rejects it with a 422 regardless.
 * * **soft** — unusual, worth a second look. NEVER blocks. A real fever, a real hypertensive
 *   crisis and a real post-meal glucose spike all sit outside the soft band and must stay
 *   loggable; the UI asks "save anyway?" instead of refusing.
 *
 * Bounds are expressed in the metric's canonical unit, so a value entered in lb or °F is
 * converted before comparison. A unit we can't convert is not checked at all — guessing is
 * what the old `normaliseKg` "assume kg" fallback did, and that is the bug, not the fix.
 */
export type BoundsByMetric = Partial<Record<MetricType, MetricBounds>>;

export function indexBounds(rows: MetricBounds[] | undefined): BoundsByMetric {
  const out: BoundsByMetric = {};
  const bundled = Object.entries(MEASUREMENT_REGISTRY_V1).flatMap(([metric_type,d])=>d.bounds ? [{metric_type:metric_type as MetricType,unit:d.canonical_unit,...d.bounds}] : []);
  for (const b of rows ?? bundled) out[b.metric_type as MetricType] = b;
  return out;
}

/**
 * Built-in physiological/count metrics cannot be negative; custom series may be signed.
 *
 * Twin: Android `ui/AddMeasurementDialog.kt measurementValueAllowed` ↔ iOS
 * `UI/Metrics.swift measurementValueAllowed`. All three gate a keystroke, and on iOS this is
 * the ONLY sign check in the Save gate, so they have to agree.
 *
 * The sign comes from the shared strict decimal parser. Unparsed drafts keep the minus
 * fallback, so the field stays clearable but cannot settle on a lone minus. Exponents are
 * not decimals; the complete save validation also refuses invalid drafts without a minus.
 */
export function measurementValueAllowed(metric: MetricType, value: string): boolean {
  if (metric === "other") return true;
  const parsed = parseNumber(value);
  return parsed !== null ? parsed >= 0 : !value.includes("-") && !value.includes("−");
}

/** Optional range drafts may be blank; invalid text must never clear a stored bound.
 * Twin: Android ui/Metrics.kt ↔ iOS UI/Metrics.swift rangeFieldError/rangeBandError.
 */
export function rangeFieldError(value: string): string | null {
  return value.trim() && parseNumber(value) === null ? DECIMAL_HINT : null;
}

export function rangeBandError(
  paired: boolean, low: string, high: string, v2Low: string, v2High: string, target = "",
): string | null {
  const fields = paired ? [low, high, target, v2Low, v2High] : [low, high, target];
  if (fields.some((value) => rangeFieldError(value) !== null)) return DECIMAL_HINT;
  const inverted = (a: string, b: string) => {
    const lo = parseNumber(a), hi = parseNumber(b);
    return lo !== null && hi !== null && lo > hi;
  };
  if (inverted(low, high)) return paired
    ? "Systolic low must be less than systolic high."
    : "The low value must be less than the high value.";
  if (paired && inverted(v2Low, v2High)) return "Diastolic low must be less than diastolic high.";
  return null;
}

/** Bounds are projected with inverse affine coefficients, never rounded for comparison. */
function projected(b:MetricBounds,metric:MetricType,unit:string|null|undefined,low:number,high:number) {
  const lo=convertMetricValueChecked(metric,low,b.unit,unit);
  const hi=convertMetricValueChecked(metric,high,b.unit,unit);
  return lo.status==="ok" && hi.status==="ok" ? {min:lo.value,max:hi.value} : null;
}
export function isImplausible(bounds:BoundsByMetric,metric:MetricType,value:number,unit:string|null|undefined):boolean {
  if(!Number.isFinite(value)) return true;
  const b=bounds[metric];
  if(!b) return false;
  const p=projected(b,metric,unit,b.hard_min,b.hard_max);
  return !p || value<p.min || value>p.max;
}
export function isUnusual(bounds:BoundsByMetric,metric:MetricType,value:number,unit:string|null|undefined):boolean {
  const b=bounds[metric];
  if(!b || isImplausible(bounds,metric,value,unit)) return false;
  const p=projected(b,metric,unit,b.soft_min,b.soft_max);
  return p!==null && (value<p.min || value>p.max);
}
export function inputLimits(bounds:BoundsByMetric,metric:MetricType,unit:string|null|undefined,field:"value"|"value2"="value"):{min?:number;max?:number} {
  const b=bounds[metric];
  if(!b) return {};
  const lo=field==="value2" ? b.value2_hard_min : b.hard_min,hi=field==="value2" ? b.value2_hard_max : b.hard_max;
  if(lo==null || hi==null) return {};
  return projected(b,metric,unit,lo,hi) ?? {};
}
export function entryBoundNumber(value:number):string { return value.toFixed(8).replace(/\.?0+$/," ").trim(); }
export function measurementEntryRefusal(metric:MetricType,value:number,value2:number|null|undefined,unit:string|null|undefined):MeasurementRefusal|null {
  const d=metricDefinition(metric);
  const base={metric_type:metric,entered_unit:unit ?? null,allowed_units:d?.allowed_units ?? []};
  if(d && convertMetricValueChecked(metric,0,unit,d.canonical_unit).status==="unsupported") return {...base,code:"measurement_unit_unsupported",field:"unit"};
  const bounds=indexBounds(undefined);
  for(const [field,v] of [["value",value],["value2",value2]] as const) {
    if(v==null) continue;
    const p=inputLimits(bounds,metric,unit,field);
    if(!Number.isFinite(v) || (p.min!==undefined && v<p.min) || (p.max!==undefined && v>p.max)) return {...base,code:"measurement_value_out_of_bounds",field,min:p.min ?? null,max:p.max ?? null};
  }
  return null;
}
export function measurementRefusalMessage(detail:MeasurementRefusal):string {
  const label=metricLabel(detail.metric_type);
  if(detail.code==="measurement_unit_unsupported") return `Choose a supported unit for ${label}: ${detail.allowed_units.join(", ")}. Your entry is still here.`;
  const u=detail.entered_unit?.trim() || metricDefinition(detail.metric_type)?.canonical_unit || "";
  if(detail.min==null || detail.max==null) return `Enter a finite value for ${label}.`;
  return `Enter ${label} between ${entryBoundNumber(detail.min)} and ${entryBoundNumber(detail.max)}${u ? ` ${u}` : ""}.`;
}
export function unusualNote(bounds:BoundsByMetric,metric:MetricType,value:number,unit:string|null|undefined,enteredText?:string):string|null {
  const b=bounds[metric];
  if(!b || !isUnusual(bounds,metric,value,unit)) return null;
  const p=projected(b,metric,unit,b.soft_min,b.soft_max);
  if(!p) return null;
  const u=unit?.trim() || metricDefinition(metric)?.canonical_unit || "";
  const suffix=u ? ` ${u}` : "";
  return `${enteredText ?? entryBoundNumber(value)}${suffix} is outside the usual entry range of ${entryBoundNumber(p.min)}–${entryBoundNumber(p.max)}${suffix}. Check the value and unit before saving.`;
}

/**
 * A blood pressure entered with the diastolic at or above the systolic — almost always the two
 * fields swapped. A SOFT confirmation, never a rejection: a genuinely narrow or
 * inverted reading is rare but real. Twin: Android/iOS `looksSwapped`.
 */
export function looksSwapped(sys: number, dia: number): boolean {
  return sys > 0 && dia >= sys;
}

/**
 * The largest plausible change in a metric between two readings, as a fraction of the previous
 * value per day, with an absolute floor. Only metrics where a unit confusion or a fat-finger is
 * both common AND a slow real change is the norm are listed; glucose/BP/HR legitimately swing and
 * are deliberately absent. Twin: Android/iOS `MAX_JUMP`.
 */
const MAX_JUMP: Partial<Record<MetricType, { perDay: number; floor: number }>> = {
  weight: { perDay: 0.02, floor: 3 },
  height: { perDay: 0.01, floor: 5 },
  head_circumference: { perDay: 0.02, floor: 3 },
};

/**
 * Is the move from `prev` to `next` (both in the metric's canonical unit, `days` apart) larger
 * than that metric's plausible change? Drives a SOFT confirmation, never a rejection.
 * Metrics with no table entry never flag. Twin: Android/iOS `bigJump`.
 */
export function bigJump(metric: MetricType, prev: number, next: number, days: number): boolean {
  const rule = MAX_JUMP[metric];
  if (!rule) return false;
  const allowed = Math.max(rule.floor, Math.abs(prev) * rule.perDay * Math.max(days, 1));
  return Math.abs(next - prev) > allowed;
}

// The alternate units a fat-finger unit confusion most often produces, per metric (canonical
// unit first is not required — we try every entry). Twin: Android/iOS `ALT_UNITS`.
const ALT_UNITS: Partial<Record<MetricType, { canonical: string; units: string[] }>> = {
  weight: { canonical: "kg", units: ["kg", "lb", "st"] },
  height: { canonical: "cm", units: ["cm", "in", "ft", "m"] },
  waist: { canonical: "cm", units: ["cm", "in"] },
  hip: { canonical: "cm", units: ["cm", "in"] },
  head_circumference: { canonical: "cm", units: ["cm", "in"] },
};

/**
 * "Did you mean <value> <other unit>?" — when the number just typed would be a big jump from the
 * previous reading in the CURRENT unit, but reading it in one of the metric's alternate units
 * lands right by the previous value (the classic 181-lb-typed-as-kg case). Returns the
 * same number in the alternate unit, or null. Twin: Android/iOS `altUnitHint`.
 */
export function altUnitHint(
  metric: MetricType,
  value: number,
  unit: string | null | undefined,
  prevCanonical: number,
): { value: number; unit: string } | null {
  const alt = ALT_UNITS[metric];
  if (!alt || !Number.isFinite(value) || !Number.isFinite(prevCanonical)) return null;
  const asEntered = metricValueOrNull(metric,value,unit,alt.canonical);
  // Only offer a hint when the entered reading is itself suspect (a big jump).
  if (asEntered===null || !bigJump(metric, prevCanonical, asEntered, 0)) return null;
  for (const u of alt.units) {
    if (u === (unit ?? alt.canonical)) continue;
    const asAlt = metricValueOrNull(metric,value,u,alt.canonical);
    if (asAlt !== null && !bigJump(metric, prevCanonical, asAlt, 0)) {
      return { value, unit: u };
    }
  }
  return null;
}

/**
 * Whether `metric` has a big-jump rule at all — gates the log dialog's previous-reading fetch, so
 * BP, glucose and the rest cost no request. Twin: Android `ui/Metrics.kt hasJumpRule` ↔ iOS
 * `UI/Metrics.swift hasJumpRule`.
 */
export function hasJumpRule(metric: MetricType): boolean {
  return Object.prototype.hasOwnProperty.call(MAX_JUMP, metric);
}

/**
 * The log dialog's soft confirm against the series' OWN previous reading, or null.
 * A unit slip ("Did you mean 181 lb?") is offered whatever the elapsed time — a number that lands
 * by the previous reading in another unit is a slip however old that reading is; otherwise the
 * plain confirm fires only when the move exceeds what `bigJump` allows over the days between them.
 * Values compare in the metric's canonical unit (kg / cm). Twin: Android `ui/Metrics.kt
 * bigJumpNote` ↔ iOS `UI/Metrics.swift bigJumpNote` — keep the copy byte-identical.
 */
export function bigJumpNote(
  metric: MetricType,
  value: number,
  unit: string | null | undefined,
  prevValue: number,
  prevUnit: string | null | undefined,
  prevAtMs: number,
  atMs: number,
): string | null {
  const alt = ALT_UNITS[metric];
  if (!hasJumpRule(metric) || !alt || !Number.isFinite(value) || !Number.isFinite(prevValue))
    return null;
  const prevC = metricValueOrNull(metric,prevValue,prevUnit,alt.canonical);
  const nextC = metricValueOrNull(metric,value,unit,alt.canonical);
  if(prevC===null || nextC===null) return null;
  const hint = altUnitHint(metric, value, unit, prevC);
  if (hint) return `That's a big change from your last reading. Did you mean ${hint.value} ${hint.unit}?`;
  const days = Math.floor(Math.abs(atMs - prevAtMs) / 86_400_000);
  return bigJump(metric, prevC, nextC, days)
    ? "That's a big change from your last reading. Save it if it's right."
    : null;
}


export type MeasurementFormError = { field: string; message: string };

/** Keep raw decimal drafts; parseNumber owns parsing. Twin: native measurementDraftError. */
export function measurementDraftError(metric: MetricType, value: string, value2: string | null, unit: string): MeasurementFormError | null {
  const v = parseNumber(value), v2 = value2 === null || !value2.trim() ? null : parseNumber(value2);
  if (v === null) return { field: "value", message: DECIMAL_HINT };
  if (value2 !== null && value2.trim() && v2 === null) return { field: "value2", message: DECIMAL_HINT };
  const detail = measurementEntryRefusal(metric, v, v2, unit);
  return detail ? { field: detail.field, message: measurementRefusalMessage(detail) } : null;
}

/** Only the two typed measurement refusals are interpreted; other errors keep their fallback. */
export function measurementServerRefusal(detail: unknown): MeasurementFormError | null {
  if (!detail || typeof detail !== "object") return null;
  const d = detail as MeasurementRefusal;
  if ((d.code !== "measurement_unit_unsupported" && d.code !== "measurement_value_out_of_bounds") ||
      typeof d.metric_type !== "string" || typeof d.field !== "string" ||
      !Array.isArray(d.allowed_units) || !d.allowed_units.every((u) => typeof u === "string")) return null;
  return { field: d.field, message: measurementRefusalMessage(d) };
}
