import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Growth — a child's weight, length and head circumference against the reference curves.
 *
 * The reference tables and the percentile maths are the app's (`@/lib/growth`:
 * `GROWTH_CHARTS`, `monthsBetween`, `bandAt`, `estimatePercentile`, `percentileLabel`) — the
 * curated WHO/CDC subset, not a second copy of it.
 *
 * **Two deliberate differences from the app's page.**
 *
 * * It reads canonical DAY BUCKETS. A growth chart spans years, which is
 *   exactly the window the rollup contract says is drawn at day grain
 *  , and one growth reading per day means a bucket IS the
 *   reading. Legacy archives first rebuild these from their complete checked readings.
 * * The chart carries NO shaded reference band. A growth reference moves with age — the P3
 *   at twelve months is not the P3 at four years — so a single band across a two-year chart
 *   would be a picture of the wrong thing. The percentile is given per reading instead, at
 *   the age that reading was taken, which is the number a clinician actually asks for.
 *
 * A growth percentile needs a full date of birth (`birth_date`); a birth YEAR alone can be
 * eleven months out at this age, which moves a percentile by more than the thing being
 * measured. So the page says what it needs rather than inventing a birthday.
 */
import { MeasurementChart } from "@/components/MeasurementChart";
import {
  bandAt,
  estimatePercentile,
  GROWTH_CHARTS,
  monthsBetween,
  percentileLabel,
  type GrowthChartDef,
  type Sex,
} from "@/lib/growth";
import { bucketToPoint, type BucketPoint } from "@/lib/rollup";
import { formatDate } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { Ruler } from "lucide-react";
import { useMemo } from "react";
import { PageHeader } from "~/components/PageHeader";
import { combinedStatus, SectionEmpty } from "~/components/SectionEmpty";
import type { MeasurementDailyBucket, MemberRow } from "~/data/datasets";
import { useMeasurementBuckets } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";
import { bucketAsDaily } from "~/data/series";

export function Growth() {
  const { memberId, member, members, status: membersStatus } = useMemberScope();
  const { rows: buckets, status } = useMeasurementBuckets(memberId);
  // "Everyone" has no single date of birth, so the page is per-person: whoever the shell is
  // showing, else every child the archive can actually chart.
  const subjects = member ? [member] : members;

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Growth"
        subtitle="Weight, length and head circumference against the WHO and CDC reference curves."
      />
      {buckets.some(b => (b.excluded_unconvertible ?? 0) > 0) && <p className="mb-3 text-sm text-muted-foreground">Unit needs review — {buckets.reduce((n,b) => n+(b.excluded_unconvertible ?? 0),0)} readings excluded from growth calculations.</p>}
      {subjects.length === 0 || (buckets.length === 0 && combinedStatus(status) !== "settled") ? (
        <SectionEmpty
          status={[membersStatus, status]}
          icon={<Ruler />}
          loading="Loading readings…"
          title="This archive lists no people"
        />
      ) : (
        <div className="space-y-10">
          {subjects.map((subject) => (
            <PersonGrowth
              key={subject.id}
              member={subject}
              buckets={buckets.filter((b) => b.member_id === subject.id)}
              showName={subjects.length > 1}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function PersonGrowth({
  member,
  buckets,
  showName,
}: {
  member: MemberRow;
  buckets: MeasurementDailyBucket[];
  showName: boolean;
}) {
  const sex = member.sex === "male" || member.sex === "female" ? (member.sex as Sex) : null;
  const birth = member.birth_date ?? null;
  const id = `growth-${member.id}`;

  if (!birth || !sex) {
    return (
      <section aria-labelledby={id}>
        <h2 id={id} className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
          {member.display_name}
        </h2>
        <Card className="mt-3 p-4">
          <p className="text-sm text-muted-foreground">
            {!birth
              ? member.birth_year != null
                ? "Growth percentiles need a full date of birth; this archive records only a birth year."
                : "Growth percentiles need a full date of birth; this archive records no date of birth for them."
              : "Growth references are published per sex at birth, which this archive doesn't record for them."}{" "}
            The readings themselves are on the Measurements page.
          </p>
        </Card>
      </section>
    );
  }

  const charts = GROWTH_CHARTS.map((chart) => ({
    chart,
    rows: readingsFor(buckets, chart, birth),
    latestUnavailable: [...buckets].filter(b => b.metric_type === chart.source && b.custom_metric == null)
      .sort((a,b) => b.day.localeCompare(a.day))[0]?.excluded_unconvertible,
  })).filter(({ chart, rows }) => rows.some((r) => inRange(chart, r.months)));

  return (
    <section aria-labelledby={id}>
      {showName && (
        <h2 id={id} className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
          {member.display_name}
        </h2>
      )}
      {!showName && (
        <h2 id={id} className="sr-only">
          {member.display_name}
        </h2>
      )}
      {charts.length === 0 ? (
        <Card className="mt-3 p-4">
          <p className="text-sm text-muted-foreground">
            This archive has no weight, length, head-circumference or BMI readings taken at an
            age the reference curves cover.
          </p>
        </Card>
      ) : (
        <div className="mt-3 space-y-6">
          {charts.map(({ chart, rows, latestUnavailable }) => (
            <GrowthChart key={chart.metric} chart={chart} sex={sex} rows={rows} latestUnavailable={Boolean(latestUnavailable)} />
          ))}
        </div>
      )}
    </section>
  );
}

interface Reading {
  bucket: NonNullable<ReturnType<typeof bucketAsDaily>>;
  months: number;
}

function GrowthChart({
  chart,
  sex,
  rows,
  latestUnavailable,
}: {
  chart: GrowthChartDef;
  sex: Sex;
  rows: Reading[];
  latestUnavailable: boolean;
}) {
  useFormatPreferences();
  const points: BucketPoint[] = useMemo(
    () => rows.map(r=>bucketToPoint(r.bucket,false)).filter((p): p is BucketPoint => p !== null),
    [rows],
  );
  const newest = rows[rows.length - 1];
  const latestPct = newest.bucket.last == null ? null : estimatePercentile(chart, sex, newest.months, newest.bucket.last);
  const band = bandAt(chart.bands[sex], newest.months);
  return (
    <Card className="p-4">
      <h3 className="text-sm font-semibold">{chart.label}</h3>
      {latestUnavailable ? <p className="mt-1 text-sm text-muted-foreground">Latest growth reading unavailable — unit needs review. Earlier readings remain below.</p> : <p className="mt-1 text-sm text-muted-foreground">
        Latest {newest.bucket.last == null ? "—" : round1(newest.bucket.last)} {chart.unit} at {Math.round(newest.months)} months —{" "}
        {percentileLabel(latestPct)}. At that age the reference runs {round1(band.p3)} (3rd percentile) ·{" "}
        {round1(band.p50)} (median) · {round1(band.p97)} (97th percentile) {chart.unit}.
      </p>}
      <div className="mt-3">
        <MeasurementChart
          data={points}
          grain="day"
          showControls={false}
          refLow={null}
          refHigh={null}
          yLabel={`${chart.label} (${chart.unit})`}
          xLabel="Date"
        />
      </div>
      <div className="mt-3">
        <Table>
          <THead>
            <TR>
              <TH>Measured</TH>
              <TH align="right">Age (months)</TH>
              <TH align="right">Value</TH>
              <TH>Percentile</TH>
            </TR>
          </THead>
          <TBody>
            {[...rows].reverse().map((row) => (
              <TR key={`${row.bucket.day}-${row.bucket.metric_type}`}>
                <TD>{formatDate(row.bucket.day)}</TD>
                <TD align="right" className="tabular-nums">
                  {Math.round(row.months)}
                </TD>
                <TD align="right" className="tabular-nums">
                  {row.bucket.last == null ? "—" : round1(row.bucket.last)} {chart.unit}
                </TD>
                <TD>{percentileLabel(row.bucket.last == null ? null : estimatePercentile(chart, sex, row.months, row.bucket.last))}</TD>
              </TR>
            ))}
          </TBody>
        </Table>
      </div>
      <p className="mt-2 text-xs text-ink-3">
        Tracking, not a clinical growth assessment — discuss any concern with a paediatrician.
      </p>
    </Card>
  );
}

// --- helpers -------------------------------------------------------------------------

/** The buckets that feed one chart, oldest first, each with the child's age at that day.
 *  A chart reads the day's LAST reading — the same value the measurements index shows. */
function readingsFor(
  buckets: MeasurementDailyBucket[],
  chart: GrowthChartDef,
  birth: string,
): Reading[] {
  return buckets
    .filter((b) => b.metric_type === chart.source && b.custom_metric == null && b.unit === chart.unit && !(b.excluded_unconvertible && b.excluded_unconvertible > 0))
    .sort((a, b) => a.day.localeCompare(b.day))
    .flatMap(original => {
      const bucket = bucketAsDaily(original, chart.unit);
      return bucket ? [{ bucket, months: monthsBetween(birth, bucket.day) }] : [];
    });
}

function inRange(chart: GrowthChartDef, months: number): boolean {
  return months >= chart.minMonths && months <= chart.maxMonths;
}

function round1(value: number): string {
  return String(Math.round(value * 10) / 10);
}
