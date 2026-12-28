import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { PageHeader } from "@/components/PageHeader";
import { LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { SectionCard } from "@/components/ui/section";
import { ageReferenceDay, type LifeDates } from "@/lib/age";
import { api } from "@/lib/api";
import { useMemberRoute } from "@/lib/memberRoute";
import {
  type GrowthChartDef,
  type Sex,
  GROWTH_CHARTS,
  estimatePercentile,
  monthsBetween,
  percentileLabel,
} from "@/lib/growth";
import type { Measurement } from "@/lib/types";
import { measurementForComputation } from "@/lib/units";
import { today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

const GROWTH_METRICS = ["weight", "height", "head_circumference", "bmi"];

/** The readings the curves can use: from before age 20, and for BMI from age 2, so that a BMI logged
 *  outside those ages does not stand in for the ones that weights and heights give.
 *  TWIN: Android / iOS `growthReadings`. */
function growthReadings(birth: string, readings: Measurement[]): Measurement[] {
  const birthday = (age: number) => `${Number.parseInt(birth, 10) + age}${birth.slice(4, 10)}`;
  const [two, twenty] = [birthday(2), birthday(20)];
  return readings.filter((m) => {
    const day = m.measured_at.slice(0, 10);
    return day <= twenty && (m.metric_type !== "bmi" || day >= two);
  });
}

/** Every curve ends at 20, so an adult with nothing from before then to plot would get empty
 *  charts. A reading from before then whose unit needs review keeps them: the page says so.
 *  Someone who died on an unknown day counts as an adult 20 years after their birth.
 *  `readings` are those of `growthReadings`.
 *  TWIN: Android / iOS `pastGrowthCurves`. */
function pastGrowthCurves(person: LifeDates, readings: Measurement[]): boolean {
  const birth = person.birth_date;
  return (
    !!birth &&
    monthsBetween(birth, ageReferenceDay(person, today()) ?? today()) >= 240 &&
    GROWTH_CHARTS.every((chart) => growthPoints(chart, readings, birth).length === 0) &&
    readings.every((m) => measurementForComputation(m))
  );
}

/** Compact age (e.g. "6y" / "8m") — the reference's identity-chip suffix. Measured at death for
 *  someone who has died (`lib/age.ts`), and absent when that day or the birth isn't known. */
function ageLabel(person: LifeDates): string | null {
  const day = ageReferenceDay(person, today());
  if (!person.birth_date || !day || person.birth_date > day) return null;
  const months = monthsBetween(person.birth_date, day);
  return months >= 24 ? `${Math.floor(months / 12)}y` : `${Math.round(months)}m`;
}

/** Plain-language description of how a percentile sits against the median. */
function medianRelation(p: number): string {
  const d = p - 50;
  if (Math.abs(d) <= 5) return "tracking near the median";
  const dir = d > 0 ? "above" : "below";
  return Math.abs(d) <= 20 ? `tracking just ${dir} the median` : `tracking well ${dir} the median`;
}

interface Pt {
  months: number;
  value: number;
}

/** Short ordinal percentile (e.g. "58th") for the card header — the reference's compact tag. */
function shortPercentile(p: number | null): string {
  if (p == null) return "—";
  const suffix =
    p % 10 === 1 && p % 100 !== 11
      ? "st"
      : p % 10 === 2 && p % 100 !== 12
        ? "nd"
        : p % 10 === 3 && p % 100 !== 13
          ? "rd"
          : "th";
  return `${p}${suffix}`;
}

export function GrowthPage() {
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const familyId = activeUnit?.id;

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const selfId =
    members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/growth", selfId });
  const member = members.data?.find((m) => m.id === activeMember);

  // Growth standards are sex-specific; default to the member's sex, overridable.
  const memberSex: Sex = member?.sex === "male" ? "male" : "female";
  const [sex, setSex] = useState<Sex | "">("");
  const activeSex: Sex = (sex || memberSex) as Sex;

  const measurements = useQuery({
    queryKey: ["measurements", familyId, activeMember, "growth"],
    // The curves need the whole history (without a start the server answers the last 90 days), and
    // every reading of it: thinning can drop the weight that a height of the same day needs for BMI.
    // One read per metric, because a sensor's history can pass the size a single read may have.
    queryFn: async () =>
      (await Promise.all(GROWTH_METRICS.map((metric_type) =>
        api.listMeasurements(familyId!, { member_id: activeMember, metric_type, start: "1900-01-01" }),
      ))).flat(),
    enabled: !!familyId && !!activeMember,
  });

  const birthDate = member?.birth_date;
  const readings = useMemo(
    () => (birthDate ? growthReadings(birthDate, measurements.data ?? []) : []),
    [birthDate, measurements.data],
  );
  const excluded = readings.filter((m) => !measurementForComputation(m)).length;
  const adultOnly = measurements.isSuccess && !!member && pastGrowthCurves(member, readings);
  if (!activeUnit) return <LoadingScreen />;

  return (
    <div className="">
      <PageHeader
        title="Growth charts"
        actions={
          <div className="flex items-center gap-2">
            <Select
              className="w-auto"
              value={activeSex}
              onChange={(e) => setSex(e.target.value as Sex)}
              aria-label="Reference sex"
            >
              <option value="female">Girls</option>
              <option value="male">Boys</option>
            </Select>
            {member && ageLabel(member) && (
              <span className="text-[12px] font-medium text-muted-foreground">
                {ageLabel(member)}
              </span>
            )}
          </div>
        }
      />

      {!member?.birth_date ? (
        <p className="rounded-md border border-ochre/40 bg-ochre-tint px-3 py-2 text-sm text-foreground">
          Add this person's <strong>date of birth</strong> (on their profile) to plot growth — the
          charts are by age, so an exact birth date is needed.
        </p>
      ) : measurements.isLoading ? (
        <PageSkeleton kind="cards" rows={4} />
      ) : adultOnly ? (
        <p className="text-sm text-muted-foreground">
          Growth curves stop at age 20, and there are no readings from before then to plot. Later
          readings are on the <Link className="font-semibold text-primary hover:underline" to={`/measurements/${activeMember}`}>Measurements page</Link>.
        </p>
      ) : (
        <div className="grid gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr))]">
          {GROWTH_CHARTS.map((chart) => (
            <GrowthChartCard
              key={chart.metric}
              chart={chart}
              sex={activeSex}
              birthDate={member.birth_date!}
              measurements={readings}
            />
          ))}
        </div>
      )}

      {excluded > 0 && <p className="mt-3 text-xs text-muted-foreground">{excluded} excluded from calculations — Unit needs review.</p>}
      <p className="mt-6 text-xs text-muted-foreground">
        Percentiles are an approximate visualisation from a curated subset of the WHO (0–5y) and CDC
        (BMI 2–20y) growth standards — for tracking, not a clinical growth assessment. Discuss any
        concern about growth with your paediatrician.
      </p>
    </div>
  );
}

function bmiPoints(measurements: Measurement[], birthDate: string): Pt[] {
  // Prefer logged BMI; else derive from same-day weight (kg) + height (cm).
  const direct = toPoints(measurements, "bmi", birthDate);
  if (measurements.some((m) => m.metric_type === "bmi")) return direct;
  const byDay = new Map<string, { w?: number; h?: number }>();
  for (const original of [...measurements].sort((a, b) => a.measured_at.localeCompare(b.measured_at))) {
    if (!original.measured_at) continue;
    const m = measurementForComputation(original);
    const day = original.measured_at.slice(0, 10);
    const e = byDay.get(day) ?? {};
    if (original.metric_type === "weight") e.w = m?.value;
    if (original.metric_type === "height") e.h = m?.value;
    byDay.set(day, e);
  }
  const out: Pt[] = [];
  for (const [day, { w, h }] of byDay) {
    if (w && h && h > 0) {
      const bmi = w / (h / 100) ** 2;
      out.push({ months: monthsBetween(birthDate, day), value: bmi });
    }
  }
  return out.sort((a, b) => a.months - b.months);
}

function toPoints(
  measurements: Measurement[],
  metric: string,
  birthDate: string,
): Pt[] {
  return measurements
    .filter((m) => m.metric_type === metric && m.value != null && m.measured_at)
    .map((m) => ({
      months: monthsBetween(birthDate, m.measured_at!.slice(0, 10)),
      value: measurementForComputation(m)?.value ?? null,
    }))
    .filter((p): p is Pt => p.value!==null)
    .sort((a, b) => a.months - b.months);
}

/** The readings `chart` can plot: those from the ages its curves cover. */
function growthPoints(chart: GrowthChartDef, measurements: Measurement[], birthDate: string): Pt[] {
  const raw =
    chart.metric === "bmi"
      ? bmiPoints(measurements, birthDate)
      : toPoints(measurements, chart.source, birthDate);
  return raw.filter((p) => p.months >= chart.minMonths && p.months <= chart.maxMonths);
}

function GrowthChartCard({
  chart,
  sex,
  birthDate,
  measurements,
}: {
  chart: GrowthChartDef;
  sex: Sex;
  birthDate: string;
  measurements: Measurement[];
}) {
  const points = useMemo(() => growthPoints(chart, measurements, birthDate), [chart, measurements, birthDate]);

  const sources = chart.metric === "bmi"
    ? measurements.some((m) => m.metric_type === "bmi") ? ["bmi"] : ["weight", "height"]
    : [chart.source];
  const relevant = measurements.filter((m) => sources.includes(m.metric_type));
  const latestUnavailable = sources.some((source) => {
    const newest = relevant.filter((m) => m.metric_type === source)
      .sort((a, b) => b.measured_at.localeCompare(a.measured_at))[0];
    return newest != null && !measurementForComputation(newest);
  });
  const latest = latestUnavailable ? undefined : points[points.length - 1];
  const pct = latest ? estimatePercentile(chart, sex, latest.months, latest.value) : null;

  return (
    <SectionCard>
      <div className="flex items-baseline justify-between gap-2">
        <p className="text-sm font-semibold">{chart.label}</p>
        {latest && (
          <span className="text-xs font-medium text-muted-foreground">
            <span className="tabular-nums">
              {latest.value.toFixed(1)} {chart.unit}
            </span>
            {pct != null && (
              <>
                {" · "}
                <span className="font-semibold text-primary">{shortPercentile(pct)}</span>
              </>
            )}
          </span>
        )}
      </div>
      {points.length === 0 ? (
        <p className="py-8 text-center text-sm text-muted-foreground">
          {relevant.some((m) => !measurementForComputation(m))
            ? `${chart.label} readings unavailable — Unit needs review.`
            : `No ${chart.metric === "bmi" ? chart.label : chart.label.toLowerCase()} readings in range yet.`}
        </p>
      ) : (
        <div className="mt-2">
          <GrowthSvg chart={chart} sex={sex} points={points} latestUnavailable={latestUnavailable} />
        </div>
      )}
      {chart.metric === "head" && latest && pct != null && (
        <p className="mt-2 text-xs font-medium text-muted-foreground">
          {percentileLabel(pct)} · {medianRelation(pct)}
        </p>
      )}
    </SectionCard>
  );
}

function GrowthSvg({
  chart,
  sex,
  points,
  latestUnavailable,
}: {
  chart: GrowthChartDef;
  sex: Sex;
  points: Pt[];
  latestUnavailable: boolean;
}) {
  const W = 320;
  const H = 200;
  const padL = 34;
  const padB = 26;
  const padT = 10;
  const padR = 26;
  const bands = chart.bands[sex];

  // X range: clamp to the data's span (a little padding), within the chart's age range.
  const maxAgePts = Math.max(...points.map((p) => p.months));
  const xMax = Math.min(chart.maxMonths, Math.max(bands[2]?.m ?? 12, Math.ceil(maxAgePts + 2)));
  const xMin = chart.minMonths;

  // Y range from the bands within [xMin,xMax] + the points.
  const inRange = bands.filter((b) => b.m >= xMin && b.m <= xMax);
  const ys = [...inRange.flatMap((b) => [b.p3, b.p97]), ...points.map((p) => p.value)];
  const yMin = Math.min(...ys) * 0.96;
  const yMax = Math.max(...ys) * 1.04;

  const xOf = (m: number) => padL + ((m - xMin) / (xMax - xMin || 1)) * (W - padL - padR);
  const yOf = (v: number) => padT + (1 - (v - yMin) / (yMax - yMin || 1)) * (H - padT - padB);

  const bandPts = (key: "p3" | "p50" | "p97") => inRange.map((b) => [xOf(b.m), yOf(b[key])]);
  const bandLine = (key: "p3" | "p50" | "p97") =>
    bandPts(key)
      .map((p, i) => `${i === 0 ? "M" : "L"}${p[0].toFixed(1)},${p[1].toFixed(1)}`)
      .join(" ");

  // Soft filled envelope between the P3 and P97 bands (the reference's tinted growth corridor).
  const top = bandPts("p97");
  const bottom = bandPts("p3");
  const areaPath = top.length
    ? `M${top.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" L")} L${[...bottom]
        .reverse()
        .map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`)
        .join(" L")} Z`
    : "";

  const childLine = points
    .map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.months).toFixed(1)},${yOf(p.value).toFixed(1)}`)
    .join(" ");
  const last = points[points.length - 1];
  const edge = inRange.length ? inRange[inRange.length - 1] : null;

  const ageTicks = [xMin, Math.round((xMin + xMax) / 2), xMax];
  const yTicks = [yMin, (yMin + yMax) / 2, yMax];
  const ageLabel = (m: number) => (m >= 24 ? `${Math.round(m / 12)}y` : `${Math.round(m)}m`);

  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className="w-full"
      role="img"
      aria-label={latestUnavailable
        ? `${chart.label} for ${sex}: latest reading unavailable.`
        : `${chart.label} for ${sex}: latest value around the ${percentileLabel(
          estimatePercentile(chart, sex, last.months, last.value),
        )}.`}
    >
      {/* percentile corridor */}
      {areaPath && <path d={areaPath} className="fill-sage" opacity={0.13} />}
      <path d={bandLine("p97")} fill="none" stroke="currentColor" className="text-muted-foreground/40" strokeWidth={1} />
      <path d={bandLine("p50")} fill="none" stroke="currentColor" className="text-muted-foreground/70" strokeWidth={1} strokeDasharray="4 4" />
      <path d={bandLine("p3")} fill="none" stroke="currentColor" className="text-muted-foreground/40" strokeWidth={1} />
      {/* right-edge percentile labels */}
      {edge && (
        <>
          <text x={W - padR + 3} y={yOf(edge.p97) + 3} className="fill-ink-3 text-[7px]">
            P97
          </text>
          <text x={W - padR + 3} y={yOf(edge.p50) + 3} className="fill-ink-3 text-[7px]">
            P50
          </text>
          <text x={W - padR + 3} y={yOf(edge.p3) + 3} className="fill-ink-3 text-[7px]">
            P3
          </text>
        </>
      )}
      {/* child series */}
      <path d={childLine} fill="none" stroke="currentColor" className="text-primary" strokeWidth={3} strokeLinecap="round" strokeLinejoin="round" />
      {points.map((p, i) => (
        <circle key={i} cx={xOf(p.months)} cy={yOf(p.value)} r={2.2} className="fill-primary" />
      ))}
      <circle cx={xOf(last.months)} cy={yOf(last.value)} r={4} className="fill-card stroke-primary" strokeWidth={3} />
      {/* axes */}
      <line x1={padL} y1={H - padB} x2={W - padR} y2={H - padB} className="stroke-border" strokeWidth={1} />
      <line x1={padL} y1={padT} x2={padL} y2={H - padB} className="stroke-border" strokeWidth={1} />
      {ageTicks.map((m, i) => (
        <text key={i} x={xOf(m)} y={H - padB + 12} textAnchor="middle" className="fill-muted-foreground text-[8px]">
          {ageLabel(m)}
        </text>
      ))}
      {yTicks.map((v, i) => (
        <text key={i} x={padL - 4} y={yOf(v) + 3} textAnchor="end" className="fill-muted-foreground text-[8px]">
          {v.toFixed(chart.metric === "bmi" || chart.unit === "kg" ? 1 : 0)}
        </text>
      ))}
      <text x={(W + padL) / 2} y={H - 2} textAnchor="middle" className="fill-muted-foreground text-[9px]">
        Age
      </text>
      <text x={10} y={H / 2} textAnchor="middle" transform={`rotate(-90 10 ${H / 2})`} className="fill-muted-foreground text-[9px]">
        {chart.unit}
      </text>
    </svg>
  );
}
