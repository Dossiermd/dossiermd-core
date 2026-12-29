import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Measurements — the archive's time series, charted at the grain the window deserves.
 *
 * Two pages: an index of every series the selected person has, and a detail page per series.
 * The detail page is the reason this section exists at all — it is where the app's own chart
 * (`MeasurementChart`) and range selector (`TimeRangeChips`) render checked archive data.
 * Original readings stay available below. The analytics panel is the window's COMPLETE summary,
 * reduced from every delivered original against the exporter's resolved policy (
 * `~/data/measurementSummary`) — never from drawing points or buckets.
 *
 * The grain rule (binding — routing in `~/data/series`):
 * a window up to `RAW_MAX_DAYS` draws RAW readings; a wider one draws the archive's DAY
 * buckets — mean line plus the bucket's exact min–max band, labelled as aggregated — and the
 * analytics panel is told the grain so it hides every statistic a bucket cannot support.
 * A wide window holding no more than `RAW_PROMOTE_MAX_READINGS` readings is promoted back to
 * raw: buckets only earn their keep on dense data. Only the raw branch loads the readings
 * dataset, and it loads only the shards its window crosses (the exporter records a span per
 * shard), so a decade of CGM stays on disk. A bucketed window off UTC also reads the shards of
 * its two partial edge days, exactly, and nothing else (`EdgeBody`).
 *
 * A SPARSE window (fewer than `SPARSE_READINGS` raw readings; a few day buckets can hold
 * thousands, so a bucketed chart is never sparse) is drawn across the whole selected window
 * rather than shrunk to its points, and the shared panel tiers itself. There is no auto-fit
 * and no "log another" nudge here: every preset already ends on the last reading, and the
 * archive is read-only.
 */
import { MeasurementChart } from "@/components/MeasurementChart";
import {
  buildRegimenLanes,
  type RegimenLane,
  type RegimenSupplement,
} from "@/lib/regimenOverlay";
import { ReadingDocumentLink } from "@/components/ReadingDocumentLink";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { EmptyState } from "@/components/ui/feedback";
import { bucketPlan, bucketReadingCount, SPARSE_READINGS, type BucketEdge, type BucketPoint, type Grain } from "@/lib/rollup";
import { documentName } from "@/lib/documents";
import { drawableBand, effectiveRange, isCumulativeMetric, measurementSeriesKey, type ResolvedBand } from "@/lib/schedule";
import { GLUCOSE_AGP_SLOTS, GlucoseAnalyticsBody } from "@/components/GlucoseAnalyticsView";
import { MetricAnalyticsPanel, UrgentReading } from "@/components/MetricAnalyticsPanel";
import { summaryForDisplay } from "@/lib/measurementSummary";
import { metricDefinition } from "@/lib/units";
import { DEFAULT_RANGE, measurementBucketBounds, measurementFetchBounds, validMeasurementRange, type MeasurementWindow, type TimeRangeSel } from "@/lib/timeRange";
import type { MeasurementDaily } from "@/lib/types";
import { ageInYears } from "@/lib/age";
import { isKnownMinor } from "@/lib/analytics";
import { effectiveTimeZone, formatDate, formatDateTime, isoDateInZone, today } from "@/lib/utils";
import { Button } from "@dossiermd/shared/ui/button";
import { Card } from "@dossiermd/shared/ui/card";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { Activity } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, Navigate, useParams, useSearchParams } from "react-router-dom";
import { PageHeader } from "~/components/PageHeader";
import type { DatasetRows, MeasurementDailyBucket } from "~/data/datasets";
import { useBoot, useDataset, useMeasurementBuckets, useMemberRows, useViewerContext } from "~/data/hooks";
import { archiveMeasurement, archiveMeasurementPolicy } from "~/data/measurement";
import { ensureDataset, rangeDelivered } from "~/data/loader";
import {
  archivePolicies, archiveSummaryState, policyFor, reduceMeasurementSummary, type SummarySeriesKey,
} from "~/data/measurementSummary";
import { useMemberScope } from "~/data/scope";
import {
  archiveGrain,
  bucketsInWindow,
  buildSeries,
  displayUnit,
  EDGE_DAY_MS,
  edgeBuckets,
  seriesDomain,
  seriesExtent,
  seriesTitle,
  seriesWindow,
  summariseSeries,
  summaryReading,
  type SeriesId,
  type SeriesSummary,
  type SeriesWindow,
} from "~/data/series";
import { sectionForRoute } from "~/registry";
import { composeFlags } from "~/shell/flags";
import { useReveal } from "~/shell/reveal";
import { useUnitSystem } from "~/shell/units";

/** The route segment for a series — `other:hydration` needs escaping to survive a path. */
export function metricPath(key: string): string {
  return `/measurements/${encodeURIComponent(key)}`;
}

// --- index ---------------------------------------------------------------------------

export function MeasurementsIndex() {
  const { memberId, member, members } = useMemberScope();
  const [params] = useSearchParams();
  // Day buckets, NOT readings: the tiles need a headline value and an exact count, and a
  // bucket carries both. Loading every reading to print "20 readings" would defeat the whole
  // shard economy on the one page a reader opens first.
  const boot = useBoot();
  const policy = archiveMeasurementPolicy(boot);
  const { rows: buckets, status } = useMeasurementBuckets(memberId);
  const series = useMemo(() => summariseSeries(buckets).map(s => policy.status === "unsupported" ? { ...s, latestValue: null } : s), [buckets, policy.status]);

  // Search results address the app's real route (`/measurements?member=&metric=`); honour it
  // so a result opens the chart rather than the list it came from.
  const wanted = params.get("metric");
  if (wanted) return <Navigate to={metricPath(wanted)} replace />;

  const standard = series.filter((s) => s.metric !== "other");
  const custom = series.filter((s) => s.metric === "other");
  const who = member ? member.display_name : "everyone in this archive";

  return (
    <div className="mx-auto max-w-5xl">
      <PageHeader
        title="Measurements"
        subtitle={`Every series recorded for ${who}, as it stood when this archive was exported.`}
      />
      {policy.status === "unsupported" && (
        <p role="alert" className="mb-4 rounded-lg border border-ochre/40 bg-ochre-tint px-3 py-2 text-sm text-foreground">
          Unsupported measurement registry — calculations unavailable.
        </p>
      )}
      {policy.status === "recomputed" && (
        <p className="mb-4 text-sm text-muted-foreground">Legacy measurements recomputed using unit registry 1.</p>
      )}
      {series.length === 0 ? (
        <EmptyState
          icon={<Activity />}
          title={status === "loading" || status === "idle" ? "Loading readings…" : status === "error" ? "Measurements could not be read" : status === "missing" ? "Measurement data missing from this archive" : "No readings in this archive"}
          description="Measurements logged in the app appear here, one tile per series."
        />
      ) : (
        <div className="space-y-8">
          <SeriesGroup title="Tracked metrics" series={standard} />
          <SeriesGroup title="Custom series" series={custom} />
        </div>
      )}
      {/* Two small per-person logs that live alongside the readings rather than inside any
          one series — an orthostatic test is a burst of heart rates, a check-in is a day's
          context. They belong to the person, so they sit on the person's measurements home
          rather than being repeated under every metric. */}
      <StandTests memberId={memberId} showMember={memberId == null && members.length > 1} />
      <DailyCheckins memberId={memberId} showMember={memberId == null && members.length > 1} />
    </div>
  );
}

function SeriesGroup({ title, series }: { title: string; series: SeriesSummary[] }) {
  useFormatPreferences();
  if (series.length === 0) return null;
  // An id, not the title: `aria-labelledby` is an ID-REFERENCE LIST, so a space in the value
  // would split it into two ids that resolve to nothing and leave the section unnamed.
  const id = `metrics-${title.toLowerCase().replace(/\W+/g, "-")}`;
  return (
    <section aria-labelledby={id}>
      <h2 id={id} className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
        {title}
      </h2>
      <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {series.map((s) => (
          <Card key={JSON.stringify([s.key,s.unit])} className="p-4 transition-colors hover:border-primary/40">
            <Link to={s.metric==="other" ? `${metricPath(s.key)}?unit=${encodeURIComponent(s.unit ?? "")}` : metricPath(s.key)} className="block hover:text-primary">
              <span className="block text-xs uppercase tracking-[0.12em] text-ink-3">
                {s.label}
              </span>
              <span className="mt-1 block font-serif text-2xl font-semibold tabular-nums">
                {summaryReading(s)}
              </span>
              <span className="mt-1 block text-xs text-muted-foreground">
                {/* A paired metric's buckets hold the systolic only — say so rather than let
                    "118 mmHg" read as a whole blood-pressure reading. */}
                {s.paired ? "systolic · " : ""}
                {formatDate(s.latestDay)} · {s.count} reading
                {s.count === 1 ? "" : "s"}
                {s.units.length > 1 ? ` · ${s.units.join(", ")}` : ""}
                {s.excludedUnconvertible > 0 && (
                  <span className="block">Unit needs review — excluded from calculations ({s.excludedUnconvertible})</span>
                )}
              </span>
            </Link>
          </Card>
        ))}
      </div>
    </section>
  );
}

// --- detail --------------------------------------------------------------------------

export function MeasurementDetail() {
  const { metric: raw } = useParams();
  const seriesKey = decodeURIComponent(raw ?? "");
  const { memberId, member } = useMemberScope();
  const boot = useBoot();
  const system = useUnitSystem();
  const [sel, setSel] = useState<TimeRangeSel>(DEFAULT_RANGE);
  const [params,setParams] = useSearchParams();

  const id: SeriesId = useMemo(() => parseSeriesKey(seriesKey), [seriesKey]);
  // The day buckets are the cheap map of the whole series: they give the extent (so a window
  // can be anchored on the last reading rather than on "now"), the units in play, and the
  // points a wide window draws — all without reading a single reading.
  const { rows: buckets, status: bucketStatus } = useMeasurementBuckets(memberId);
  const allMine = useMemo(
    () => buckets.filter((b) => matches(b, id)).sort((a, b) => a.day.localeCompare(b.day)),
    [buckets, id],
  );
  // Custom units are independent scales. Keep each available without averaging across them.
  const customUnits=useMemo(()=>[...new Set([...allMine].reverse().map(b=>(b.unit ?? "").trim()))],[allMine]);
  const requestedUnit=params.get("unit");
  const customUnit=requestedUnit!==null && customUnits.includes(requestedUnit) ? requestedUnit : customUnits[0] ?? "";
  const mine=useMemo(()=>id.metric==="other" ? allMine.filter(b=>(b.unit ?? "").trim()===customUnit) : allMine,[allMine,id.metric,customUnit]);
  const { rows: annotations } = useMemberRows("annotations", memberId);
  const { rows: goals } = useMemberRows("weight_goals", memberId);
  const { rows: supplements } = useMemberRows("supplements", memberId);
  const { rows: intakes } = useMemberRows("supplement_intakes", memberId);
  const { rows: doses } = useMemberRows("doses", memberId);
  const { rows: episodes } = useMemberRows("episodes", memberId);

  const units = useMemo(() => unitsOf(mine), [mine]);
  // Glucose follows the account's country (mg/dL vs mmol/L), not the unit system.
  const unit = id.metric==="other" ? customUnit : displayUnit(id.metric,units,system,boot?.viewer_context?.user.country ?? null);
  const extent = useMemo(() => seriesExtent(mine), [mine]);
  // Buckets carry no observation timestamps. Read only the final UTC day to anchor presets.
  const anchorRange = extent ? {
    start: new Date(extent.lastMs - 86_400_000).toISOString(),
    end: new Date(extent.lastMs).toISOString(),
  } : undefined;
  const finalUtcDay = extent ? new Date(extent.lastMs - 86_400_000).toISOString().slice(0, 10) : null;
  const needsObservationAnchor = finalUtcDay != null && measurementBucketBounds(measurementFetchBounds({ preset: "custom", start: finalUtcDay, end: finalUtcDay })) == null;
  const anchorRead = useDataset("measurements", anchorRange, needsObservationAnchor);
  const anchorComplete = !!anchorRange && rangeDelivered("measurements", anchorRange);
  useEffect(() => {
    if (needsObservationAnchor && anchorRange && !anchorComplete && anchorRead.status === "ready") void ensureDataset("measurements", anchorRange);
  }, [needsObservationAnchor, anchorComplete, anchorRead.status, anchorRange?.start, anchorRange?.end]);
  const observedAtMs = useMemo(() => {
    if (!extent) return null;
    if (!needsObservationAnchor) return extent.lastMs - 1;
    if (!anchorComplete) return null;
    const times = anchorRead.rows.filter(m => (!memberId || m.member_id === memberId) && measurementSeriesKey(m) === id.key
      && (id.metric !== "other" || (m.unit ?? "").trim() === customUnit))
      .map(m => Date.parse(m.measured_at)).filter(at => at >= extent.lastMs - 86_400_000 && at < extent.lastMs);
    return times.length ? times.reduce((latest, at) => Math.max(latest, at)) : null;
  }, [needsObservationAnchor, anchorComplete, anchorRead.rows, extent, memberId, id, customUnit]);
  // A custom range starts on the series' last reading, like the presets: "today" is long after it.
  // Until that reading is loaded, the end of its UTC day stands in: never earlier than the reading.
  const anchorDate = extent ? isoDateInZone(observedAtMs ?? extent.lastMs - 1, effectiveTimeZone() || "UTC") ?? undefined : undefined;
  const validSelection = validMeasurementRange(sel);
  const win = useMemo(() => (extent && validSelection && observedAtMs != null ? seriesWindow(sel, extent, observedAtMs) : null), [extent, sel, validSelection, observedAtMs]);
  const measurementWindow = useMemo(() => {
    if (!extent || !win || observedAtMs == null) return null;
    const resolved = measurementFetchBounds(sel, undefined, observedAtMs);
    // "All" begins at the known archive extent, rather than the live API's sentinel.
    return { ...resolved, start: new Date(win.startMs).toISOString(), startMs: win.startMs };
  }, [extent, win, sel, observedAtMs]);
  // What a sparse chart spans: the selection itself, not clamped to the data. Memoised so the
  // chart's window memo doesn't re-run on every render.
  const domain = useMemo(() => (extent && validSelection && observedAtMs != null ? seriesDomain(sel, extent, observedAtMs) : null), [extent, sel, validSelection, observedAtMs]);
  // The regimen lanes must cover what the chart SHOWS. A sparse window's chart spans `domain`;
  // built over the data's own window instead, one reading at 30D drew a month of axis with a
  // single day of regimen under it. A dense window's chart is its data, as before.
  const laneWin = useMemo(() => {
    if (!win || !domain) return null;
    return bucketReadingCount(bucketsInWindow(mine, win)) < SPARSE_READINGS ? domain : win;
  }, [mine, win, domain]);

  // Regimen overlay. Two deliberate differences from the live app:
  //  * `includePrivate` is TRUE — the archive is the person's own copy of record, and
  //    Regimen.tsx already shows "Keep private" items badged rather than omitting them. A
  //    copy of record that silently dropped someone's contraception would be lying about
  //    their regimen.
  //  * "now" is the archive's export date, never the wall clock: an archive must never draw
  //    a lane running past the day it was written.
  const exportedOn = boot?.manifest.created_at;
  const lanes = useMemo(() => {
    if (!laneWin || !exportedOn) return [];
    return buildRegimenLanes(
      {
        supplements: supplements as RegimenSupplement[],
        intakes: intakes as { supplement_id: string; taken_on: string }[],
        doses: doses as { id: string; kind: string; taken_at: string }[],
        episodes: episodes as {
          id: string;
          started_at: string;
          kind?: string | null;
          notes?: string | null;
        }[],
      },
      { startMs: laneWin.startMs, endMs: laneWin.endMs - 1 }, // its end is the next midnight
      { includePrivate: true, nowMs: Date.parse(exportedOn) },
    );
  }, [supplements, intakes, doses, episodes, laneWin, exportedOn]);

  const label = seriesTitle(id);
  // A band is the policy the EXPORTER resolved for this person's series (the owner's
  // `app` scope), never a local override/default resolution. "Everyone", an older archive or a
  // series without an exported policy draws none.
  const policyKey = useMemo(() => summaryKey(memberId, id, customUnit), [memberId, id, customUnit]);
  const appPolicy = policyKey ? archivePolicyFor(boot, policyKey) : null;
  const band = drawableBand(effectiveRange((appPolicy?.resolved_range ?? null) as ResolvedBand | null, id.metric, unit));
  const notes = annotations
    .filter((a) => a.metric_type === id.metric && (a.custom_metric ?? null) === id.customMetric)
    .map((a) => ({ id: a.id, at: a.at, note: a.note }));

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title={label}
        back={{ to: "/measurements", label: "All measurements" }}
        subtitle={
          member
            ? `${member.display_name} · ${mine.length} day${mine.length === 1 ? "" : "s"} with readings`
            : `${mine.length} day${mine.length === 1 ? "" : "s"} with readings`
        }
      />

      {!extent ? (
        <EmptyState
          icon={<Activity />}
          title={bucketStatus === "loading" || bucketStatus === "idle" ? "Loading complete measurement data…" : bucketStatus === "error" ? "Measurements could not be read" : bucketStatus === "missing" ? "Measurement data missing from this archive" : "No readings for this series"}
          description="This archive lists the series but carries no readings for the selected person."
        />
      ) : (
        <div className="space-y-6">
          {id.metric==="other" && customUnits.length>1 && (
            <div role="group" aria-label="Recorded units" className="flex flex-wrap gap-2">
              {customUnits.map(u=><Button key={u} variant={u===customUnit ? "default" : "outline"} aria-pressed={u===customUnit} onClick={()=>setParams(previous=>{const next=new URLSearchParams(previous);next.set("unit",u);return next;})}>{u || "No unit"}</Button>)}
            </div>
          )}
          <TimeRangeChips value={sel} onChange={setSel} anchor={anchorDate} />
          {win && domain && measurementWindow ? <SeriesBody
            id={id}
            win={win}
            measurementWindow={measurementWindow}
            domain={domain}
            unit={unit}
            buckets={mine}
            memberId={memberId}
            label={label}
            refLow={band.low ?? null}
            refHigh={band.high ?? null}
            ref2Low={band.value2Low ?? null}
            ref2High={band.value2High ?? null}
            target={band.target ?? null}
            refLabel="your range"
            annotations={notes}
            lanes={lanes}
          /> : validSelection ? <p role="status">{anchorRead.status === "error" ? "Couldn’t load readings" : "Loading readings…"}</p> : <EmptyState icon={<Activity />} title="Choose valid measurement dates" description="Enter a start and end date to read this range." />}
        </div>
      )}

      {id.metric === "weight" && <WeightGoal goals={goals} />}
    </div>
  );
}

interface BodyProps {
  id: SeriesId;
  win: SeriesWindow;
  measurementWindow: MeasurementWindow;
  domain: { startMs: number; endMs: number };
  unit: string;
  buckets: MeasurementDailyBucket[];
  memberId: string | null;
  label: string;
  refLow: number | null;
  refHigh: number | null;
  // The diastolic band of a paired metric (BP) — the person's own when they set one.
  ref2Low: number | null;
  ref2High: number | null;
  target: number | null;
  refLabel: string;
  annotations: { id: string; at: string; note: string }[];
  lanes: RegimenLane[];
}

/**
 * The chart + analytics for the chosen window.
 *
 * The branch is a COMPONENT boundary, not an `if` inside one, because only the raw branch may
 * load the readings dataset — mounting the hook only where the data is wanted is what keeps a
 * wide window from pulling every reading it just decided not to draw.
 *
 * The grain is decided HERE, once, and handed to `buildSeries`: the window's own day buckets
 * say how many readings it holds, which is what promotion needs — and the raw branch has no
 * buckets to count, so letting `buildSeries` decide would route a promoted window back to
 * buckets it was never given.
 */
function SeriesBody(props: BodyProps) {
  // An archive bucket is a whole UTC day. A window whose first or last UTC day is partial (any
  // zone off UTC) takes its whole days from the buckets and only those edge days from readings.
  const edges = useMemo(
    () => bucketPlan({ startMs: props.win.startMs, endExclusiveMs: props.win.endMs }, "day").edges,
    [props.win.startMs, props.win.endMs],
  );
  if (archiveGrain(props.win.spanDays, props.id.metric) === "raw") return <RawBody {...props} promoted={false} />;
  if (edges.length) return <EdgeBody {...props} edges={edges} />;
  const grain = archiveGrain(
    props.win.spanDays,
    props.id.metric,
    bucketsInWindow(props.buckets, props.win),
  );
  // Raw only because it holds few readings: the span alone would have drawn buckets.
  const promoted = grain === "raw" && archiveGrain(props.win.spanDays, props.id.metric) !== "raw";
  return grain === "raw" ? (
    <RawBody {...props} promoted={promoted} />
  ) : (
    <BucketBody {...props} />
  );
}

/**
 * A wide window whose first or last UTC day is partial: every whole day from the buckets, the
 * edge days reduced from their own readings shards (`@/lib/rollup` bucketPlan)
 * — never the whole window's readings. Promotion counts the edges too, the same
 * rule web's `useMeasurementSeries` applies to its edge slices.
 */
function EdgeBody(props: BodyProps & { edges: BucketEdge[] }) {
  const boot = useBoot();
  const first = props.edges[0];
  const last = props.edges[props.edges.length - 1];
  // A day's total needs the edge's whole local day, to know which source supplies it.
  const pad = isCumulativeMetric(props.id.metric, props.id.customMetric) ? EDGE_DAY_MS : 0;
  const around = (edge: BucketEdge) => ({ start: new Date(edge.startMs - pad).toISOString(), end: new Date(edge.endMs + pad).toISOString() });
  const head = around(first);
  const tail = around(last);
  const { rows, status } = useDataset("measurements", head);
  useDataset("measurements", tail);
  const complete = rangeDelivered("measurements", head) && rangeDelivered("measurements", tail);
  useEffect(() => {
    if (complete || status !== "ready") return;
    void ensureDataset("measurements", head);
    void ensureDataset("measurements", tail);
  }, [complete, status, head.start, head.end, tail.start, tail.end]);
  const edges = useMemo(
    () => (complete ? edgeBuckets({ id: props.id, readings: rows, edges: props.edges, unit: props.unit, archive: boot, memberId: props.memberId }) : []),
    [complete, rows, props.id, props.edges, props.unit, boot, props.memberId],
  );
  if (!complete) {
    const failed = status === "error" || status === "missing";
    return <EmptyState icon={<Activity />} title={failed ? "Couldn’t load readings" : "Loading readings…"}
      description={failed ? "A part of this archive could not be read. The selected readings are unavailable." : "Reading the selected dates from this archive."} />;
  }
  const grain = archiveGrain(props.win.spanDays, props.id.metric, [...bucketsInWindow(props.buckets, props.win), ...edges]);
  return grain === "raw" ? <RawBody {...props} promoted edges={edges} /> : <BucketBody {...props} edges={edges} />;
}

function RawBody(props: BodyProps & { promoted: boolean; edges?: MeasurementDaily[] }) {
  const boot = useBoot();
  // Only the shards this window crosses (`spans` in the boot index) are injected.
  const range = {
    start: new Date(props.win.startMs).toISOString(),
    end: new Date(props.win.endMs).toISOString(),
  };
  const { rows, status, error } = useDataset("measurements", range);
  const complete = rangeDelivered("measurements", range);
  // A chip change can arrive during a previous range's load. Ask for this range once that
  // load settles, otherwise an undelivered shard would leave this chart waiting forever.
  useEffect(() => {
    if (!complete && status === "ready") void ensureDataset("measurements", range);
  }, [complete, status, range.start, range.end]);
  // Until every shard of THIS window has arrived (still loading, failed, or a chip change that
  // hasn't started its load yet), a PROMOTED window draws the day buckets it was counted from.
  // They are already in memory and are an exact picture of the same readings, where the rows so
  // far would chart "No readings in this range." or part of the window. This is web's
  // `useMeasurementSeries` rule. A window that is raw by span, or a paired metric (its buckets
  // carry no diastolic), has no bucket picture to show. `useDataset` re-renders on every
  // delivery, so this is re-read as each shard lands.
  const fallback = props.promoted && !complete;
  const readings = useMemo(
    () =>
      rows.filter(
        (m) =>
          (props.memberId == null || m.member_id === props.memberId) &&
          measurementSeriesKey(m) === props.id.key &&
          (props.id.metric!=="other" || (m.unit ?? "").trim()===props.unit),
      ),
    [rows, props.memberId, props.id.key,props.id.metric,props.unit],
  );
  // One `Plot` for both pictures, so the chart isn't remounted when the readings land.
  const view = useMemo(
    () =>
      buildSeries({
        id: props.id,
        readings: fallback ? [] : readings,
        buckets: fallback ? props.buckets : [],
        window: props.win,
        unit: props.unit,
        grain: fallback ? "day" : "raw",
        archive: boot,
        complete: fallback ? rangeDelivered("measurements_daily") : complete,
        memberId: props.memberId,
        edges: fallback ? props.edges : undefined,
      }),
    [props.id, readings, props.buckets, props.win, props.unit, props.memberId, fallback, boot, complete, props.edges],
  );
  if (!complete && !fallback) {
    const failed = status === "error" || status === "missing";
    return <EmptyState icon={<Activity />} title={failed ? "Couldn’t load readings" : "Loading readings…"}
      description={failed ? "A part of this archive could not be read. The selected readings are unavailable." : "Reading the selected dates from this archive."} />;
  }
  return <>
    {!complete && (
      <p
        role={status === "error" ? "alert" : "status"}
        className={status === "error"
          ? "mb-3 rounded-lg border border-ochre/40 bg-ochre-tint px-3 py-2 text-sm text-foreground"
          : "mb-3 text-sm text-muted-foreground"}
      >
        {status === "error" ? `Measurements unavailable: ${error}` : "Loading complete measurement window…"}
      </p>
    )}
    <Plot {...props} points={view.points} grain={view.grain} />
    {complete && <OriginalReadings readings={readings.filter(m => Date.parse(m.measured_at) >= props.win.startMs && Date.parse(m.measured_at) < props.win.endMs)} />}
  </>;
}

function BucketBody(props: BodyProps & { edges?: MeasurementDaily[] }) {
  const boot = useBoot();
  const legacy = archiveMeasurementPolicy(boot).schema <= 3;
  const raw = useDataset("measurements", undefined, legacy);
  const [originals, setOriginals] = useState(false);
  const view = useMemo(
    () =>
      buildSeries({
        id: props.id,
        readings: legacy ? raw.rows : [],
        buckets: props.buckets,
        window: props.win,
        unit: props.unit,
        grain: "day",
        archive: boot,
        complete: rangeDelivered(legacy ? "measurements" : "measurements_daily"),
        memberId: props.memberId,
        edges: props.edges,
      }),
    [props.id, props.buckets, props.win, props.unit, props.memberId, boot, legacy, raw.rows, props.edges],
  );
  return <><Plot {...props} points={view.points} grain={view.grain} />
    <Button variant="outline" onClick={() => setOriginals(true)}>View original readings</Button>
    {originals && <RawOriginalReadings {...props} />}
  </>;
}

function RawOriginalReadings(props: BodyProps) {
  const range = { start: new Date(props.win.startMs).toISOString(), end: new Date(props.win.endMs).toISOString() };
  const { rows, status } = useDataset("measurements", range);
  if (!rangeDelivered("measurements", range)) {
    return (
      <p
        role={status === "error" ? "alert" : "status"}
        className={status === "error"
          ? "mt-3 rounded-lg border border-ochre/40 bg-ochre-tint px-3 py-2 text-sm text-foreground"
          : "mt-3 text-sm text-muted-foreground"}
      >
        {status === "error" ? "Original readings unavailable." : "Loading original readings…"}
      </p>
    );
  }
  return <OriginalReadings readings={rows.filter(m => (props.memberId == null || m.member_id === props.memberId) &&
    measurementSeriesKey(m) === props.id.key && Date.parse(m.measured_at) >= props.win.startMs && Date.parse(m.measured_at) < props.win.endMs &&
    (props.id.metric !== "other" || (m.unit ?? "").trim() === props.unit))} />;
}

function OriginalReadings({ readings }: { readings: DatasetRows["measurements"][] }) {
  const boot = useBoot();
  const policy = archiveMeasurementPolicy(boot);
  const excluded = readings.filter(m => archiveMeasurement(m, policy) === null).length;
  // Linked only when this archive carries the document: offline there is nothing to fetch it from.
  const { rows: documents } = useDataset("documents");
  const names = useMemo(() => new Map(documents.map((d) => [d.id, documentName(d)])), [documents]);
  return <section aria-label="Original readings">
    <h2 className="font-semibold">Original readings</h2>
    <p className="mt-1 text-sm text-muted-foreground">{readings.length - excluded} eligible readings · {excluded} excluded from calculations</p>
    <Table><THead><TR><TH>Taken</TH><TH>As entered</TH><TH>Calculation status</TH></TR></THead>
      <TBody>{[...readings].sort((a,b) => b.measured_at.localeCompare(a.measured_at)).map(m => <TR key={m.id}>
        <TD>{formatDateTime(m.measured_at)}</TD><TD>{m.value}{m.value2 == null ? "" : `/${m.value2}`} {m.unit ?? ""}
          {m.document_id && names.has(m.document_id) &&
            <span className="block"><ReadingDocumentLink documentId={m.document_id} name={names.get(m.document_id)!} /></span>}</TD>
        <TD>{archiveMeasurement(m, policy) ? "Included" : "Unit needs review — excluded from calculations"}</TD>
      </TR>)}</TBody>
    </Table>
  </section>;
}

function Plot({
  id,
  win,
  memberId,
  measurementWindow,
  domain,
  unit,
  label,
  refLow,
  refHigh,
  ref2Low,
  ref2High,
  target,
  refLabel,
  annotations,
  lanes,
  points,
  grain,
}: BodyProps & { points: BucketPoint[]; grain: Grain }) {
  const cumulative = isCumulativeMetric(id.metric, id.customMetric);
  const boot = useBoot();
  const policy = archiveMeasurementPolicy(boot);
  return (
    <>
      <Card className="p-4">
        <MeasurementChart
          data={points}
          measurementWindow={grain === "raw" ? measurementWindow : undefined}
          grain={grain}
          cumulative={cumulative}
          // Only a RAW chart may be sparse: a few day buckets can hold thousands
          // of readings, and stretched over the preset they sat after days of empty axis.
          domain={grain === "raw" ? domain : undefined}
          showControls={false}
          refLow={refLow}
          refHigh={refHigh}
          ref2Low={ref2Low}
          ref2High={ref2High}
          target={target}
          refLabel={refLabel}
          annotations={annotations}
          // The viewer's own window end — the newest reading's day, or a custom range's end — so
          // a note written later that day is drawn. Never the export date: a window
          // anchored in March would stretch to a September note.
          annotationsUntil={win.endMs}
          regimenLanes={lanes.length > 0 ? lanes : undefined}
          yLabel={unit ? `${label} (${unit})` : label}
          xLabel="Date"
        />
      </Card>
      <ArchiveSummary id={id} win={win} measurementWindow={measurementWindow} memberId={memberId} unit={unit}
        cumulative={cumulative} unsupported={policy.status === "unsupported"} />
    </>
  );
}

/**
 * The window's COMPLETE summary, reduced here from every delivered original
 * of the series — whatever grain the chart draws (buckets and drawing points are never a summary
 * input) — against the exported `app` policy. Until every shard of the window has arrived it
 * says so; it never shows a partial window as complete or a sparse result for missing data.
 */
function ArchiveSummary({ id, win, measurementWindow, memberId, unit, cumulative, unsupported }: {
  id: SeriesId; win: SeriesWindow; measurementWindow: MeasurementWindow; memberId: string | null; unit: string;
  cumulative: boolean; unsupported: boolean;
}) {
  const boot = useBoot();
  const { member } = useMemberScope();
  const ctx = useViewerContext();
  const { reveal } = useReveal();
  // Age when the archive was written (its readings end there): a child's BMI gets the Growth
  // note, never an adult category. The note links to the archive's own Growth section (it
  // reads the same member scope) when this build has one the exporter could see — as web
  // gates on the `growth` flag; plain text otherwise.
  const ageYears = member ? (ageInYears(member, boot?.manifest.created_at ?? today())?.years ?? null) : null;
  const writtenAt = boot?.manifest.created_at;
  const minor = !!member && isKnownMinor(member, (writtenAt && isoDateInZone(writtenAt, measurementWindow.tz)) || today());
  const growthHref = sectionForRoute("/growth") && composeFlags(ctx, reveal, []).flag("growth") ? "/growth" : null;
  const key = useMemo(() => summaryKey(memberId, id, unit), [memberId, id, unit]);
  const policy = key ? archivePolicyFor(boot, key) : null;
  const range = { start: new Date(win.startMs).toISOString(), end: new Date(win.endMs).toISOString() };
  const wanted = !unsupported && policy !== null;
  const glucose = id.metric === "blood_glucose";
  const { rows, status } = useDataset("measurements", range, wanted);
  const complete = wanted && rangeDelivered("measurements", range);
  useEffect(() => {
    if (wanted && !complete && status === "ready") void ensureDataset("measurements", range);
  }, [wanted, complete, status, range.start, range.end]);
  const state = useMemo(() => {
    if (!complete || !key || !policy) return null;
    return archiveSummaryState(() => reduceMeasurementSummary(rows, {
      scope: { key, window: { startMs: win.startMs, endExclusiveMs: win.endMs, tz: measurementWindow.tz },
        agpSlots: glucose ? GLUCOSE_AGP_SLOTS : undefined },
      policy, generatedAt: boot?.manifest.created_at ?? new Date(win.endMs).toISOString(), complete: true,
      archive: archiveMeasurementPolicy(boot), minor,
    }));
  }, [complete, rows, key, policy, win.startMs, win.endMs, measurementWindow.tz, boot, glucose, minor]);
  const note = (text: string) => <Card className="p-4"><p role="status" className="text-sm text-muted-foreground">{text}</p></Card>;
  if (unsupported) return note("Unsupported measurement registry — calculations unavailable.");
  if (!policy) return note("Summary unavailable — offline measurement policy is not available for this window.");
  if (!state) return note(status === "error" || status === "missing"
    ? "Summary unavailable — a part of this archive could not be read."
    : "Loading the complete measurement window…");
  // Glucose has its own view (time in range, estimated A1c, the daily pattern), as in the app. The
  // app's page says an urgent latest reading elsewhere; the archive has only this card for it.
  if (glucose) {
    const shown = state.status === "ready" ? summaryForDisplay(state.summary, unit) : null;
    return <Card className="space-y-4 p-4">
      <h2 className="font-semibold">Glucose analytics</h2>
      {shown && <UrgentReading s={shown} unit={unit} />}
      <GlucoseAnalyticsBody summaryState={state} displayUnit={unit} />
    </Card>;
  }
  return <Card className="p-4">
    <MetricAnalyticsPanel summaryState={state} displayUnit={id.metric === "other" ? null : unit} metric={id.metric}
      unit={unit} cumulative={cumulative} sparseHint={false} ageYears={ageYears} adultBmiBands={!minor}
      growthHref={growthHref} />
  </Card>;
}

/** The exact series a summary/policy is for: one person, canonical unit (custom: its unit). */
function summaryKey(memberId: string | null, id: SeriesId, customUnit: string): SummarySeriesKey | null {
  if (!memberId) return null;
  const unit = id.metric === "other" ? customUnit : metricDefinition(id.metric)?.canonical_unit ?? null;
  return { memberId, metric: id.metric, customMetric: id.customMetric, unit };
}

function archivePolicyFor(boot: ReturnType<typeof useBoot>, key: SummarySeriesKey) {
  const policies = archivePolicies(boot);
  return policies.status === "ready" ? policyFor(policies.app, key) : null;
}

function WeightGoal({ goals }: { goals: DatasetRows["weight_goals"][] }) {
  useFormatPreferences();
  const goal = goals.find((g) => g.active) ?? goals[0];
  if (!goal) return null;
  const unit = goal.unit ? ` ${goal.unit}` : "";
  return (
    <Card className="mt-6 p-4">
      <h2 className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">Weight goal</h2>
      <p className="mt-2 text-sm">
        Target <span className="font-semibold tabular-nums">{goal.target_value}{unit}</span>
        {goal.start_value != null && (
          <>
            {" "}from <span className="tabular-nums">{goal.start_value}{unit}</span>
          </>
        )}
        {goal.start_date && <> · started {formatDate(goal.start_date)}</>}
        {goal.target_date && <> · by {formatDate(goal.target_date)}</>}
      </p>
      {!goal.active && <p className="mt-1 text-xs text-muted-foreground">No longer active.</p>}
    </Card>
  );
}

// --- the two per-person logs ---------------------------------------------------------

function StandTests({ memberId, showMember }: { memberId: string | null; showMember: boolean }) {
  useFormatPreferences();
  const { rows } = useMemberRows("stand_tests", memberId);
  const { members } = useMemberScope();
  if (rows.length === 0) return null;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "—";
  return (
    <section className="mt-8" aria-labelledby="stand-tests">
      <h2 id="stand-tests" className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
        Stand tests
      </h2>
      <div className="mt-3">
        <Table>
          <THead>
            <TR>
              {showMember && <TH>Person</TH>}
              <TH>Taken</TH>
              <TH align="right">Lying HR</TH>
              <TH>Standing HR</TH>
              <TH>Symptoms</TH>
            </TR>
          </THead>
          <TBody>
            {[...rows]
              .sort((a, b) => b.taken_at.localeCompare(a.taken_at))
              .map((t) => (
                <TR key={t.id}>
                  {showMember && <TD>{name(t.member_id)}</TD>}
                  <TD>{formatDateTime(t.taken_at)}</TD>
                  <TD align="right" className="tabular-nums">
                    {t.supine_hr ?? "—"}
                  </TD>
                  <TD className="tabular-nums">
                    {(t.readings ?? []).map((r) => `${r.minute}m ${r.hr}`).join(" · ") || "—"}
                  </TD>
                  <TD>{(t.symptoms ?? []).join(", ") || "—"}</TD>
                </TR>
              ))}
          </TBody>
        </Table>
      </div>
    </section>
  );
}

function DailyCheckins({ memberId, showMember }: { memberId: string | null; showMember: boolean }) {
  useFormatPreferences();
  const { rows } = useMemberRows("daily_checkins", memberId);
  const { members } = useMemberScope();
  if (rows.length === 0) return null;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "—";
  return (
    <section className="mt-8" aria-labelledby="daily-checkins">
      <h2
        id="daily-checkins"
        className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
      >
        Daily check-ins
      </h2>
      <div className="mt-3">
        <Table>
          <THead>
            <TR>
              {showMember && <TH>Person</TH>}
              <TH>Day</TH>
              <TH align="right">Stress</TH>
              <TH>Noted</TH>
              <TH>Notes</TH>
            </TR>
          </THead>
          <TBody>
            {[...rows]
              .sort((a, b) => b.logged_on.localeCompare(a.logged_on))
              .map((c) => (
                <TR key={c.id}>
                  {showMember && <TD>{name(c.member_id)}</TD>}
                  <TD>{formatDate(c.logged_on)}</TD>
                  <TD align="right" className="tabular-nums">
                    {c.stress ?? "—"}
                  </TD>
                  <TD>
                    {Object.entries(c.toggles ?? {})
                      .filter(([, on]) => on)
                      .map(([key]) => key.replace(/_/g, " "))
                      .join(", ") || "—"}
                  </TD>
                  <TD>{c.notes || "—"}</TD>
                </TR>
              ))}
          </TBody>
        </Table>
      </div>
    </section>
  );
}

// --- helpers -------------------------------------------------------------------------

/** `other:hydration` / `weight` → the series identity the pages work with. */
function parseSeriesKey(key: string): SeriesId {
  if (key.startsWith("other:")) {
    const name = key.slice(6);
    return { key, metric: "other", customMetric: name };
  }
  return { key, metric: key as SeriesId["metric"], customMetric: null };
}

function matches(bucket: MeasurementDailyBucket, id: SeriesId): boolean {
  return measurementSeriesKey(bucket) === id.key;
}

function unitsOf(buckets: MeasurementDailyBucket[]): string[] {
  const out: string[] = [];
  for (let i = buckets.length - 1; i >= 0; i -= 1) {
    const unit = buckets[i].unit;
    if (unit && !out.includes(unit)) out.push(unit);
  }
  return out;
}

