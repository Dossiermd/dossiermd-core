import { Link } from "react-router-dom";
import { BMI_CHILD_NOTE, briCategory, bmiCategory, isKnownMinor, SHAPE_CHILD_NOTE, whrCategory, whtrCategory } from "@/lib/analytics";
import {
  computeBmi,
  computeBri,
  computeWhr,
  computeWhtr,
} from "@/lib/schedule";
import type { Measurement, Member, MetricType } from "@/lib/types";
import { measurementForComputation } from "@/lib/units";
import { cn, today } from "@/lib/utils";

function latestOf(all: Measurement[], t: MetricType): Measurement | undefined {
  return [...all]
    .filter((m) => m.metric_type === t)
    .sort((a, b) => new Date(b.measured_at).getTime() - new Date(a.measured_at).getTime())[0];
}

/** What a known child's BMI shows instead of an adult category — one component for the
 *  body-composition tile and the BMI analytics panel. The whole sentence is the link (its
 *  accessible name) when the Growth page is reachable; plain text otherwise (the offline
 *  viewer, a shared report). TWIN: Android/iOS `BmiChildNote`. */
export function BmiChildNote({ growthHref }: { growthHref?: string | null }) {
  return (
    <p role="note" className="text-[11px] font-medium text-muted-foreground">
      {growthHref ? (
        <Link to={growthHref} className="text-primary underline underline-offset-2">
          {BMI_CHILD_NOTE}
        </Link>
      ) : (
        BMI_CHILD_NOTE
      )}
    </p>
  );
}

/**
 * BMI + its body-shape alternatives, derived from the person's latest readings —
 * one shared block used on the person-page Measurements card and the Measurements
 * page. BMI misses central adiposity; waist/hip circumference indices capture it:
 * waist-to-height (healthy < 0.5), waist-to-hip (sex-specific abdominal-obesity
 * cutoffs), and Body Roundness Index (a visceral-fat estimate). Twin math lives in
 * `web/src/lib/schedule.ts` (formulas) + `web/src/lib/analytics.ts` (category bands),
 * mirrored on Android (`ui/Metrics.kt` + `ui/Analytics.kt`).
 */
export function BodyComposition({
  measurements,
  member,
  growthHref = null,
}: {
  measurements: Measurement[];
  member: Member;
  /** The person's Growth page, when the caller can open it — the child note links there. */
  growthHref?: string | null;
}) {
  // Select the latest ORIGINAL first: a review row must not reveal an older normal value.
  const latest = (metric: MetricType) => {
    const original = latestOf(measurements, metric);
    return original ? measurementForComputation(original) : null;
  };
  const w = latest("weight");
  const h = latest("height");
  const waist = latest("waist");
  const hip = latest("hip");
  const heightCm = h?.value ?? null;
  const waistCm = waist?.value ?? null;
  const hipCm = hip?.value ?? null;
  const weightKg = w?.value ?? null;
  const excluded = measurements.filter((m) =>
    ["weight", "height", "waist", "hip"].includes(m.metric_type) && !measurementForComputation(m),
  ).length;

  const bmi = weightKg != null && heightCm ? computeBmi(weightKg,heightCm) : null;
  const whtr = waistCm && heightCm ? computeWhtr(waistCm, heightCm) : null;
  const whr = waistCm && hipCm ? computeWhr(waistCm, hipCm) : null;
  const bri = waistCm && heightCm ? computeBri(waistCm, heightCm) : null;

  // Every category here is an adult's.
  const minor = isKnownMinor(member, today());
  const tiles: { label: string; value: number; cat: { label: string; tone: string } | null }[] = [];
  if (bmi != null) tiles.push({ label: "BMI", value: bmi, cat: bmiCategory(bmi, minor) });
  if (whtr != null) tiles.push({ label: "Waist-to-height", value: whtr, cat: whtrCategory(whtr, minor) });
  if (whr != null)
    tiles.push({ label: "Waist-to-hip", value: whr, cat: whrCategory(whr, member.sex, minor) });
  if (bri != null) tiles.push({ label: "Body roundness", value: bri, cat: briCategory(bri, minor) });
  const shapeUnjudged = tiles.some((t) => t.label !== "BMI" && !t.cat);

  if (tiles.length === 0 && excluded === 0) return null;

  return (
    <div>
      <p className="mb-2 text-xs font-medium text-muted-foreground">
        Body composition{" "}
        <span className="font-normal">— estimated from latest weight, height &amp; waist</span>
      </p>
      {tiles.length === 0 && <p className="text-sm text-muted-foreground">Body composition unavailable.</p>}
      {excluded > 0 && <p className="text-xs text-muted-foreground">{excluded} excluded from calculations — Unit needs review.</p>}
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {tiles.map((t) => (
          <div key={t.label} className="rounded-xl border bg-card px-3 py-2">
            <p className="text-[11px] font-medium text-muted-foreground">{t.label}</p>
            <p className="text-lg font-semibold tabular-nums">{t.value}</p>
            {t.cat ? (
              <p className={cn("text-[11px] font-medium", t.cat.tone)}>{t.cat.label}</p>
            ) : (
              t.label === "BMI" && <BmiChildNote growthHref={growthHref} />
            )}
          </div>
        ))}
      </div>
      {shapeUnjudged && <p className="mt-1.5 text-[11px] text-muted-foreground">{SHAPE_CHILD_NOTE}</p>}
      {!member.is_deceased && !minor && (whtr == null || whr == null) && (
        <p className="mt-1.5 text-[11px] text-muted-foreground">
          {waistCm == null
            ? `Log waist${hipCm == null ? " and hip" : ""} circumference for waist-based shape indices.`
            : hipCm == null
              ? "Log hip circumference for waist-to-hip ratio."
              : "Log height for waist-to-height ratio."}
        </p>
      )}
    </div>
  );
}
