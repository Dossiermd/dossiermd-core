import { useFormatPreferences } from "@/lib/formatPreferences";
import { AdherenceRing } from "@/components/AdherenceRing";
import { MeasurementChart } from "@/components/MeasurementChart";
import { DividedList, ListRow } from "@/components/ui/section";
import { MARKER_LABELS, resultWindowMs, seriesAxisTitle, seriesCaptions, seriesToChartPoints } from "@/lib/hubChart";
import type { TileResult } from "@/lib/hubTypes";
import { HubCopy } from "@/lib/hubs";
import { averageMood, moodInsights, type EntryFactors } from "@/lib/journal";
import { formatLabValue, resultValue } from "@/lib/labs";
import type { Grain } from "@/lib/rollup";
import { REMINDER_EVENT_TYPES } from "@/lib/schedule";
import { fmtDuration, normalizeSleepEntry, sleepDurationMetric, sleepChartData, summarise } from "@/lib/sleep";
import { adherenceOver, regimenDay, rowSchedule } from "@/lib/supplements";
import type { EventType, Measurement, SleepEntry } from "@/lib/types";
import { civilNoonIso, formatClock, formatDate } from "@/lib/utils";

/**
 * Bodies for the glance kinds that reuse the app's existing client twins (sleep,
 * mood, adherence, lab trend, appointments stay client maths over the bounded rows the resolver
 * sends). PURE — rendered in-app, on the share page, in print and in the offline viewer.
 */

type MoodPoint = NonNullable<TileResult["mood_points"]>[number];
type SupplementRow = NonNullable<TileResult["supplements"]>[number];
type IntakeRow = NonNullable<TileResult["intakes"]>[number];
type EventRow = NonNullable<TileResult["events"]>[number];

const DAY_MS = 86_400_000;


function Figure({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border p-3">
      <p className="text-lg font-bold leading-none">{value}</p>
      <p className="mt-1 text-xs text-muted-foreground">{label}</p>
    </div>
  );
}

/** One resolver series drawn by the shared MeasurementChart (chart tiles, lab trends). */
export function SeriesChartBody({ result, memberId, lab = false, numberLocale }: { result: TileResult; memberId: string; lab?: boolean; numberLocale?: string }) {
  const s = result.series?.series[0];
  if (!s?.points.some((p) => p.v != null)) return <p className="py-4 text-sm text-muted-foreground">No data in this window yet.</p>;
  const { startMs, endMs } = resultWindowMs(result);
  const windowDays = Math.max(1, Math.round((endMs - startMs) / DAY_MS));
  const band = result.series?.band ?? null;
  // A lab series has no built-in "typical range": undefined would let MeasurementChart invent one.
  const ref = (v: number | null | undefined) => (v != null ? v : lab ? null : undefined);
  const annotations = (result.series?.markers ?? []).map((m, i) => ({
    id: `m${i}`,
    at: m.at,
    note: m.label ?? MARKER_LABELS[m.kind] ?? m.kind,
  }));
  return (
    <div>
      <MeasurementChart
        data={seriesToChartPoints(s, memberId)}
        grain={s.grain as Grain}
        cumulative={s.cumulative}
        showControls={false}
        discrete={lab}
        formatValueIncludesUnit={false}
        formatAxisTick={s.ref.domain === "lab" ? null : undefined}
        formatValue={s.ref.domain === "lab" ? (v) => formatLabValue(s.ref.key, v, s.unit, numberLocale) : undefined}
        yLabel={seriesAxisTitle([s])}
        seriesLabel={s.label}
        readingCount={s.grain === "raw" && s.total_count != null ? s.total_count : undefined}
        refLow={ref(band?.low)}
        refHigh={ref(band?.high)}
        ref2Low={ref(band?.low2)}
        ref2High={ref(band?.high2)}
        target={band?.target ?? undefined}
        annotations={annotations}
        annotationsUntil={endMs}
        domain={{ startMs, endMs }}
      />
      {seriesCaptions([s], windowDays).map((c) => (
        <p key={c} className="mt-1 text-xs text-muted-foreground">
          {c}
        </p>
      ))}
    </div>
  );
}

export function SleepTileBody({ entries }: { entries: SleepEntry[] }) {
  useFormatPreferences();
  if (entries.length === 0) return <p className="py-4 text-sm text-muted-foreground">No sleep logged in this window.</p>;
  entries = entries.map(normalizeSleepEntry);
  const summary = summarise(entries);
  const metric = sleepDurationMetric(entries);
  const chart = sleepChartData(entries, metric);
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-3 gap-3">
        <Figure label={summary.eligibleNights > 0 ? "Avg asleep time" : "Time in bed — asleep time not recorded"} value={fmtDuration(summary.eligibleNights > 0 ? summary.duration : summary.inBedDuration)} />
        <Figure label="Avg quality" value={summary.quality != null ? `${summary.quality.toFixed(1)} / 5` : "—"} />
        <Figure label="Nights" value={String(summary.nightsLogged)} />
      </div>
      <p className="text-xs text-muted-foreground">{summary.eligibleNights} eligible asleep nights · {summary.inBedNights} timed nights</p>
      {chart.length >= 2 && (
        <MeasurementChart
          data={chart}
          showControls={false}
          yLabel={metric.axisLabel}
          formatValue={(h) => fmtDuration(Math.round(h * 60))}
        />
      )}
    </div>
  );
}

export function MoodTileBody({ points }: { points: MoodPoint[] }) {
  useFormatPreferences();
  const rated = points.filter((p): p is MoodPoint & { mood: number } => typeof p.mood === "number");
  if (rated.length === 0) return <p className="py-4 text-sm text-muted-foreground">No mood ratings in this window.</p>;
  const avg = averageMood(rated.map((p) => p.mood));
  const chart: Measurement[] = [...rated]
    .sort((a, b) => a.entry_date.localeCompare(b.entry_date))
    .map((p) => ({
      id: p.entry_date,
      member_id: "",
      metric_type: "other" as const,
      custom_metric: "Mood",
      unit: null,
      measured_at: civilNoonIso(p.entry_date),
      value: p.mood,
      value2: null,
      notes: null,
      source: "manual" as const,
      source_id: null,
      source_label: null,
    }));
  const annotated: EntryFactors[] = points.map((p) => ({
    mood: p.mood ?? null,
    factors: (p.tags ?? []).map((t) => ({ key: `tag:${t}`, label: t, kind: "tag" as const })),
  }));
  const impacts = moodInsights(annotated).filter((i) => Math.abs(i.delta) >= 0.25);
  const brighter = impacts.filter((i) => i.delta > 0).slice(0, 3);
  const harder = impacts.filter((i) => i.delta < 0).slice(0, 3);
  return (
    <div className="space-y-3">
      <p className="text-sm">
        Average {avg != null ? avg.toFixed(1) : "—"} of 5 · {rated.length} rated {rated.length === 1 ? "day" : "days"}
      </p>
      {chart.length >= 2 && (
        <MeasurementChart data={chart} showControls={false} discrete yDomain={[1, 5]} refLow={null} refHigh={null} yLabel="Mood (1–5)" seriesLabel="Mood" />
      )}
      {brighter.length > 0 && (
        <p className="text-xs text-muted-foreground">Brighter days: {brighter.map((i) => i.label).join(", ")}</p>
      )}
      {harder.length > 0 && (
        <p className="text-xs text-muted-foreground">Harder days: {harder.map((i) => i.label).join(", ")}</p>
      )}
    </div>
  );
}

export function AdherenceTileBody({
  supplements,
  intakes,
  windowStart,
  windowEnd,
  timeZone,
  asOf,
}: {
  supplements: SupplementRow[];
  intakes: IntakeRow[];
  windowStart: string;
  windowEnd: string;
  timeZone: string;
  /** When the doses were read. */
  asOf: Date;
}) {
  // TWIN: Android/iOS HubPanels.HubAdherenceBody; shared by live, print and viewer.
  if (supplements.length === 0) return <p className="py-4 text-sm text-muted-foreground">No schedule to measure against</p>;
  return (
    <ul className="space-y-2">
      {supplements.map((s) => {
        const taken = intakes.filter((i) => i.supplement_id === s.id).map((i) => i.taken_on);
        const schedule = rowSchedule(s, windowEnd);
        const a = adherenceOver(schedule, s, taken, windowStart, windowEnd, regimenDay(schedule, timeZone, asOf));
        return (
          <li key={s.id} className="flex items-center gap-3">
            {a ? (
              <AdherenceRing
                value={a.ratio}
                size={40}
                label={`${s.name}: ${Math.round(a.ratio * 100)}% of the doses expected over ${a.days} ${a.days === 1 ? "day" : "days"} were logged`}
              />
            ) : (
              <span className="w-10 shrink-0" aria-hidden />
            )}
            <div className="min-w-0">
              <p className="truncate text-sm font-medium">{s.name}</p>
              {!a && <p className="text-xs text-muted-foreground">No schedule to measure against</p>}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/** A lab trend: the dated, unit-normalised points come in `series` (exclusions
 *  counted in its caption); `lab_results` carries the server-RESOLVED flags, never re-derived
 *  here. The flagged results are listed under the chart so an abnormal value is named in text,
 *  not only drawn. (In-app a client may keep the self-fetching `LabTrendBox` — see HubRichTile.) */
export function LabTrendTileBody({ result, memberId, numberLocale }: { result: TileResult; memberId: string; numberLocale?: string }) {
  const flagged = (result.lab_results ?? []).filter((r) => r.flag && r.flag !== "normal");
  const numeric = !!result.series?.series[0]?.points.some((p) => p.v != null);
  const rows = result.lab_results ?? [];
  const { startMs, endMs } = resultWindowMs(result);
  const captions = seriesCaptions(result.series?.series ?? [], Math.max(1, Math.round((endMs - startMs) / DAY_MS)));
  const listed = numeric ? flagged : rows;
  return (
    <div className="space-y-2">
      {numeric ? <SeriesChartBody result={result} memberId={memberId} lab numberLocale={numberLocale} /> : (
        <>
          <p className="py-4 text-sm text-muted-foreground">{rows.length || captions.length ? HubCopy.noNumericLabs : HubCopy.noLabs}</p>
          {captions.map((c) => <p key={c} className="mt-1 text-xs text-muted-foreground">{c}</p>)}
        </>
      )}
      {listed.length > 0 && (
        <DividedList>
          {listed.map((r) => (
            <ListRow
              key={r.id}
              title={resultValue(r, numberLocale)}
              subtitle={r.flag ? `Flag: ${r.flag}` : undefined}
            />
          ))}
        </DividedList>
      )}
    </div>
  );
}

export function AppointmentsTileBody({ events }: { events: EventRow[] }) {
  useFormatPreferences();
  const upcoming = events
    .filter((e) => !(REMINDER_EVENT_TYPES as string[]).includes(e.event_type as EventType))
    .sort((a, b) => a.scheduled_for.localeCompare(b.scheduled_for))
    .slice(0, 5);
  if (upcoming.length === 0) return <p className="py-4 text-sm text-muted-foreground">No appointments coming up.</p>;
  return (
    <DividedList>
      {upcoming.map((e) => (
        <ListRow
          key={e.id}
          title={e.title}
          subtitle={[formatDate(e.scheduled_for), e.scheduled_time ? formatClock(e.scheduled_time) : null].filter(Boolean).join(" · ")}
        />
      ))}
    </DividedList>
  );
}

export function NoteTileBody({ text }: { text: string }) {
  return <p className="whitespace-pre-wrap text-sm">{text}</p>;
}
