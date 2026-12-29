import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Sleep — every night in the archive, summarised the way the app summarises it.
 *
 * All of the maths is the app's, imported (`@/lib/sleep`): `summarise`, `sleepSchedule`,
 * `sleepChartData`, `fmtDuration`/`fmtClock`, and `holisticSleepQuality` — so a night reads
 * the same offline as it did online. The nightly hypnogram is web's own `Hypnogram`
 * component, unmodified.
 *
 * The window chips are the app's own (`SLEEP_PERIODS`), and they select what they do there: the
 * nights inside the last N CALENDAR days. What differs is where those days are counted FROM —
 * `sleepWindow` takes the anchor day, and the viewer passes the archive's most recent night
 * instead of today, so "the last 7 nights" of a two-year-old export is its last seven nights,
 * not seven empty rows.
 *
 * **Overnight sensors are loaded per night, never up front.** `holisticSleepQuality` needs
 * the heart-rate/SpO2 readings taken DURING one night; those are readings, and reading a
 * decade of them to render a list would defeat the shard economy. So the sensor read lives in
 * its own component, mounted only when a reader opens a night, and it loads only the shards
 * that night's window crosses.
 */
import { Hypnogram, type SleepStageSeg } from "@/components/Hypnogram";
import { StatCard } from "@/components/StatCard";
import { MeasurementChart } from "@/components/MeasurementChart";
import { buildRegimenLanes, type RegimenSupplement } from "@/lib/regimenOverlay";
import {
  fmtClock, normalizeSleepEntry, sleepDurationMetric, sleepDurationText, sleepDurationLabel, timedEfficiency, inBedMinutes,
  fmtDuration, sleepLegacyDurationText,
  holisticSleepQuality,
  nightWindow,
  samplesInWindow,
  sleepChartData,
  sleepSchedule,
  sleepSourceLabel,
  SLEEP_METRICS,
  SLEEP_PERIODS,
  sortSleepDesc,
  sleepWindow,
  summarise,
  type SleepMetric,
} from "@/lib/sleep";
import type { SleepEntry } from "@/lib/types";
import { formatClock, formatDate, formatTime } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Segmented } from "@dossiermd/shared/ui/section";
import { Table, TBody, TD, TH, THead, TR } from "@dossiermd/shared/ui/table";
import { Moon } from "lucide-react";
import { useMemo, useState } from "react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import { useBoot, useDataset, useMemberRows } from "~/data/hooks";
import { rangeDelivered } from "~/data/loader";
import { archiveMeasurement, archiveMeasurementPolicy } from "~/data/measurement";
import { useMemberScope } from "~/data/scope";

export function Sleep() {
  const formatContext = useFormatPreferences();
  const { memberId, members } = useMemberScope();
  const { rows, status } = useMemberRows("sleep_entries", memberId);
  const [window, setWindow] = useState(30);
  const [metricKey, setMetricKey] = useState(SLEEP_METRICS[0].key);
  const [openNight, setOpenNight] = useState<string | null>(null);

  const sorted = useMemo(() => sortSleepDesc(rows.map(normalizeSleepEntry)), [rows]);
  // Anchored on the newest night in the archive, not on today — see the note at the top.
  const nights = useMemo(
    () => (sorted.length ? sleepWindow(sorted, window, sorted[0].night_of) : sorted),
    [sorted, window],
  );
  const summary = useMemo(() => summarise(nights), [nights]);
  const schedule = useMemo(() => sleepSchedule(nights), [nights, formatContext]);
  const metric = metricKey === "duration" ? sleepDurationMetric(nights) : SLEEP_METRICS.find((m) => m.key === metricKey) ?? SLEEP_METRICS[0];
  const chart = useMemo(() => sleepChartData(nights, metric), [nights, metric, formatContext]);

  // Regimen overlay over the nights on screen. The window comes from the plotted points
  // (this chart is uncontrolled), "now" is the archive's export date, and private items are
  // shown — see the note in sections/Measurements.tsx for why the viewer diverges there.
  const { rows: supplements } = useMemberRows("supplements", memberId);
  const { rows: intakes } = useMemberRows("supplement_intakes", memberId);
  const { rows: doses } = useMemberRows("doses", memberId);
  const { rows: episodes } = useMemberRows("episodes", memberId);
  const exportedOn = useBoot()?.manifest.created_at;
  const lanes = useMemo(() => {
    const stamps = chart.map((p) => Date.parse(p.measured_at)).filter((n) => !Number.isNaN(n));
    if (stamps.length === 0 || !exportedOn) return [];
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
      { startMs: Math.min(...stamps), endMs: Math.max(...stamps) },
      { includePrivate: true, nowMs: Date.parse(exportedOn) },
    );
  }, [chart, supplements, intakes, doses, episodes, exportedOn]);

  const showMember = memberId == null && members.length > 1;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Sleep"
        subtitle="Every night this archive carries, newest first. Open one for its stages and overnight sensors."
      />
      {rows.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<Moon />}
          loading="Loading nights…"
          title="No sleep in this archive"
          description="Nights logged in the app appear here with duration, quality and their trend."
        />
      ) : (
        <div className="space-y-6">
          <Segmented
            options={SLEEP_PERIODS.map((p) => ({ value: String(p.key), label: p.label }))}
            value={String(window)}
            onChange={(value) => setWindow(Number(value))}
          />

          <section aria-labelledby="sleep-summary">
            <h2 id="sleep-summary" className="sr-only">
              Averages over the chosen window
            </h2>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
              <StatCard label="Nights" value={String(summary.nightsLogged)} />
              <StatCard label={summary.eligibleNights > 0 ? "Avg asleep time" : "Time in bed — asleep time not recorded"} value={fmtDuration(summary.eligibleNights > 0 ? summary.duration : summary.inBedDuration)} />
              <p>{summary.eligibleNights} eligible asleep nights · {summary.inBedNights} timed nights</p>
              <StatCard
                label="Quality"
                value={summary.quality != null ? `${summary.quality.toFixed(1)}/5` : "—"}
              />
              <StatCard label="Time to fall asleep" value={fmtDuration(summary.latency)} />
              <StatCard
                label="Awakenings"
                value={summary.awakenings != null ? summary.awakenings.toFixed(1) : "—"}
              />
              <StatCard
                label="Times up to pee"
                value={summary.nocturia != null ? summary.nocturia.toFixed(1) : "—"}
              />
            </div>
          </section>

          <section aria-labelledby="sleep-trend">
            <h2
              id="sleep-trend"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Trend
            </h2>
            <div className="mt-3">
              <Segmented
                size="sm"
                options={SLEEP_METRICS.map((m) => ({ value: m.key, label: m.label }))}
                value={metric.key}
                onChange={(value) => setMetricKey(value as SleepMetric["key"])}
              />
            </div>
            <Card className="mt-3 p-4">
              {chart.length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  No night in this window recorded {metric.label.toLowerCase()}.
                </p>
              ) : (
                <MeasurementChart
        spokenTrend
                  data={chart}
                  showControls={false}
                  refLow={null}
                  refHigh={null}
                  yLabel={metric.axisLabel}
                  xLabel="Night"
                  regimenLanes={lanes.length > 0 ? lanes : undefined}
                />
              )}
            </Card>
          </section>

          {schedule && (
            <section aria-labelledby="sleep-schedule">
              <h2
                id="sleep-schedule"
                className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
              >
                Schedule
              </h2>
              <Card className="mt-3 p-4">
                <p className="text-sm">
                  Usually in bed around{" "}
                  <span className="font-semibold tabular-nums">{formatClock(fmtClock(schedule.bedtime))}</span>{" "}
                  and awake around{" "}
                  <span className="font-semibold tabular-nums">{formatClock(fmtClock(schedule.wake))}</span> —{" "}
                  {schedule.consistency.toLowerCase()}, over {schedule.count} timed night
                  {schedule.count === 1 ? "" : "s"}.
                </p>
              </Card>
            </section>
          )}

          <section aria-labelledby="sleep-nights">
            <h2
              id="sleep-nights"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Nights
            </h2>
            <div className="mt-3">
              <Table>
                <THead>
                  <TR>
                    {showMember && <TH>Person</TH>}
                    <TH>Night of</TH>
                    <TH align="right">Duration</TH>
                    <TH align="right">Quality</TH>
                    <TH align="right">Awakenings</TH>
                    <TH>Source</TH>
                  </TR>
                </THead>
                <TBody>
                  {nights.map((night) => (
                    <TR key={night.id}>
                      {showMember && <TD>{name(night.member_id)}</TD>}
                      <TD>
                        <button
                          type="button"
                          aria-expanded={openNight === night.id}
                          onClick={() =>
                            setOpenNight((current) => (current === night.id ? null : night.id))
                          }
                          className="font-medium text-foreground underline-offset-2 hover:text-primary hover:underline"
                        >
                          {formatDate(night.night_of)}
                        </button>
                      </TD>
                      <TD align="right" className="tabular-nums">
                        {sleepDurationText(night)}
                      </TD>
                      <TD align="right" className="tabular-nums">
                        {night.quality != null ? `${night.quality}/5` : "—"}
                      </TD>
                      <TD align="right" className="tabular-nums">
                        {night.awakenings ?? "—"}
                      </TD>
                      <TD>{sleepSourceLabel(night) ?? "—"}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </div>
          </section>

          {openNight && <NightDetail night={nights.find((n) => n.id === openNight)} />}
        </div>
      )}
    </div>
  );
}

/** Only a night a wearable recorded is scored against overnight sensors — the live app's gate,
 *  so a night typed in with clock times can never read as a sensor score. */
function isSensorNight(night: SleepEntry): boolean {
  return night.source === "device" || night.source === "health_app";
}

/**
 * One night, opened: its journal, its stage hypnogram, and — where the archive holds
 * overnight readings — the app's composite sensor read of it.
 *
 * A COMPONENT, not a branch, because only this component may load readings: mounting the
 * hook where the data is wanted is what stops the nights table from pulling a decade of
 * heart-rate readings off disk.
 */
function NightDetail({ night }: { night: SleepEntry | undefined }) {
  useFormatPreferences();
  const win = night ? nightWindow(night) : null;
  if (!night) return null;
  return (
    <Card className="p-4">
      <h2 className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
        {formatDate(night.night_of)}
      </h2>
      {night.sleep_start && night.sleep_end && <p>In bed {formatTime(night.sleep_start)}–{formatTime(night.sleep_end)}</p>}
      {sleepDurationLabel(night) == null && <p>Time asleep isn't known from bed and wake times alone.</p>}
      {timedEfficiency(night) == null ? <p>Sleep efficiency unavailable — awake time wasn't measured.</p> :
        <p>{Number(timedEfficiency(night)!.toFixed(1))}% sleep efficiency</p>}
      {sleepDurationLabel(night) && night.duration_min != null && inBedMinutes(night) != null && night.duration_min > inBedMinutes(night)! &&
        <p>Recorded asleep time exceeds time in bed — excluded from calculations.</p>}
      {night.legacy_duration_min != null && <p>{sleepLegacyDurationText(night.legacy_duration_min)}</p>}
      {night.journal && <p className="mt-2 whitespace-pre-wrap text-sm">{night.journal}</p>}
      {night.stages && night.stages.length > 0 ? (
        <div className="mt-3">
          <Hypnogram stages={night.stages as SleepStageSeg[]} />
        </div>
      ) : (
        <p className="mt-2 text-sm text-muted-foreground">
          This night carries no sleep-stage detail — stages come from a wearable import.
        </p>
      )}
      {win && isSensorNight(night) ? (
        <OvernightSensors night={night} win={win} />
      ) : win ? (
        <p className="mt-2 text-sm text-muted-foreground">
          It was logged by hand rather than recorded by a wearable, so its times are a note of
          when the night ran, not a window scored against overnight sensors.
        </p>
      ) : (
        <p className="mt-2 text-sm text-muted-foreground">
          It was logged without a bedtime and wake time, so there is no window to read
          overnight sensors over.
        </p>
      )}
    </Card>
  );
}

function OvernightSensors({
  night,
  win,
}: {
  night: SleepEntry;
  win: { start: number; end: number };
}) {
  // Only the shards this night crosses (`spans` in the boot index) are injected.
  const boot = useBoot();
  const range = {
    start: new Date(win.start).toISOString(),
    end: new Date(win.end).toISOString(),
  };
  const { rows, status } = useDataset("measurements", range);
  const complete = rangeDelivered("measurements", range);
  const { quality, respiratory, excluded } = useMemo(() => {
    const policy = archiveMeasurementPolicy(boot);
    const originals = rows.filter(m => m.member_id === night.member_id &&
      ["heart_rate", "oxygen_saturation", "respiratory_rate"].includes(m.metric_type) &&
      Date.parse(m.measured_at) >= win.start && Date.parse(m.measured_at) <= win.end);
    const mine = originals.flatMap(m => {
      const checked = archiveMeasurement(m, policy);
      return checked ? [checked] : [];
    });
    const hr = samplesInWindow(
      mine.filter((m) => m.metric_type === "heart_rate"),
      win,
    );
    const spo2 = samplesInWindow(
      mine.filter((m) => m.metric_type === "oxygen_saturation"),
      win,
    );
    const respiration = samplesInWindow(mine.filter(m => m.metric_type === "respiratory_rate"), win);
    const rejectedCorroboration = originals.some(m => m.metric_type === "heart_rate" || m.metric_type === "oxygen_saturation") && hr.length + spo2.length === 0;
    return { quality: complete && !rejectedCorroboration ? holisticSleepQuality(night, hr, spo2) : null,
      respiratory: complete && respiration.length ? respiration.reduce((n,m) => n+m.value,0) / respiration.length : null,
      excluded: originals.length - mine.length };
  }, [rows, night, win, boot, complete]);

  if (!complete) return <p className="mt-2 text-sm text-muted-foreground">Corroboration unavailable — {status === "error" ? "sensor data could not be read." : "loading complete sensor window…"}</p>;

  if (!quality) {
    return (
      <div className="mt-2 text-sm text-muted-foreground">
        {excluded > 0 && <p>Corroboration unavailable. {excluded} reading{excluded === 1 ? "" : "s"} excluded from calculations.</p>}
        {respiratory !== null && <p>Respiratory rate: {Math.round(respiratory * 10) / 10} /min</p>}
        <p>
        No heart-rate or oxygen readings fall inside this night, so there is nothing to
        corroborate the recorded quality with.
        </p>
      </div>
    );
  }
  return (
    <div className="mt-3">
      {respiratory !== null && <p className="text-sm">Respiratory rate: {Math.round(respiratory * 10) / 10} /min</p>}
      {excluded > 0 && <p className="text-sm text-muted-foreground">{excluded} reading{excluded === 1 ? "" : "s"} excluded from calculations.</p>}
      <p className="text-sm">
        <span className="font-semibold tabular-nums">{quality.score}/100</span> ·{" "}
        {quality.headline}
      </p>
      {quality.contributors.length > 0 && (
        <ul className="mt-2 list-inside list-disc text-sm text-muted-foreground">
          {quality.contributors.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
      {quality.partial && (
        <p className="mt-2 text-xs text-ink-3">
          {Math.round(quality.coverage * 100)}% of the overnight sensor set was recorded, so the
          score is an indication from that one signal rather than a composite.
        </p>
      )}
      <p className="mt-2 text-xs text-ink-3">
        From {quality.sensors.join(" · ")} during the night. A wellness estimate, not a
        diagnosis.
      </p>
      {quality.concern && (
        <p className="mt-1.5 text-xs font-medium text-clay">
          Blood-oxygen dipped below 90% for part of the night — worth mentioning to your doctor.
        </p>
      )}
    </div>
  );
}
