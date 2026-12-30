import type { Schemas } from "@/lib/schema";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlarmClock, BedDouble, ChevronDown, Moon, Pencil, Sun, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState, useId, useRef } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { AddSleepDialog } from "@/components/AddSleepDialog";
import { Hypnogram } from "@/components/Hypnogram";
import { WriteGate } from "@/components/WriteGate";
import { MeasurementChart } from "@/components/MeasurementChart";
import { RegimenOverlayChips } from "@/components/RegimenOverlayChips";
import { useRegimenOverlayControl } from "@/lib/useRegimenOverlay";
import { NightDetailDialog } from "@/components/NightDetailDialog";
import { PageHeader } from "@/components/PageHeader";
import { PageVerdict, type VerdictTone } from "@/components/PageVerdict";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Disclosure } from "@/components/ui/disclosure";
import {
  BlurredPreview,
  EmptyState,
  LoadingScreen,
  PageSkeleton,
  Spinner,
} from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { SectionCard, SectionLabel, Segmented } from "@/components/ui/section";
import { measurementForComputation } from "@/lib/units";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { eventTimeLabel, eventTimezone } from "@/lib/eventActions";
import { useDoIntent } from "@/lib/intent";
import { useMemberRoute } from "@/lib/memberRoute";
import {
  avgMetric, normalizeSleepEntry, sleepDurationMetric, sleepDurationText,
  bedtimeSdMinutes,
  fmtDuration,
  type HolisticSleepQuality,
  holisticSleepQuality,
  nightWindow,
  samplesInWindow,
  SLEEP_METRICS,
  sleepTargetMin,
  sleepChartData,
  sleepDebt,
  type SleepSchedule,
  sleepSchedule,
  sleepSourceLabel,
  sortSleepDesc,
  type SleepSummary,
  summarise,
  type SleepMetricKey,
} from "@/lib/sleep";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { TurnOnReminder } from "@/components/TurnOnReminder";
import {
  DEFAULT_RANGE,
  dayInRange,
  rangeDays,
  rangeFetchBounds,
  type TimeRangeSel,
} from "@/lib/timeRange";
import type { SleepEntry } from "@/lib/types";
import { cn, formatClockMinutes, formatDate, today } from "@/lib/utils";
import { addDays, startOfWeek } from "@/lib/workouts";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

// How many journal entries to reveal per "Load more".
const JOURNAL_PAGE = 20;

// Format an ISO week-start (Monday) as "Jul 22 – Jul 28" — the readable header
// for a week group in the nightly journal. Uses Mon..Sun weeks to match
// startOfWeek() from workouts.ts (the ISO-week convention).
function fmtWeekRange(weekStartIso: string): string {
  const end = addDays(weekStartIso, 6);
  const start = new Date(`${weekStartIso}T00:00:00`);
  const endD = new Date(`${end}T00:00:00`);
  const sameMonth = start.getMonth() === endD.getMonth();
  const startLabel = formatDate(weekStartIso, { month: "short", day: "numeric" });
  const endLabel = sameMonth
    ? formatDate(end, { day: "numeric" })
    : formatDate(end, { month: "short", day: "numeric" });
  return `${startLabel} – ${endLabel}`;
}

// ── The page verdict ──────────────────────────────────────────────────────────────────────────
// This page already computes everything a conclusion needs — average duration, quality, latency,
// awakenings, and a bedtime-consistency label — and then leaves them lying about as tiles for the
// reader to interpret. The rules below turn that into ONE sentence at the top of the page.
//
// They live HERE, not in lib/sleep.ts, on purpose: lib/sleep.ts is a binding cross-platform twin
// with Android's ui/SleepScreen.kt, and growing it a helper without the Kotlin side would break the
// parity rule. If/when Android and iOS adopt the same band, this ladder is what moves into the twin.

/** Fewest logged nights in the window we'll read a pattern from. A verdict off two nights is noise
 *  dressed as a finding; a working week is the smallest span where one bad night doesn't own the
 *  average. Below this the band says so, in `neutral`, rather than asserting anything. */
const MIN_VERDICT_NIGHTS = 5;

// The healthy adult band is 7–9 hours. We only escalate to `attention` below 6h (a real shortfall,
// not a rounding error), treat 6–7h as a `watch`, and only call long sleep out past 9h30 so a
// naturally long sleeper isn't nagged for being half an hour over.
const SHORT_MIN = 6 * 60;
const SLIGHTLY_SHORT_MIN = 7 * 60;
const LONG_MIN = 9.5 * 60;
/** Self-reported quality is a 1–5 scale; under the 2.5 midpoint the person is telling you it isn't
 *  working, which outranks a merely unremarkable duration. */
const POOR_QUALITY = 2.5;
/** Sleep research treats >30 minutes to fall asleep as the notable sleep-onset threshold. */
const SLOW_LATENCY_MIN = 30;
/** Waking twice or more a night is where fragmentation, not length, is the story. */
const RESTLESS_AWAKENINGS = 2;

interface SleepVerdictResult {
  tone: VerdictTone;
  headline: string;
  detail?: string;
}

/**
 * The single most important finding across the selected window, as a sentence.
 *
 * Deliberately a LADDER, not a summary: it returns the first rule that fires and stops, so the
 * band states one thing rather than concatenating six averages. Order is worst-first — an
 * out-of-band sleep length outranks a symptom, a symptom (restlessness, slow onset) outranks a
 * mild shortfall, and the schedule is only the headline when nothing louder is.
 *
 * The headline always carries the finding in WORDS; `tone` only reinforces it (PageVerdict's rule),
 * so the verdict survives greyscale and a screen reader.
 */
function sleepVerdict(
  summary: SleepSummary,
  schedule: SleepSchedule | null,
  outsideWindow: number,
): SleepVerdictResult {
  const { duration, quality, latency, awakenings, nightsLogged } = summary;
  const nights = `${summary.eligibleNights} eligible asleep nights · ${nightsLogged} logged nights`;
  const dur = fmtDuration(duration);
  const across = duration != null ? `Averaging ${dur} across ${nights}.` : `Across ${nights}.`;
  const scheduleDetail = schedule
    ? `Bedtime averages ${formatClockMinutes(schedule.bedtime)} and wake ${formatClockMinutes(schedule.wake)} over ` +
      `${schedule.count} timed nights — ${schedule.consistency.toLowerCase()}.`
    : undefined;

  // Too little to conclude anything. "Not enough data" is a real verdict and must not be dressed
  // up as good news, so it stays `neutral`.
  if (nightsLogged === 0) {
    return {
      tone: "neutral",
      headline: "No nights logged in this window.",
      detail:
        outsideWindow > 0
          ? `${outsideWindow} night${outsideWindow === 1 ? "" : "s"} sit outside this range.`
          : undefined,
    };
  }
  if (nightsLogged < MIN_VERDICT_NIGHTS) {
    return {
      tone: "neutral",
      headline: "Not enough nights logged yet to see a pattern.",
      detail: `${nights} in this window — around a week's worth is where a trend becomes readable.`,
    };
  }

  // Quick-logged nights carry no duration, so the self-rating is all there is to go on.
  if (duration == null) {
    if (quality == null) {
      return {
        tone: "neutral",
        headline: "Nights are logged, but none carries an asleep total or a rating yet.",
        detail: `${nights} in this window.`,
      };
    }
    const rating = `${quality.toFixed(1)} out of 5`;
    const noDurations = `Across ${nights}, none of which recorded an asleep total.`;
    if (quality < POOR_QUALITY)
      return { tone: "attention", headline: `Rough nights — you're rating them ${rating}.`, detail: noDurations };
    if (quality >= 4)
      return { tone: "good", headline: `Good nights — you're rating them ${rating}.`, detail: noDurations };
    return { tone: "neutral", headline: `Middling nights — you're rating them ${rating}.`, detail: noDurations };
  }

  if (summary.eligibleNights >= MIN_VERDICT_NIGHTS && duration < SHORT_MIN) {
    return {
      tone: "attention",
      headline: `Short nights — averaging ${dur} a night.`,
      detail: `Under the 7–9 hours most adults need, across ${nights}.`,
    };
  }
  if (quality != null && quality < POOR_QUALITY) {
    return {
      tone: "attention",
      headline: `Rough nights — you're rating them ${quality.toFixed(1)} out of 5.`,
      detail: across,
    };
  }
  if (awakenings != null && awakenings >= RESTLESS_AWAKENINGS) {
    return {
      tone: "watch",
      headline: `Restless — waking ${awakenings.toFixed(1)} times a night.`,
      detail: across,
    };
  }
  if (latency != null && latency >= SLOW_LATENCY_MIN) {
    return {
      tone: "watch",
      headline: `Slow to drop off — ${Math.round(latency)} minutes to fall asleep.`,
      detail: across,
    };
  }
  if (summary.eligibleNights < MIN_VERDICT_NIGHTS) return { tone: "neutral", headline: "Not enough asleep totals recorded yet to see a pattern.", detail: across };

  if (duration < SLIGHTLY_SHORT_MIN) {
    return {
      tone: "watch",
      headline: `A little short — averaging ${dur} a night.`,
      detail: `Just under the 7–9 hours most adults need, across ${nights}.`,
    };
  }
  if (duration > LONG_MIN) {
    return {
      tone: "watch",
      headline: `Long nights — averaging ${dur} a night.`,
      detail: `Above the 7–9 hours most adults need, across ${nights}.`,
    };
  }
  if (schedule?.consistency === "Variable") {
    return {
      tone: "watch",
      headline: "Irregular bedtimes — your sleep window moves around night to night.",
      detail: scheduleDetail,
    };
  }
  if (schedule) {
    return { tone: "good", headline: `Consistent sleeper — ${dur} a night.`, detail: scheduleDetail };
  }
  return {
    tone: "good",
    headline: `Healthy sleep length — ${dur} a night.`,
    detail:
      quality != null
        ? `Quality is averaging ${quality.toFixed(1)} out of 5 across ${nights}.`
        : `Across ${nights}.`,
  };
}

/** The band's small-caps window label, mirroring whichever range chip is active. */
function sleepWindowLabel(range: TimeRangeSel): string {
  if (range.preset === "custom") {
    return range.start && range.end
      ? `${formatDate(range.start, { month: "short", day: "numeric" })} – ${formatDate(range.end, {
          month: "short",
          day: "numeric",
        })}`
      : "Custom range";
  }
  if (range.preset === "all") return "All time";
  if (range.preset === "1y") return "Last 12 months";
  const days = rangeDays(range);
  return days != null ? `Last ${days} nights` : "Selected range";
}

/** A summary stat tile — serif number over a small label, in a paper card. */
function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <SectionCard>
      <p className="font-serif text-[24px] font-semibold leading-none tabular-nums">{value}</p>
      <p className="mt-1.5 text-[11.5px] font-medium text-muted-foreground">{label}</p>
      {hint && <p className="mt-0.5 text-[10.5px] text-ink-3">{hint}</p>}
    </SectionCard>
  );
}

export function SleepPage() {
  const formatContext = useFormatPreferences();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const qc = useQueryClient();
  const familyId = activeUnit?.id;
  const [range, setRange] = useState<TimeRangeSel>(DEFAULT_RANGE);
  const [trendMetric, setTrendMetric] = useState<SleepMetricKey>("duration");
  const [visibleCount, setVisibleCount] = useState(JOURNAL_PAGE);

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });

  // Default to the ?member= person, else the signed-in user's own person.
  const selfId =
    members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/sleep", selfId });

  // Fetch just the selected window's nights (so 1Y/All actually reach past the endpoint's
  // default recent window instead of the page filtering a truncated set client-side).
  const sleepWin = rangeFetchBounds(range);
  const sleep = useQuery({
    queryKey: ["sleep", familyId, activeMember, range.preset, range.start, range.end],
    queryFn: () =>
      api.listSleep(familyId!, activeMember, { start: sleepWin.start, end: sleepWin.end }),
    enabled: !!familyId && !!activeMember,
  });

  // Deleting a night destroys its encrypted journal text, which exists nowhere else — and
  // because editing used to be impossible, delete-and-retype WAS the edit workflow, so this
  // button gets pressed often. Confirm first (Android and iOS always did), and keep the
  // removed night in hand so the toast can put it back.
  const [pendingDelete, setPendingDelete] = useState<SleepEntry | null>(null);
  /** The night being read (row tap) and the night being corrected (pencil, or Edit from the
   *  detail view). Both live on the page so a list of 20 rows mounts one dialog, not 20. */
  const [openNight, setOpenNight] = useState<SleepEntry | null>(null);
  const [editEntry, setEditEntry] = useState<SleepEntry | null>(null);

  const [restores, setRestores] = useState<SleepEntry[]>([]);
  const restoreOwner = String(sessionEpoch()) + "|" + useAuth().user?.id + "|" + familyId;
  const currentRestoreOwner = useRef(restoreOwner); currentRestoreOwner.current = restoreOwner;
  useEffect(() => { setRestores([]); }, [restoreOwner]);
  const restore = (entry: SleepEntry) => {
    if (currentRestoreOwner.current === restoreOwner) setRestores((rows) => rows.some((r) => r.id === entry.id) ? rows : [...rows, entry]);
  };

  const del = useMutation({
    mutationFn: (entry: SleepEntry) => api.deleteSleep(familyId!, entry.id),
    onSuccess: (_res, entry) => {
      qc.invalidateQueries({ queryKey: ["sleep", familyId, activeMember] });
      setPendingDelete(null);
      toast.success("Entry removed", entry.legacy_duration_min != null ? undefined : {
        action: { label: "Undo", onClick: () => restore(entry) },
      });
    },
    onError: () => toast.error("Could not remove."),
  });

  const entries = useMemo(() => sortSleepDesc((sleep.data ?? []).map(normalizeSleepEntry)), [sleep.data]);

  // The fetch is windowed, so an empty result means "nothing in THIS window" — which is not
  // the same as "you've never logged a night". Without telling them apart, picking 7D after a
  // quiet week showed a long-time user the first-run onboarding prompt *and* hid the window
  // selector they'd need to widen it. One cheap all-time probe, only when the window is empty.
  const everLogged = useQuery({
    queryKey: ["sleep-ever", familyId, activeMember],
    queryFn: () => api.listSleep(familyId!, activeMember, { limit: 1 }),
    enabled: !!familyId && !!activeMember && entries.length === 0,
  });
  const isFirstRun = entries.length === 0 && (everLogged.data?.length ?? 0) === 0;

  // Reset the journal pagination when switching person.
  useEffect(() => setVisibleCount(JOURNAL_PAGE), [activeMember]);

  // Filter to the selected range by each night's date (night_of), all clients consistent.
  const windowEntries = useMemo(
    () => entries.filter((e) => dayInRange(e.night_of, range)),
    [entries, range, formatContext],
  );
  const summary = useMemo(() => summarise(windowEntries), [windowEntries]);
  const schedule = useMemo(() => sleepSchedule(windowEntries), [windowEntries]);
  const bedtimeSd = useMemo(() => bedtimeSdMinutes(windowEntries), [windowEntries]);
  // The charted person's own nightly target (else 8 h), so debt is measured against theirs.
  const targetMin = sleepTargetMin(members.data?.find((m) => m.id === activeMember));
  const debt = useMemo(() => sleepDebt(windowEntries, targetMin), [windowEntries, targetMin]);

  // The headline finding, recomputed whenever the window selector moves.
  const verdict = useMemo(
    () => sleepVerdict(summary, schedule, entries.length - windowEntries.length),
    [summary, schedule, entries.length, windowEntries.length, formatContext],
  );
  // The band carries the three figures the verdict is built from (so they're checkable at a
  // glance); the tiles below keep the ones it doesn't — latency, awakenings, nocturia.
  const windowDays = rangeDays(range);
  const verdictMetrics = [
    { label: summary.eligibleNights > 0 ? "Avg asleep time" : "Time in bed — asleep time not recorded",
      value: fmtDuration(summary.eligibleNights > 0 ? summary.duration : summary.inBedDuration),
      hint: `${summary.eligibleNights} eligible asleep nights · ${summary.inBedNights} timed nights` },
    {
      label: "Avg quality",
      value: summary.quality != null ? summary.quality.toFixed(1) : "—",
      hint: summary.quality != null ? "/ 5" : undefined,
    },
    {
      label: "Nights logged",
      value: `${summary.nightsLogged}`,
      // "of 365" would be noise on the long windows, so the denominator stops at 90 days.
      hint: windowDays != null && windowDays <= 90 ? `of ${windowDays}` : undefined,
    },
  ];

  // Holistic (sensor-based) quality for the most recent WEARABLE night in the window — a night
  // with a real sleep_start/end from a device/health_app. We fetch overnight HR + SpO2 at full
  // resolution (no downsample — the nadir/percentile stats depend on it) for just that one
  // ~8-hour window (one boundary open per metric), then score client-side. Wearable-gated: a
  // manual/quick-logged night has no window, so nothing is fetched or shown.
  const holisticNight = useMemo(
    () =>
      windowEntries.find(
        (e) => (e.source === "device" || e.source === "health_app") && !!nightWindow(e),
      ) ?? null,
    [windowEntries],
  );
  const overnightHr = useQuery({
    queryKey: ["measurements", familyId, activeMember, "sleep-hr", holisticNight?.id],
    queryFn: () =>
      api.listMeasurements(familyId!, {
        member_id: activeMember,
        metric_type: "heart_rate",
        start: holisticNight!.sleep_start!,
        end: holisticNight!.sleep_end!,
      }),
    enabled: !!familyId && !!activeMember && !!holisticNight,
  });
  const overnightSpo2 = useQuery({
    queryKey: ["measurements", familyId, activeMember, "sleep-spo2", holisticNight?.id],
    queryFn: () =>
      api.listMeasurements(familyId!, {
        member_id: activeMember,
        metric_type: "oxygen_saturation",
        start: holisticNight!.sleep_start!,
        end: holisticNight!.sleep_end!,
      }),
    enabled: !!familyId && !!activeMember && !!holisticNight,
  });
  const holistic = useMemo(() => {
    if (!holisticNight) return null;
    const win = nightWindow(holisticNight);
    if (!win) return null;
    const sensors = [...(overnightHr.data ?? []), ...(overnightSpo2.data ?? [])];
    if (sensors.length > 0 && !sensors.some((m) => measurementForComputation(m))) return null;
    return holisticSleepQuality(
      holisticNight,
      samplesInWindow(overnightHr.data ?? [], win),
      samplesInWindow(overnightSpo2.data ?? [], win),
    );
  }, [holisticNight, overnightHr.data, overnightSpo2.data]);

  const sensorRows = [...(overnightHr.data ?? []), ...(overnightSpo2.data ?? [])];
  const excludedSensors = sensorRows.filter((m) => !measurementForComputation(m)).length;
  const metric = trendMetric === "duration" ? sleepDurationMetric(windowEntries) :
    SLEEP_METRICS.find((m) => m.key === trendMetric) ?? SLEEP_METRICS[0];
  const chartData = useMemo(() => sleepChartData(windowEntries, metric), [windowEntries, metric, formatContext]);
  const chartAvg = useMemo(() => avgMetric(windowEntries, metric), [windowEntries, metric]);

  const memberName = members.data?.find((m) => m.id === activeMember)?.display_name ?? "this person";

  // Regimen overlay. This chart is uncontrolled (showControls={false}, no `range` prop), so
  // the lanes are built over the window the PAGE already resolved and the strip clips them.
  // PRIVACY: is_self, never a family-unit owner check.
  const {
    lanes: overlayLanes,
    shownLanes,
    selected: overlaySel,
    setSelected: setOverlaySel,
  } = useRegimenOverlayControl({
    familyId,
    memberId: activeMember,
    range,
    isSelf: !!members.data?.find((m) => m.id === activeMember)?.is_self,
    surface: "sleep",
    metricKey: metric.key,
  });

  // A "log your sleep" reminder deep-links here with ?do=log-sleep to open the logger directly.
  const [logOpen, setLogOpen] = useState(false);
  useDoIntent("log-sleep", () => setLogOpen(true));

  if (!activeUnit) return <LoadingScreen />;

  return (
    <div className="">
      {restores.map((row) => <SleepEntryRestore key={row.id} familyId={familyId!} entry={row} onSaved={() => setRestores((rows) => rows.filter((r) => r.id !== row.id))} />)}
      <PageHeader
        title="Sleep"
        actions={
          activeMember ? (
            <WriteGate>
              <AddSleepDialog familyId={activeUnit.id} memberId={activeMember} memberName={memberName} />
            </WriteGate>
          ) : undefined
        }
      />

      {/* Opened directly by a "log your sleep" reminder (?do=log-sleep). */}
      {activeMember && (
        <AddSleepDialog
          familyId={activeUnit.id}
          memberId={activeMember}
          memberName={memberName}
          open={logOpen}
          onOpenChange={setLogOpen}
        />
      )}

      {/* One night, opened — where the per-night times, efficiency and hypnogram live. */}
      <NightDetailDialog
        entry={openNight}
        familyId={activeUnit.id}
        onOpenChange={(o) => !o && setOpenNight(null)}
        onEdit={(e) => {
          setOpenNight(null);
          setEditEntry(e);
        }}
        onDelete={(e) => {
          setOpenNight(null);
          setPendingDelete(e);
        }}
      />

      {/* The edit dialog, mounted once for whichever night is being corrected. */}
      {editEntry && activeMember && (
        <AddSleepDialog
          familyId={activeUnit.id}
          memberId={editEntry.member_id}
          memberName={memberName}
          entry={editEntry}
          open
          onOpenChange={(o) => !o && setEditEntry(null)}
        />
      )}

      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(o) => !o && setPendingDelete(null)}
        title="Delete sleep entry?"
        description={
          pendingDelete
            ? `This will remove the night logged for ${formatDate(pendingDelete.night_of, {
                weekday: "short",
                month: "short",
                day: "numeric",
              })}.${pendingDelete.legacy_duration_min != null ? " Undo isn't available because this night's legacy total cannot be restored." : ""}`
            : undefined
        }
        confirmLabel="Delete"
        destructive
        loading={del.isPending}
        onConfirm={() => pendingDelete && del.mutate(pendingDelete)}
      />

      {sleep.isLoading ? (
        <PageSkeleton kind="cards" rows={4} />
      ) : sleep.isError ? (
        /* Never fall through to the first-run empty state on a failed fetch: queries don't
           retry (web/src/lib/queryClient.ts sets retry:false), so one 500 told a user with
           years of history that they had never logged a night — and offered to onboard them. */
        <EmptyState
          icon={<Moon />}
          title="Couldn't load your sleep"
          description="The nights you've logged are safe — we just couldn't fetch them just now."
          action={
            <Button variant="outline" onClick={() => sleep.refetch()} disabled={sleep.isFetching}>
              {sleep.isFetching && <Spinner className="size-4" />}
              Try again
            </Button>
          }
        />
      ) : isFirstRun ? (
        <BlurredPreview
          icon={<Moon />}
          title="No sleep logged yet"
          description="Log a night to start tracking your sleep — duration, quality and trends appear like the preview behind this."
          sample="chart"
          action={
            activeMember ? (
              <WriteGate>
                <AddSleepDialog familyId={activeUnit.id} memberId={activeMember} memberName={memberName} />
              </WriteGate>
            ) : undefined
          }
        />
      ) : entries.length === 0 ? (
        /* Nights exist, just none in this window — so keep the selector on screen. Hiding it
           here left the only way out of an empty window off the page. */
        <div className="space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <SectionLabel>Summary window</SectionLabel>
            <TimeRangeChips value={range} onChange={setRange} />
          </div>
          <EmptyState
            icon={<Moon />}
            title="No nights in this window"
            description="Nothing was logged over this period. Try a wider window."
          />
        </div>
      ) : (
        <div className="space-y-5">
          {/* THE verdict — what this window is telling you, as one sentence, before any tile.
              Recomputes with the window selector below it (the eyebrow names the window). */}
          <PageVerdict
            eyebrow={sleepWindowLabel(range)}
            tone={verdict.tone}
            headline={verdict.headline}
            detail={verdict.detail}
            metrics={verdictMetrics}
          />

          {/* Window selector drives the whole summary. */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <SectionLabel>Summary window</SectionLabel>
            <TimeRangeChips value={range} onChange={setRange} />
          </div>

          {/* The figures the verdict band DOESN'T carry (duration/quality/nights live up there,
              so they're not repeated here). */}
          <div className="grid gap-3.5 [grid-template-columns:repeat(auto-fit,minmax(150px,1fr))]">
            {/* No "latency" sub-caption: the title already says it in plain words, and the
                echo was the page's worst contrast (2.9:1 at 10.5px) as well as its only
                three-line stat card. */}
            <Stat
              label="Time to fall asleep"
              value={summary.latency != null ? `${Math.round(summary.latency)} min` : "—"}
            />
            <Stat
              label="Avg awakenings"
              value={summary.awakenings != null ? summary.awakenings.toFixed(1) : "—"}
            />
            <Stat
              label="Avg times up to pee"
              value={summary.nocturia != null ? summary.nocturia.toFixed(1) : "—"}
            />
            {/* Cumulative shortfall against an 8h night — the one figure that accumulates,
                where every other tile is an average that hides a run of short nights. */}
            <Stat
              label="Sleep debt"
              value={debt != null ? fmtDuration(debt) : "—"}
              hint={`vs ${fmtDuration(targetMin)} a night · ${summary.eligibleNights} eligible asleep nights`}
            />
          </div>

          {/* Trend chart (left) + sleep schedule (right). */}
          <div className="grid gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr))]">
            {/* Metric-switchable trend chart. */}
            <SectionCard>
              {/* The metric strip gets its OWN row. Sharing a flex row with the title made it
                  a flex item with the default min-width:auto, so it could not shrink, the
                  overflow-x never engaged, and the last chip rendered ~50px
                  outside the card — invisible and unclickable, with no chip showing selected
                  while it was active. min-w-0 is what lets the scroller actually scroll. */}
              <div className="mb-3 flex flex-col gap-3">
                <div className="flex items-baseline gap-2">
                  <SectionLabel>{metric.label} per night</SectionLabel>
                  {chartAvg != null && (
                    <span className="text-[11px] text-ink-3">
                      avg{" "}
                      {(metric.key === "duration" || metric.key === "in_bed")
                        ? fmtDuration(chartAvg)
                        : `${chartAvg.toFixed(1)}${metric.unit ? ` ${metric.unit}` : ""}`}
                    </span>
                  )}
                </div>
                <div className="-mx-1 min-w-0 overflow-x-auto px-1">
                  <Segmented
                    size="sm"
                    options={SLEEP_METRICS.map((m) => ({ value: m.key, label: m.label }))}
                    value={metric.key}
                    onChange={setTrendMetric}
                  />
                </div>
              </div>
              {/* Read affordance — deliberately outside any WriteGate. */}
              <RegimenOverlayChips
                className="mb-2 justify-end"
                lanes={overlayLanes}
                selected={overlaySel}
                onChange={setOverlaySel}
              />
              {chartData.length >= 2 ? (
                <MeasurementChart
        spokenTrend
                  data={chartData}
                  showControls={false}
                  yLabel={metric.axisLabel}
                  // Duration plots in hours; render those hours the way the rest of the page
                  // says them ("7h 30m"), not as "7.5".
                  formatValue={
                    (metric.key === "duration" || metric.key === "in_bed") ? (h) => fmtDuration(Math.round(h * 60)) : undefined
                  }
                  regimenLanes={shownLanes.length > 0 ? shownLanes : undefined}
                />
              ) : (
                <p className="py-8 text-center text-sm text-muted-foreground">
                  Not enough {metric.label.toLowerCase()} data in this window to chart.
                </p>
              )}
            </SectionCard>

            {/* Sleep schedule + last night, stacked. */}
            <div className="flex flex-col gap-4">
              {schedule && (
                <SectionCard label="Sleep schedule">
                  <div className="flex items-center gap-3.5">
                    <div className="text-center">
                      <Moon className="mx-auto size-5 text-plum" />
                      <p className="mt-1 font-serif text-[18px] font-semibold tabular-nums">
                        {formatClockMinutes(schedule.bedtime)}
                      </p>
                      <p className="mt-0.5 text-[10.5px] font-medium text-muted-foreground">
                        Bedtime
                      </p>
                    </div>
                    <div className="h-[3px] flex-1 rounded-full bg-gradient-to-r from-plum to-ochre" />
                    <div className="text-center">
                      <Sun className="mx-auto size-5 text-ochre" />
                      <p className="mt-1 font-serif text-[18px] font-semibold tabular-nums">
                        {formatClockMinutes(schedule.wake)}
                      </p>
                      <p className="mt-0.5 text-[10.5px] font-medium text-muted-foreground">Wake</p>
                    </div>
                  </div>
                  <p className="mt-3 text-[12px] font-medium text-muted-foreground">
                    <span
                      className={cn(
                        "font-semibold",
                        schedule.consistency === "Variable" ? "text-ochre" : "text-sage",
                      )}
                    >
                      {schedule.consistency}
                    </span>{" "}
                    {/* The spread the label is derived from — the number was computed and
                        thrown away, leaving a three-value word as the whole answer. */}
                    {bedtimeSd != null && <>· ±{Math.round(bedtimeSd)} min · </>}
                    {schedule.count} timed nights
                  </p>
                </SectionCard>
              )}

              {/* Sensor-based quality for the most recent wearable night (when we have one). */}
              {holistic && holisticNight && (
                <HolisticSleepCard quality={holistic} nightOf={holisticNight.night_of} />
              )}

              {excludedSensors > 0 && <p className="text-xs text-muted-foreground">{excludedSensors} excluded from calculations — Unit needs review.</p>}
              {sensorRows.length > 0 && !holistic && <p className="text-xs text-muted-foreground">Sensor corroboration unavailable.</p>}
              {/* Last night — the most recent logged entry at a glance. */}
              <LastNightCard entry={entries[0]} />
            </div>
          </div>

          {/* Nightly journal — grouped by ISO week (Mon–Sun) so scrolling weeks of
              data doesn't become an endless flat list. Current week open by default,
              older weeks collapsed. */}
          <SectionCard label="Nightly journal">
            <div className="space-y-2">
              {(() => {
                const visible = entries.slice(0, visibleCount);
                // Group entries by their week-start (Monday). `entries` is already
                // sorted newest-first (sortSleepDesc), so first-seen order gives us
                // weeks in descending order too.
                const groups = new Map<string, SleepEntry[]>();
                for (const e of visible) {
                  const wk = startOfWeek(e.night_of);
                  const g = groups.get(wk);
                  if (g) g.push(e);
                  else groups.set(wk, [e]);
                }
                const currentWeek = startOfWeek(today());
                return Array.from(groups.entries()).map(([weekStart, weekEntries]) => {
                  const wSummary = summarise(weekEntries);
                  const isCurrent = weekStart === currentWeek;
                  const nights = wSummary.nightsLogged;
                  const parts = [`${nights} night${nights === 1 ? "" : "s"}`];
                  if (wSummary.eligibleNights > 0) parts.push(`avg asleep ${fmtDuration(wSummary.duration)} · ${wSummary.eligibleNights} eligible asleep nights`);
                  else if (wSummary.inBedDuration != null) parts.push(`Time in bed ${fmtDuration(wSummary.inBedDuration)} · ${wSummary.inBedNights} timed nights`);
                  if (wSummary.quality != null) parts.push(`Q ${wSummary.quality.toFixed(1)}/5`);
                  return (
                    <Disclosure
                      key={weekStart}
                      defaultOpen={isCurrent}
                      label={
                        <span className="flex flex-1 flex-wrap items-baseline gap-x-2 text-left">
                          <span className="font-semibold text-foreground">
                            {fmtWeekRange(weekStart)}
                          </span>
                          <span className="text-xs text-muted-foreground">{parts.join(" · ")}</span>
                        </span>
                      }
                    >
                      <div className="space-y-2">
                        {weekEntries.map((e) => (
                          <SleepRow
                            key={e.id}
                            entry={e}
                            onOpen={() => setOpenNight(e)}
                            onEdit={() => setEditEntry(e)}
                            onDelete={() => setPendingDelete(e)}
                          />
                        ))}
                      </div>
                    </Disclosure>
                  );
                });
              })()}
              {entries.length > visibleCount && (
                <Button
                  variant="outline"
                  className="w-full"
                  onClick={() => setVisibleCount((n) => n + JOURNAL_PAGE)}
                >
                  Load more ({entries.length - visibleCount} older)
                </Button>
              )}
            </div>
          </SectionCard>
        </div>
      )}

      {/* The "log sleep" reminder sits below the main content — secondary to the data, and
          it self-collapses once a reminder exists so it doesn't clutter the page. */}
      {activeMember && (
        <WriteGate block>
          <div className="mt-6">
            <SleepReminderCard
              familyId={activeUnit.id}
              memberId={activeMember}
              memberName={memberName}
            />
          </div>
        </WriteGate>
      )}
    </div>
  );
}

// Mon=0 … Sun=6 (matches the backend `recurrence_weekdays` CSV convention).
const REMINDER_WEEKDAYS = [
  { value: 0, short: "Mon" },
  { value: 1, short: "Tue" },
  { value: 2, short: "Wed" },
  { value: 3, short: "Thu" },
  { value: 4, short: "Fri" },
  { value: 5, short: "Sat" },
  { value: 6, short: "Sun" },
];

const pad2 = (n: number) => String(n).padStart(2, "0");
const isoDate = (d: Date) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;

/**
 * The first date (YYYY-MM-DD) on or after today whose weekday is in `days`
 * (Mon=0..Sun=6). With no days selected, today (every-day series). Used to anchor
 * the recurring "log your sleep" reminder so it starts on a matching day.
 */
function nextMatchingDate(days: Set<number>): string {
  const start = new Date(`${today()}T00:00:00`);
  if (days.size === 0) return isoDate(start);
  for (let i = 0; i < 7; i++) {
    const d = new Date(start);
    d.setDate(start.getDate() + i);
    const dow = (d.getDay() + 6) % 7; // Mon=0
    if (days.has(dow)) return isoDate(d);
  }
  return isoDate(start);
}

function reminderDaysLabel(csv: string | null): string {
  if (!csv) return "Every day";
  const set = new Set(csv.split(",").map(Number));
  const names = REMINDER_WEEKDAYS.filter((d) => set.has(d.value)).map((d) => d.short);
  return names.length === 7 ? "Every day" : names.join(", ");
}

/**
 * "Remind me to log sleep": a recurring `sleep` calendar event for this person.
 * Pick a time + Every day OR specific weekdays (for shift work). Lists existing
 * scheduled sleep reminders with a "Clear reminder" action.
 *
 * Note: rotating-shift schedules (e.g. 4-on/4-off) are only approximated here via
 * weekday selection or by adding multiple reminders — full rotation is out of scope.
 */
function SleepReminderCard({
  familyId,
  memberId,
  memberName,
}: {
  familyId: string;
  memberId: string;
  memberName: string;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const [time, setTime] = useState("22:00");
  const [mode, setMode] = useState<"every" | "days">("every");
  const [days, setDays] = useState<Set<number>>(new Set());
  // Collapse once a reminder exists (still there, just tidy). `null` = follow that default;
  // a manual toggle pins the choice. Creating a reminder leaves this null, so it auto-collapses.
  const [openOverride, setOpenOverride] = useState<boolean | null>(null);

  const events = useQuery({
    // The ones turned off too: a second one is never offered beside them.
    queryKey: ["events", familyId, memberId, "with-off"],
    queryFn: () => api.listEvents(familyId, { member_id: memberId, include_off: true }),
    enabled: !!familyId && !!memberId,
  });
  const reminders = useMemo(
    () =>
      (events.data ?? []).filter((e) => e.event_type === "sleep" && e.status === "scheduled"),
    [events.data],
  );
  // Expanded when there's no reminder yet (so the setup form is visible), collapsed once one
  // exists — unless the user has explicitly toggled it.
  const open = openOverride ?? reminders.length === 0;

  const toggleDay = (d: number) =>
    setDays((prev) => {
      const next = new Set(prev);
      if (next.has(d)) next.delete(d);
      else next.add(d);
      return next;
    });

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["events", familyId, memberId] });
    qc.invalidateQueries({ queryKey: ["events", familyId] });
    qc.invalidateQueries({ queryKey: ["notifications", familyId] });
  };

  const create = useFormWrite<Schemas["EventCreate"], Awaited<ReturnType<typeof api.createEvent>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "/events" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createEvent(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => { invalidate(); toast.success("Sleep reminder set"); setTime("22:00"); setDays(new Set()); setMode("every"); },
  });
  const submitEvent = () => {
    const useDays = mode === "days" && days.size > 0;
    const body: Schemas["EventCreate"] = {
      member_id: memberId, event_type: "sleep", reminder_days_before: 0, title: "Log your sleep",
      scheduled_for: nextMatchingDate(useDays ? days : new Set()), scheduled_time: time,
      timezone: eventTimezone(time),
      recurrence_interval: 1, recurrence_unit: useDays ? "week" : "day",
      recurrence_weekdays: useDays ? [...days].sort((a, b) => a - b).join(",") : null,
    };
    create.correct(body); void create.submit(body);
  };
  const remove = useMutation({
    mutationFn: (id: string) => api.deleteEvent(familyId, id),
    onSuccess: () => {
      invalidate();
      toast.success("Reminder cleared");
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not clear."),
  });

  return (
    <SectionCard>
      <button
        type="button"
        onClick={() => setOpenOverride(!open)}
        aria-expanded={open}
        className="flex w-full items-center gap-2 text-left"
      >
        <AlarmClock className="size-4 shrink-0 text-muted-foreground" />
        <p className="text-sm font-semibold">Remind me to log sleep</p>
        {!open && reminders.length > 0 && (
          <span className="truncate text-xs text-muted-foreground">
            {reminders[0].scheduled_time ? `${eventTimeLabel(reminders[0])} · ` : ""}
            {reminderDaysLabel(reminders[0].recurrence_weekdays)}
            {reminders[0].remind === false ? " · off" : ""}
            {reminders.length > 1 ? ` +${reminders.length - 1}` : ""}
          </span>
        )}
        <ChevronDown
          className={cn(
            "ml-auto size-4 shrink-0 text-muted-foreground transition-transform",
            open && "rotate-180",
          )}
        />
      </button>
      <FormWriteError id="sleep-reminder-error" write={create} onRetry={create.retry} onStartNewAfterReview={create.startNewAfterReview} />
      {open && (
      <div className="mt-4 space-y-4">
        {reminders.length > 0 && (
          <ul className="space-y-2">
            {reminders.map((r) => (
              <li
                key={r.id}
                className="flex items-center justify-between gap-3 rounded-lg border border-border p-3"
              >
                <div className="flex min-w-0 items-center gap-2 text-sm">
                  <BedDouble className="size-4 shrink-0 text-muted-foreground" />
                  {r.scheduled_time && (
                    <span className="font-medium">{eventTimeLabel(r)}</span>
                  )}
                  <span className="text-muted-foreground">
                    {r.scheduled_time ? "· " : ""}{reminderDaysLabel(r.recurrence_weekdays)}{r.remind === false ? " · off" : ""}
                  </span>
                </div>
                <span className="ml-auto"><TurnOnReminder familyId={familyId} event={r} /></span>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => remove.mutate(r.id)}
                  disabled={remove.isPending}
                >
                  Clear reminder
                </Button>
              </li>
            ))}
          </ul>
        )}

        <div className="space-y-3">
          <p className="text-sm text-muted-foreground">
            A daily nudge to log {memberName === "this person" ? "this person's" : `${memberName}'s`}{" "}
            sleep.
          </p>
          <fieldset disabled={create.editsLocked} aria-describedby={create.error ? "sleep-reminder-error" : undefined} className="grid gap-3 sm:grid-cols-2">
            <Field label="Time" htmlFor="sleep-rem-time">
              <Input
                id="sleep-rem-time"
                type="time"
                value={time}
                onChange={(e) => setTime(e.target.value)}
              />
            </Field>
            <Field label="Schedule" htmlFor="sleep-rem-mode">
              <Select
                id="sleep-rem-mode"
                value={mode}
                onChange={(e) => setMode(e.target.value as "every" | "days")}
              >
                <option value="every">Every day</option>
                <option value="days">Specific days</option>
              </Select>
            </Field>
          </fieldset>
          {mode === "days" && (
            <div className="flex flex-wrap gap-1.5">
              {REMINDER_WEEKDAYS.map((d) => {
                const on = days.has(d.value);
                return (
                  <button
                    key={d.value}
                    type="button"
                    aria-pressed={on}
                    disabled={create.editsLocked} onClick={() => toggleDay(d.value)}
                    className={cn(
                      "rounded-full border px-2.5 py-1 text-xs transition-colors",
                      on
                        ? "bg-accent text-accent-foreground"
                        : "text-muted-foreground hover:bg-muted",
                    )}
                  >
                    {d.short}
                  </button>
                );
              })}
            </div>
          )}
          <Button
            onClick={() => submitEvent()}
            disabled={create.editsLocked || (mode === "days" && days.size === 0) || !time}
          >
            {create.busy && <Spinner className="size-4 text-primary-foreground" />}
            Set reminder
          </Button>
        </div>
      </div>
      )}
    </SectionCard>
  );
}

const HOLISTIC_TONE: Record<string, string> = {
  restful: "text-sage",
  fair: "text-ochre",
  restless: "text-clay",
};

/**
 * Sensor-based sleep quality — a composite recovery read from the wearable readings taken
 * DURING the night (overnight HR, SpO2, sleep stages), corroborating the self-reported
 * quality/5. Purely wellness framing — never a diagnosis (no apnea/AHI claim). Compute lives
 * in lib/sleep.ts (holisticSleepQuality). TWIN: Android `HolisticSleepCard` in SleepScreen.kt.
 */
function HolisticSleepCard({
  quality,
  nightOf,
}: {
  quality: HolisticSleepQuality;
  nightOf: string;
}) {
  useFormatPreferences();
  return (
    <SectionCard
      /* Names the night it's actually about. It pins to the most recent night with sensor
         data, which is often NOT the most recent night — so this card and "Last night" sat
         side by side showing different dates with nothing explaining why. */
      label={`Last night with sensor data · ${formatDate(nightOf, {
        weekday: "short",
        month: "short",
        day: "numeric",
      })}`}
    >
      <div className="flex flex-wrap items-baseline gap-2.5">
        <p className={cn("font-serif text-[26px] font-semibold leading-none tabular-nums", HOLISTIC_TONE[quality.band])}>
          {quality.score}
          <span className="text-[14px] text-muted-foreground">/100</span>
        </p>
        <span className={cn("text-[13px] font-medium", HOLISTIC_TONE[quality.band])}>
          {quality.headline}
        </span>
        {/* The score is a weighted mean over the signals PRESENT, so one signal alone scores
            out of its own weight and saturates at 100. Say so rather than presenting it as a
            full composite. */}
        {quality.partial && (
          <Badge variant="outline" className="font-normal">
            Partial reading
          </Badge>
        )}
      </div>
      {quality.contributors.length > 0 && (
        <div className="mt-2.5 flex flex-wrap gap-1">
          {quality.contributors.map((c) => (
            <Badge key={c} variant="outline" className="font-normal">
              {c}
            </Badge>
          ))}
        </div>
      )}
      <p className="mt-2.5 text-[11px] text-muted-foreground">
        From {quality.sensors.join(" · ")} during the night. A wellness estimate, not a diagnosis.
        {quality.partial &&
          " A wearable that also records heart rate or blood oxygen gives a fuller picture."}
      </p>
      {quality.concern && (
        <p className="mt-1.5 text-[11px] font-medium text-clay">
          Blood-oxygen dipped below 90% for part of the night — worth mentioning to your doctor.
        </p>
      )}
    </SectionCard>
  );
}

/**
 * "Last night" — the most recent logged entry at a glance: its date eyebrow, the
 * night's duration + quality, and (when stage data exists) the Hypnogram.
 */
function LastNightCard({ entry }: { entry: SleepEntry }) {
  useFormatPreferences();
  return (
    <SectionCard
      label={`Last night · ${formatDate(entry.night_of, {
        weekday: "short",
        month: "short",
        day: "numeric",
      })}`}
    >
      <div className="mb-2 flex items-baseline gap-2.5">
        <p className="font-serif text-[22px] font-semibold leading-none tabular-nums">
          {sleepDurationText(entry)}
        </p>
        {entry.quality != null && (
          <span className="text-[12px] font-medium text-muted-foreground">
            Quality {entry.quality}/5
          </span>
        )}
      </div>
      {entry.stages && entry.stages.length > 0 ? (
        <Hypnogram stages={entry.stages} />
      ) : (
        /* Stating a deficiency and offering nothing left the user unable to tell whether
           stages are a paid feature, a broken sync, or a hardware purchase. */
        <p className="text-[12px] text-muted-foreground">
          Sleep stages come from a connected wearable.{" "}
          <Link to="/integrations" className="font-medium text-primary underline-offset-2 hover:underline">
            Connect one
          </Link>{" "}
          to see them here.
        </p>
      )}
    </SectionCard>
  );
}

function SleepRow({
  entry,
  onOpen,
  onEdit,
  onDelete,
}: {
  entry: SleepEntry;
  onOpen: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  useFormatPreferences();
  const provenance = sleepSourceLabel(entry);
  const dateLabel = formatDate(entry.night_of, {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
  // Zero awakenings and zero trips to the loo are the normal case — printing them on every
  // row is noise, not information. Counts that ARE present are pluralised properly.
  const meta = [
    sleepDurationText(entry),
    entry.quality != null ? `Quality ${entry.quality}/5` : null,
    entry.latency_min != null ? `${entry.latency_min} min to sleep` : null,
    entry.awakenings ? `${entry.awakenings} awakening${entry.awakenings === 1 ? "" : "s"}` : null,
    entry.nocturia ? `Up ${entry.nocturia}× in the night` : null,
  ].filter(Boolean);
  return (
    <div className="flex items-start justify-between gap-3 rounded-lg border border-border p-3">
      {/* The row opens the night. Everything stored per night — the clock times, efficiency,
          the hypnogram — lives in there rather than being averaged away or buried. */}
      <button type="button" onClick={onOpen} className="min-w-0 flex-1 text-left">
        <div className="flex flex-wrap items-center gap-1.5">
          <p className="text-sm font-medium">{dateLabel}</p>
          {provenance && (
            <Badge variant="outline" className="font-normal">
              {provenance}
            </Badge>
          )}
        </div>
        <p className="text-xs text-muted-foreground">{meta.join(" · ")}</p>
        {entry.journal && <p className="mt-1 line-clamp-2 text-sm">{entry.journal}</p>}
      </button>
      <WriteGate>
        {/* Both actions name their night: a page of rows all labelled "Delete entry" gives a
            screen-reader user no way to tell which one they're on. */}
        <div className="flex shrink-0 items-center">
          <Button variant="ghost" size="icon" aria-label={`Edit the night of ${dateLabel}`} onClick={onEdit}>
            <Pencil />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            aria-label={`Delete the night of ${dateLabel}`}
            onClick={onDelete}
          >
            <Trash2 />
          </Button>
        </div>
      </WriteGate>
    </div>
  );
}

/** A retained Undo attempt, independent of the removed history row. */
function SleepEntryRestore({ familyId, entry, onSaved }: { familyId: string; entry: SleepEntry; onSaved: () => void }) {
  const qc = useQueryClient(); const errorId = useId();
  const write = useFormWrite<Parameters<typeof api.createSleep>[1], Awaited<ReturnType<typeof api.createSleep>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: entry.member_id, endpoint: "sleep" },
    send: async ({owner,body,key}) => ({ outcome: "confirmed", result: await api.createSleep(owner.familyId, body, { idempotencyKey: key }) }),
    onAcknowledged: () => { void qc.invalidateQueries({ queryKey: ["sleep", familyId] }); toast.success("Night restored"); onSaved(); },
  });
  const submit = () => void write.submit({
        member_id: entry.member_id,
        night_of: entry.night_of,
        synced_night_of: entry.synced_night_of,
        sleep_start: entry.sleep_start,
        sleep_end: entry.sleep_end,
        duration_min: entry.duration_min,
        duration_basis: entry.duration_basis,
        source_app: entry.source_app,
        quality: entry.quality,
        awakenings: entry.awakenings,
        nocturia: entry.nocturia,
        latency_min: entry.latency_min,
        journal: entry.journal,
        // Every field, so Undo puts the night back exactly — including the offset its clock
        // times were entered in.
        tz_offset_min: entry.tz_offset_min,
        stages: entry.stages,
        source: entry.source,
      });
  const latestSubmit = useRef(submit); latestSubmit.current = submit;
  useEffect(() => { let current = true; queueMicrotask(() => { if (current) latestSubmit.current(); }); return () => { current = false; }; }, []);
  return <div aria-describedby={errorId}>
    <FormWriteError id={errorId} nothingToCorrect write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
    {write.phase === "editing" && <WriteGate><Button onClick={submit}>Restore night</Button></WriteGate>}
  </div>;
}
