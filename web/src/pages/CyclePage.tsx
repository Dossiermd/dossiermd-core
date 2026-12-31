import { GuardedDialog } from "@/components/LeaveFormDialog";
import { useRouteHeading } from "@/components/RouteFocus";
import { QuickActionRouteScope } from "@/components/QuickActions";
import type { Schemas } from "@/lib/schema";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { useAuth } from "@/providers/AuthProvider";
import { DecimalInput } from "@/components/DecimalInput";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlarmClock, DropletIcon, Flower2, Lock, Plus, Trash2 } from "lucide-react";
import { useId, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { Navigate, useParams, useSearchParams } from "react-router-dom";
import { MeasurementChart } from "@/components/MeasurementChart";
import { PollReadError } from "@/components/PollReadError";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ChoiceChip, ChoiceChipGroup } from "@/components/ui/choice-chip";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { BlurredPreview, EmptyState, LoadingScreen, Spinner } from "@/components/ui/feedback";
import { Input, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { MonthGrid } from "@/components/MonthGrid";
import { WriteGate } from "@/components/WriteGate";
import { LogIntimacyDialog } from "@/components/LogIntimacyDialog";
import { DividedList, SectionCard } from "@/components/ui/section";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { TurnOnReminder } from "@/components/TurnOnReminder";
import { FormError } from "@/components/ui/form-error";
import { deleteFailure, deleteLanded } from "@/lib/deleteFailure";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import { eventTimeLabel, eventTimezone } from "@/lib/eventActions";
import { RequireFlag } from "@/lib/featureFlags";
import { useCycleOptions } from "@/lib/useCycleOptions";
import { useDoIntent } from "@/lib/intent";
import { useKeepPrivateDefault } from "@/lib/useKeepPrivateDefault";
import { useMemberRoute } from "@/lib/memberRoute";
import { useUnitRole } from "@/lib/roles";
import type { TimeRangeSel } from "@/lib/timeRange";
import {
  type CervicalMucus,
  type CycleStats,
  type DayMark,
  type Flow,
  type LHTest,
  type Phase,
  type SexualActivity,
  type SymptomPattern,
  ACTIVITY_LABEL,
  ACTIVITY_OPTIONS,
  analyzeCycles,
  bbtSeries,
  classifyDay,
  cycleOptionsFor,
  COMMON_MOODS,
  COMMON_SYMPTOMS,
  daysBetween,
  FLOW_LABEL,
  FLOW_OPTIONS,
  MUCUS_LABEL,
  MUCUS_OPTIONS,
  PHASE_LABEL,
  patternPhases,
  symptomPhasePatterns,
  todayIso,
  CYCLE_DAY_CONFLICT,
  CYCLE_DAY_PRIVATE,
  CYCLE_DAY_DELETE_CONFLICT,
  CYCLE_DAMAGED_DELETE,
  CYCLE_DAY_UNREAD,
  LOAD_CYCLE_DAY_AGAIN,
  cycleDayNeedsRead,
  isCycleDayConflict,
  isCycleDayPrivate,
  isCycleDayUnreadable,
} from "@/lib/cycle";
import { JOURNAL_UNREADABLE_COPY, unreadableNote } from "@/lib/journal";
import type { CycleLog, Measurement } from "@/lib/types";
import { metricValueOrNull, tidyNumber } from "@/lib/units";
import { civilNoonIso, parseNumber, formatDecimalInput, cn, effectiveTimeZone, formatDate, isoDateInZone, tempUnitLabel } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

const MARK_STYLE: Record<Exclude<DayMark, null>, { dot: string; tint: string; label: string }> = {
  period: { dot: "bg-clay", tint: "bg-clay/20", label: "Period" },
  "predicted-period": { dot: "bg-clay/40", tint: "bg-clay/[0.14]", label: "Predicted period" },
  fertile: { dot: "bg-primary/40", tint: "bg-primary/10", label: "Fertile window" },
  ovulation: { dot: "bg-primary", tint: "bg-primary/25", label: "Ovulation" },
  // "Logged" gets a dot only — no cell tint. A daily BBT tracker logs EVERY day, and
  // tinting them all washes the whole month gray; shading stays reserved for phase marks.
  logged: { dot: "bg-ink-3", tint: "", label: "Logged" },
};

/** Phase → tinted-pill classes for the status chip (teal uses the accent tint surface). */
const PHASE_CHIP: Record<Phase, string> = {
  menstrual: "bg-clay-tint text-clay",
  follicular: "bg-steel-tint text-steel",
  fertile: "bg-accent text-primary",
  luteal: "bg-ochre-tint text-ochre",
  late: "bg-clay-tint text-clay",
  pregnancy: "bg-plum-tint text-plum",
  postpartum: "bg-plum-tint text-plum",
  unknown: "bg-muted text-muted-foreground",
};

// Realistic placeholder stats shown — blurred — behind the first-run prompt, so a new user
// sees what the page becomes once they log data. Dates are fixed (and blurred, so unread).
const SAMPLE_STATS: CycleStats = {
  loggedDays: 64,
  completedCycles: 11,
  avgCycleLength: 29,
  avgPeriodLength: 5,
  cycleLength: 29,
  cycleLengthRange: [27, 31],
  regularity: "regular",
  lastPeriodStart: "2026-06-15",
  periodStarts: ["2026-04-18", "2026-05-17", "2026-06-15"],
  currentCycleDay: 16,
  phase: "fertile",
  nextPeriod: "2026-07-11",
  nextPeriodRange: ["2026-07-09", "2026-07-13"],
  daysUntilNextPeriod: 14,
  daysLate: null,
  ovulation: "2026-06-28",
  ovulationConfirmed: null,
  ovulationSource: null,
  fertileWindow: ["2026-06-24", "2026-06-29"],
  suppressesOvulation: false,
  predictionIsEstimate: false,
  cycleVariability: 4,
  insight: null,
};
const SAMPLE_BBT_VALUES = [36.4, 36.3, 36.45, 36.4, 36.35, 36.5, 36.4, 36.45, 36.7, 36.8, 36.85, 36.9];


/** `/cycle` never serves intimacy any more: the old `?view=intimacy` bookmark (and any in-flight
 *  return) lands on the Intimacy page, keeping the person and dropping only `view`. */
export function CyclePageRoute() {
  const [search] = useSearchParams();
  const { memberId } = useParams();
  if (search.get("view") === "intimacy") {
    const rest = new URLSearchParams(search);
    rest.delete("view");
    const qs = rest.toString();
    return <Navigate replace to={`/intimacy${memberId ? `/${memberId}` : ""}${qs ? `?${qs}` : ""}`} />;
  }
  return (
    <RequireFlag flag="cycle">
      <CyclePage />
    </RequireFlag>
  );
}

/** The Intimacy page: the same day-entry list. App.tsx gates it on `intimacy_log` alone (Cycle may be off). */
export function IntimacyPage() {
  return <CyclePage intimacy />;
}

export function CyclePage({ intimacy = false }: { intimacy?: boolean }) {
  const routeHeading = useRouteHeading();
  const formatContext = useFormatPreferences();
  const intimacyOnly = intimacy;
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const { canEdit } = useUnitRole();
  const qc = useQueryClient();
  const familyId = activeUnit?.id;

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const selfId =
    members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: intimacyOnly ? "/intimacy" : "/cycle", selfId });

  const logsQ = useQuery({
    queryKey: intimacyOnly ? ["cycle", familyId, activeMember, "intimacy"] : ["cycle", familyId, activeMember],
    queryFn: () => api.listCycle(familyId!, activeMember, intimacyOnly),
    enabled: !!familyId && !!activeMember,
  });
  // An active pregnancy or a recent birth suspends predictions, ovulation-suppressing
  // contraception removes the fertile window, and the expected lengths seed the first cycles.
  const cycle = useCycleOptions(familyId, activeMember, !intimacyOnly);
  const isPregnant =
    cycle.pregnancies.state === "known" && cycle.pregnancies.value.some((p) => p.active);
  const logs = useMemo(() => logsQ.data ?? [], [logsQ.data]);
  const logByDay = useMemo(() => new Map(logs.map((l) => [l.logged_on, l])), [logs]);
  // No answer from both reads, no phase and no prediction: the calendar keeps the logged days.
  const options = cycle.options.state === "known" ? cycle.options.value : undefined;
  const stats = useMemo(
    () => analyzeCycles(options ? logs : [], undefined, options),
    [logs, options],
  );
  const patterns = useMemo(() => symptomPhasePatterns(logs, stats), [logs, stats]);
  // BBT points mapped into the shared chart's Measurement shape (shows the biphasic shift).
  const bbtChart: Measurement[] = useMemo(
    () =>
      bbtSeries(logs).map((p) => ({
        id: p.date,
        member_id: activeMember,
        metric_type: "other" as const,
        custom_metric: "BBT",
        unit: tempUnitLabel(),
        measured_at: civilNoonIso(p.date),
        // Stored in °C; chart in the user's preferred unit.
        value: metricValueOrNull("temperature",p.value,"°C",tempUnitLabel())!,
        value2: null,
        notes: null,
        source: "manual",
        source_id: null,
        source_label: null,
      })),
    [logs, activeMember, formatContext],
  );

  // First-run state: no logged days yet → show a blurred dummy preview + a prompt to log.
  // A pregnant person with no logs is NOT first-run: predictions are paused (real stats
  // render the pregnancy card), never the sample-data upsell.
  const hasData = logs.length > 0;
  const displayStats = hasData || isPregnant ? stats : SAMPLE_STATS;
  const displayBbt: Measurement[] = useMemo(
    () =>
      hasData || isPregnant
        ? bbtChart
        : SAMPLE_BBT_VALUES.map((v, i) => ({
            id: `sample-${i}`,
            member_id: activeMember,
            metric_type: "other" as const,
            custom_metric: "BBT",
            unit: tempUnitLabel(),
            measured_at: `2026-06-${String(15 + i).padStart(2, "0")}T12:00:00Z`,
            value: metricValueOrNull("temperature",v,"°C",tempUnitLabel())!,
            value2: null,
            notes: null,
            source: "manual",
            source_id: null,
            source_label: null,
          })),
    [hasData, isPregnant, bbtChart, activeMember],
  );

  // The caption tells the reader to look for a biphasic shift, so the DEFAULT range has to be
  // one that can contain it: the current cycle alone can't, because before ovulation there is
  // nothing but the follicular baseline. Two cycles always show at least one completed shift.
  // "This cycle" and "All" remain as explicit choices.
  const [bbtSel, setBbtSel] = useState<TimeRangeSel>({ preset: "recent" });
  const bbtDay = (p: Measurement) => isoDateInZone(p.measured_at, effectiveTimeZone()) ?? "";
  const chartedBbt = useMemo(() => {
    if (!hasData) return displayBbt;
    if (bbtSel.preset === "custom") {
      return displayBbt.filter((p) => {
        const d = bbtDay(p);
        return (!bbtSel.start || d >= bbtSel.start) && (!bbtSel.end || d <= bbtSel.end);
      });
    }
    if (bbtSel.preset === "all" || !stats.lastPeriodStart) return displayBbt;
    if (bbtSel.preset === "recent") {
      // Back to the start of the previous cycle (or the whole series if we don't have one).
      const startOfPrev =
        stats.periodStarts[stats.periodStarts.length - 2] ?? stats.lastPeriodStart;
      const recent = displayBbt.filter((p) => bbtDay(p) >= startOfPrev);
      return recent.length >= 2 ? recent : displayBbt;
    }
    const start = stats.lastPeriodStart;
    const cycle = displayBbt.filter((p) => bbtDay(p) >= start);
    return cycle.length >= 2 ? cycle : displayBbt;
  }, [hasData, bbtSel, stats.lastPeriodStart, stats.periodStarts, displayBbt]);

  // --- the day-log editor (upsert) -----------------------------------------
  const [date, setDate] = useState(todayIso());
  const [logOpen, setLogOpen] = useState(false);
  // A day from before the list is read by itself, so the editor shows it and names its revision.
  const olderDay = !intimacyOnly && !!logsQ.data && !!date && cycleDayNeedsRead(date, logs, todayIso());
  const olderDayQ = useQuery({
    queryKey: ["cycle", familyId, activeMember, "day", date],
    queryFn: () => api.getCycleDay(familyId!, activeMember, date),
    enabled: olderDay && logOpen && !!familyId && !!activeMember,
  });
  // Until that read lands nobody knows whether the day was saved: nothing is filled in or sent.
  const dayUnread = olderDay && olderDayQ.data === undefined;
  const current = logByDay.get(date) ?? (olderDay ? (olderDayQ.data ?? undefined) : undefined);
  // Form mirrors the selected day's existing log.
  const [draft, setDraft] = useState<{
    flow: Flow | null;
    symptoms: string[];
    mood: string | null;
    notes: string;
    bbt: string;
    lh_test: LHTest | null;
    cervical_mucus: CervicalMucus | null;
    sexual_activity: SexualActivity | null;
    /** null: a new day whose privacy nobody chose, which follows the family's default. */
    exclude_from_processing: boolean | null;
    /** The saved day's revision this form was filled from (null: none was saved). It rides the
     * draft, so a background refetch of a newer day never lends its revision to older edits. */
    revision: string | null;
    /** That day was damaged. It rides the draft too: a day that opens after all is never replaced
     * by a form that couldn't show it. */
    damaged: boolean;
  } | null>(null);
  const form = draft ?? {
    flow: (current?.flow as Flow | null) ?? null,
    symptoms: current?.symptoms ?? [],
    mood: current?.mood ?? null,
    notes: current?.notes ?? "",
    // BBT is stored canonically in °C; show it in the user's preferred unit.
    bbt:
      current?.bbt != null
        ? formatDecimalInput(tidyNumber(metricValueOrNull("temperature",current.bbt,"°C",tempUnitLabel())!))
        : "",
    lh_test: (current?.lh_test as LHTest | null) ?? null,
    cervical_mucus: (current?.cervical_mucus as CervicalMucus | null) ?? null,
    sexual_activity: (current?.sexual_activity as SexualActivity | null) ?? null,
    exclude_from_processing: current?.exclude_from_processing ?? null,
    revision: current?.updated_at ?? null,
    damaged: current?.unreadable === "damaged",
  };
  // Listed only: its key isn't here, so it is neither replaced nor deleted.
  const dayLocked = current?.unreadable === "locked";
  function setForm(patch: Partial<typeof form>) {
    if (!save.editsLocked) setDraft({ ...form, ...patch });
  }
  function selectDay(iso: string) {
    if (save.snapshot) return;
    setDate(iso);
    setDraft(null); // re-prefill from that day's log
  }
  // The day-logger is a focused modal (design's "Log today"). Opening it for a day selects it.
  // "Keep private" on a new day follows the unit's default_private setting, the same way a new
  // supplement or document does — so a unit that defaults to private gets private cycle days.
  const familyDefault = useKeepPrivateDefault(familyId ?? "", logOpen && !intimacyOnly);
  const privacyReady = form.exclude_from_processing !== null || familyDefault.privacyReady;
  const [intimacyOpen, setIntimacyOpen] = useState(false);
  const intimacyMember = members.data?.find((m) => m.id === activeMember);
  const openLogger = (iso?: string) => {
    if (iso) selectDay(iso);
    setLogOpen(true);
  };
  // Header Quick add → "Log a cycle day" lands here with today's logger open.
  useDoIntent("log-day", () => openLogger(todayIso()));

  const invalidBbt = form.bbt.trim() !== "" && parseNumber(form.bbt) == null;
  const saveErrorId = useId();
  const save = useFormWrite<Parameters<typeof api.logCycle>[1], Awaited<ReturnType<typeof api.logCycle>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId: familyId ?? "", subjectId: activeMember, endpoint: "cycle-logs" },
    send: async ({ owner, body, key }) => {
      try {
        return { outcome: "confirmed", result: await api.logCycle(owner.familyId, body, { idempotencyKey: key }) };
      } catch (err) {
        // Another device saved this day after it was read: show the saved day again, so the
        // person reviews it before saving rather than replacing it unseen.
        if (isCycleDayConflict(err) || isCycleDayUnreadable(err)) {
          setDraft(null);
          void qc.invalidateQueries({ queryKey: ["cycle", familyId] });
        }
        throw err;
      }
    },
    failureMessage: (err) => isCycleDayConflict(err)
        ? CYCLE_DAY_CONFLICT
        : isCycleDayPrivate(err)
          ? CYCLE_DAY_PRIVATE
          : isCycleDayUnreadable(err)
            ? JOURNAL_UNREADABLE_COPY.refused
            : null,
    correctable: (err) => isCycleDayConflict(err) || isCycleDayPrivate(err) || isCycleDayUnreadable(err),
    onAcknowledged: (ack) => {
      // Show the saved day (and its new revision) at once, so an edit made before the refetch
      // lands is checked against this save, not the day as it was before it.
      // A replayed key answers only {id, idempotent_replay}: that waits for the refetch.
      if (ack.outcome === "confirmed" && "logged_on" in ack.result) {
        const saved = ack.result;
        if (cycleDayNeedsRead(saved.logged_on, logs, todayIso())) {
          // Not into the list: its oldest row says how far back the list reaches.
          qc.setQueryData<CycleLog | null>(["cycle", familyId, activeMember, "day", saved.logged_on], saved);
        } else qc.setQueryData<CycleLog[]>(["cycle", familyId, activeMember], (rows) =>
          rows
            ? [saved, ...rows.filter((r) => r.logged_on !== saved.logged_on)].sort((x, y) =>
                y.logged_on.localeCompare(x.logged_on),
              )
            : rows,
        );
      }
      qc.invalidateQueries({ queryKey: ["cycle", familyId] });
      setDraft(null);
      setLogOpen(false);
      toast.success("Day saved");
    },
  });

  function submitSave() {
    // Pin what is shown to what is sent: a background read of the committed day must not
    // re-prefill the locked fields away from the frozen whole-day body.
    setDraft({ ...form });
    const capturedBody = (() => {
      return {
        member_id: activeMember,
        logged_on: date,
        flow: form.flow,
        symptoms: form.symptoms,
        mood: form.mood,
        notes: form.notes.trim() || null,
        // Convert the entered value back to °C for storage (the schema bound is in °C).
        bbt: form.bbt.trim()
          ? metricValueOrNull("temperature",parseNumber(form.bbt)!,tempUnitLabel(),"°C")
          : null,
        lh_test: form.lh_test,
        cervical_mucus: form.cervical_mucus,
        sexual_activity: form.sexual_activity,
        // An "off" nobody chose is left out: the server applies the setting as it is at save time.
        exclude_from_processing: form.exclude_from_processing ?? (familyDefault.defaultPrivate || undefined),
        expected_updated_at: form.revision,
        // Only the confirmation leads here for a damaged day.
        ...(form.damaged ? { replace_unreadable: true } : {}),
      };
    })();
    save.correct(capturedBody);
    void save.submit(capturedBody);
  }
  // While a save has no confirmed answer the form shows what that save sent.
  const keepPrivate = save.editsLocked && save.snapshot
    ? !!save.snapshot.body.exclude_from_processing
    : form.exclude_from_processing ?? familyDefault.defaultPrivate;
  // Deleting a day is irreversible and the trash icon is the only visible affordance on every
  // Recent-entries row, so it asks first — `pendingDelete` holds the day awaiting confirmation.
  const [pendingDelete, setPendingDelete] = useState<CycleLog | null>(null);
  const [askReplace, setAskReplace] = useState(false);
  const del = useMutation({
    mutationFn: async (day: { id: string; updated_at: string | null }) => {
      // The form was filled before any day was saved: the person has not seen this one.
      if (!day.updated_at) throw new ApiError(409, CYCLE_DAY_DELETE_CONFLICT, { code: "cycle_day_conflict" }, true);
      return api.deleteCycle(familyId!, { id: day.id, updated_at: day.updated_at });
    },
    onSuccess: () => {
      setPendingDelete(null);
      toast.success("Entry removed");
    },
    onSettled: (_done, error, day) => {
      const changed = isCycleDayConflict(error);
      // Nothing was deleted: show the day as it is saved now, for the person to review first. The
      // list's question was about the version before, so it closes. The form resets, also after a
      // delete, only while it still shows this day: it holds that version's revision.
      if (changed && pendingDelete) {
        setPendingDelete(null);
        toast.error(CYCLE_DAY_DELETE_CONFLICT);
      }
      if ((changed || !error) && day.id === current?.id) setDraft(null);
      if (changed || deleteLanded(error)) void qc.invalidateQueries({ queryKey: ["cycle", familyId] });
    },
  });
  const deleteError = deleteFailure(del.error, "Could not delete this day. Try again.");
  // Nothing is typed into a day that is being cleared: a refusal shows the saved day in its place.
  const clearingDay = del.isPending && del.variables?.id === current?.id;

  const [customSymptom, setCustomSymptom] = useState("");
  function addCustomSymptom() {
    const s = customSymptom.trim().toLowerCase();
    if (!s) return;
    if (!form.symptoms.includes(s)) setForm({ symptoms: [...form.symptoms, s] });
    setCustomSymptom("");
  }

  function toggleSymptom(s: string) {
    setForm({
      symptoms: form.symptoms.includes(s)
        ? form.symptoms.filter((x) => x !== s)
        : [...form.symptoms, s],
    });
  }

  const recentEntries = (
    <SectionCard label={intimacyOnly ? "Intimacy days" : "Recent entries"}>
      {logs.length === 0 ? (
        <EmptyState
          title={intimacyOnly ? "No intimacy days yet" : "No entries yet"}
          description={intimacyOnly ? "Use Log intimacy to record a day. Entries are saved here, and never included in reports or shares." : "Log a day above to get started."}
        />
      ) : (
        <DividedList>
          {(intimacyOnly ? logs : logs.slice(0, 20)).map((l) => (
            <div key={l.id} className="flex items-center justify-between gap-3 py-2.5">
              <button className="min-w-0 flex-1 text-left" disabled={intimacyOnly} onClick={() => openLogger(l.logged_on)}>
                <div className="flex flex-wrap items-center gap-1.5">
                  <p className="text-sm font-semibold">
                    {formatDate(l.logged_on, { month: "short", day: "numeric", year: "numeric" })}
                  </p>
                  {l.flow && (
                    <Badge variant="outline" className="border-clay/50 text-clay">
                      {FLOW_LABEL[l.flow as Flow]}
                    </Badge>
                  )}
                  {l.mood && <Badge variant="outline">{l.mood}</Badge>}
                  {l.bbt != null && (
                    <Badge variant="outline">
                      {tidyNumber(metricValueOrNull("temperature",l.bbt,"°C",tempUnitLabel())!)}{" "}
                      {tempUnitLabel()}
                    </Badge>
                  )}
                  {l.lh_test && (
                    <Badge variant="outline">
                      {l.lh_test === "positive" ? "LH +" : "LH −"}
                    </Badge>
                  )}
                  {l.cervical_mucus && (
                    <Badge variant="outline">{MUCUS_LABEL[l.cervical_mucus]}</Badge>
                  )}
                  {/* Intercourse was writable but never readable back — you could log it
                      and then only see it again by reopening that day's dialog. It's a
                      fertility signal people log precisely to read against the window. */}
                  {l.sexual_activity && l.sexual_activity !== "none" && (
                    <Badge variant="outline">{ACTIVITY_LABEL[l.sexual_activity]}</Badge>
                  )}
                  {l.exclude_from_processing && (
                    <Badge variant="outline" className="border-plum/50 text-plum">
                      <Lock className="size-3" aria-hidden /> Private
                    </Badge>
                  )}
                </div>
                {l.unreadable && <p className="text-xs italic text-muted-foreground">{unreadableNote(l)}</p>}
                {((l.symptoms?.length ?? 0) > 0 || l.notes) && (
                  <p className="truncate text-xs text-muted-foreground">
                    {[l.symptoms?.length ? l.symptoms.join(", ") : null, l.notes]
                      .filter(Boolean)
                      .join(" · ")}
                  </p>
                )}
              </button>
              {/* The Intimacy list deletes only a damaged day: any other holds more than it shows. */}
              {(intimacyOnly ? l.unreadable === "damaged" : l.unreadable !== "locked") && <WriteGate>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label="Delete entry"
                  disabled={del.isPending}
                  onClick={() => { del.reset(); setPendingDelete(l); }}
                >
                  <Trash2 />
                </Button>
              </WriteGate>}
            </div>
          ))}
        </DividedList>
      )}
    </SectionCard>
  );

  const deleteDialog = (
    <ConfirmDialog
      open={pendingDelete !== null}
      onOpenChange={(o) => { if (!o) { setPendingDelete(null); del.reset(); } }}
      error={deleteError}
      title="Delete this day?"
      description={
        pendingDelete?.unreadable
          ? CYCLE_DAMAGED_DELETE
          : pendingDelete
          ? `Everything logged on ${formatDate(pendingDelete.logged_on, {
              month: "short",
              day: "numeric",
              year: "numeric",
            })} — flow, symptoms, mood, temperature and fertility notes — is removed. This can't be undone.`
          : undefined
      }
      confirmLabel="Delete day"
      destructive
      loading={del.isPending}
      onConfirm={() => pendingDelete && del.mutate(pendingDelete)}
    />
  );

  if (!activeUnit) return <LoadingScreen />;

  if (intimacyOnly) {
    return (
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-3">
          <h1 ref={routeHeading} tabIndex={-1} className="font-serif text-[30px] font-semibold">Intimacy</h1>
          <span className="flex-1" />
          {intimacyMember && (
            <WriteGate>
              <Button onClick={() => setIntimacyOpen(true)}>
                <Plus /> Log intimacy
              </Button>
            </WriteGate>
          )}
        </div>
        <p className="text-sm text-muted-foreground">Your logged intimacy days.</p>
        {logsQ.isPending ? <Spinner /> : logsQ.isError ? (
          <EmptyState title="Couldn't load your intimacy history" action={
            <Button variant="outline" onClick={() => logsQ.refetch()}>Try again</Button>
          } />
        ) : recentEntries}
        {intimacyMember && (
          <LogIntimacyDialog familyId={activeUnit.id} member={intimacyMember} open={intimacyOpen} onOpenChange={setIntimacyOpen} />
        )}
        {deleteDialog}
      </div>
    );
  }

  return (
    <div className="">
      {/* Clean header matching the design: title + "Log today". */}
      <div className="mb-[18px] flex flex-wrap items-center gap-3">
        <h1 ref={routeHeading} tabIndex={-1} className="font-serif text-[30px] font-semibold leading-none tracking-tight">Cycle</h1>
        <span className="flex-1" />
        <WriteGate>
          <Button onClick={() => openLogger(todayIso())}>
            <Plus /> Log today
          </Button>
        </WriteGate>
      </div>

      {/* A failed fetch used to yield logs=[] — indistinguishable from a new user — so someone
          with years of history was shown the "start tracking your cycle" upsell over their own
          data. And `isPending` never resolves while the query is disabled (no members yet), so
          that case gets its own branch instead of an eternal spinner. */}
      {!activeMember && !members.isPending ? (
        <EmptyState
          title="No one to track yet"
          description="Add a person to this space, then come back to log a cycle for them."
        />
      ) : logsQ.isPending || !activeMember ? (
        <Spinner />
      ) : logsQ.isError ? (
        <EmptyState
          title="Couldn't load your cycle"
          description="Your entries are safe — we just couldn't fetch them."
          action={
            <Button variant="outline" onClick={() => logsQ.refetch()}>
              Try again
            </Button>
          }
        />
      ) : (
        <div className="space-y-4">
          {/* Status ring + insights + BBT. With no data yet, the same layout is filled with
              dummy values, blurred, behind a "log your first day" prompt. */}
          {(() => {
            // Sample data makes no claim about anyone, but it is only for someone with nothing to
            // show, and until the pregnancies are known we can't tell who that is.
            const real = hasData || isPregnant;
            const gate = real ? cycle.options : cycle.pregnancies;
            if (!real && gate.state !== "known") {
              return <CycleStatusUnknown logs={logs} cycle={cycle} />;
            }
            const top = (
              <div className="grid items-start gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr))]">
                {gate.state === "known" ? (
                  <CurrentStatus stats={displayStats} />
                ) : (
                  <CycleStatusUnknown logs={logs} cycle={cycle} />
                )}
                <div className="flex flex-col gap-4">
                  {gate.state === "known" && <CycleInsights stats={displayStats} />}
                  {displayBbt.length >= 2 && (
                    <SectionCard
                      label="Basal body temperature"
                      action={
                        hasData && stats.lastPeriodStart ? (
                          <TimeRangeChips
                            value={bbtSel}
                            onChange={setBbtSel}
                            presets={[
                              { key: "recent", label: "Last 2 cycles" },
                              { key: "cycle", label: "This cycle" },
                              { key: "all", label: "All" },
                            ]}
                          />
                        ) : undefined
                      }
                    >
                      {bbtSel.preset === "custom" && chartedBbt.length < 2 ? (
                        <p className="py-6 text-center text-sm text-muted-foreground">
                          No readings in this range.
                        </p>
                      ) : (
                        <MeasurementChart
        spokenTrend
                          data={chartedBbt}
                          refLow={null}
                          refHigh={null}
                          showControls={false}
                          yLabel={`BBT (${tempUnitLabel()})`}
                          // The signal is a ~0.3 °C step. Auto-scaling to the data made an
                          // axis narrower than that, so ordinary measurement noise filled the
                          // plot and read as wild swings. Never show less than this span.
                          minSpan={tempUnitLabel() === "°F" ? 1.5 : 0.8}
                          // Match the rest of this page ("Aug 24, 2026"), not the numeric
                          // default — the same date showed up two ways on one screen.
                          dateOpts={{ month: "short", day: "numeric", year: "numeric" }}
                        />
                      )}
                      <p className="mt-2 text-xs text-muted-foreground">
                        A sustained rise of about{" "}
                        {tempUnitLabel() === "°F" ? "0.5°F" : "0.3°C"} usually follows ovulation —
                        the biphasic pattern confirms ovulation has occurred (it doesn't predict
                        it in advance).
                        {stats.ovulationConfirmed && (
                          <>
                            {" "}
                            Your chart shows that shift, so ovulation is marked as confirmed on{" "}
                            {formatDate(stats.ovulationConfirmed, {
                              month: "short",
                              day: "numeric",
                            })}
                            .
                          </>
                        )}
                      </p>
                    </SectionCard>
                  )}
                </div>
              </div>
            );
            if (real) return top;
            // A male member has no cycle to market: a quiet empty state, not the upsell.
            const person = members.data?.find((m) => m.id === activeMember);
            if (person?.sex === "male") {
              const first = person.display_name.trim().split(/\s+/)[0];
              return (
                <EmptyState
                  icon={<DropletIcon />}
                  title={`No cycle data for ${first}`}
                  description={`Cycle tracking is for people who menstruate. Use the person switcher in the header to change who's shown — or log a day here if you still want to track for ${first}.`}
                  action={
                    <WriteGate>
                      <Button variant="outline" onClick={() => openLogger(todayIso())}>
                        <Plus /> Log a day
                      </Button>
                    </WriteGate>
                  }
                />
              );
            }
            return (
              <BlurredPreview
                icon={<DropletIcon />}
                title="Start tracking your cycle"
                description="Log your first period day and DossierMD charts your phases, predicts your next period and fertile window, and surfaces symptom patterns — like the preview behind this."
                action={
                  <WriteGate>
                    <Button onClick={() => openLogger(todayIso())}>
                      <Plus /> Log your first day
                    </Button>
                  </WriteGate>
                }
                sample={top}
              />
            );
          })()}

          {/* Day-logger modal (the design's "Log today" dialog) + the calendar below. */}
          <QuickActionRouteScope><GuardedDialog open={logOpen} onOpenChange={setLogOpen} writes={[save]}>
            {/* pb-0: the sticky save footer supplies the bottom inset, so it can sit flush
                against the dialog edge (a padded parent would cap the sticky range short). */}
            <DialogContent className="pb-0">
              <DialogHeader>
                <DialogTitle className="font-serif text-lg font-semibold">
                  {canEdit || user?.is_demo ? "Log " : ""}
                  {formatDate(date, { weekday: "short", month: "short", day: "numeric" })}
                </DialogTitle>
                {members.data && members.data.length > 1 && members.data.find((m) => m.id === activeMember) && (
                  <DialogDescription>
                    For {members.data.find((m) => m.id === activeMember)?.display_name}.
                  </DialogDescription>
                )}
              </DialogHeader>
              <fieldset disabled={save.editsLocked || clearingDay} aria-describedby={saveErrorId} className={cn("space-y-4", !(canEdit || user?.is_demo) && "pb-6")}>
              <Field label="Date" htmlFor="cy-date">
                <Input
                  id="cy-date"
                  type="date"
                  value={date}
                  max={todayIso()}
                  onChange={(e) => selectDay(e.target.value)}
                />
              </Field>
              {dayUnread && (olderDayQ.isError ? (
                <div className="space-y-2">
                  <FormError message={CYCLE_DAY_UNREAD} />
                  <Button type="button" variant="outline" size="sm" onClick={() => void olderDayQ.refetch()}>
                    {LOAD_CYCLE_DAY_AGAIN}
                  </Button>
                </div>
              ) : <Spinner />)}
              {current?.unreadable && (
                <p role="alert" className="rounded-md border border-border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
                  {unreadableNote(current)}
                </p>
              )}
              {/* A viewer can still change the date and read a day again, both above. */}
              <fieldset disabled={dayUnread || dayLocked || !(canEdit || user?.is_demo)} className="space-y-4">
              <div>
                <p className="mb-1.5 text-sm font-medium">Flow</p>
                <ChoiceChipGroup
                  label="Flow"
                  value={form.flow ?? "none"}
                  onChange={(v) => setForm({ flow: v === "none" ? null : (v as Flow) })}
                  options={[
                    { value: "none", label: "None" },
                    ...FLOW_OPTIONS.map((f) => ({ value: f, label: FLOW_LABEL[f] })),
                  ]}
                />
              </div>
              <div>
                <p className="mb-1.5 text-sm font-medium" id="cy-symptoms-label">
                  Symptoms
                </p>
                <div className="flex flex-wrap gap-1.5" aria-labelledby="cy-symptoms-label">
                  {/* The curated list plus anything this person has actually logged before —
                      Episodes keeps its kind list open for the same reason: a fixed 17 can't
                      cover what people track. */}
                  {[
                    ...COMMON_SYMPTOMS,
                    ...form.symptoms.filter((s) => !COMMON_SYMPTOMS.includes(s)),
                  ].map((s) => (
                    <ChoiceChip
                      key={s}
                      selected={form.symptoms.includes(s)}
                      onToggle={() => toggleSymptom(s)}
                    >
                      {s}
                    </ChoiceChip>
                  ))}
                </div>
                <div className="mt-2 flex gap-2">
                  <Input
                    aria-label="Add another symptom"
                    placeholder="Something else…"
                    value={customSymptom}
                    maxLength={40}
                    onChange={(e) => setCustomSymptom(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        addCustomSymptom();
                      }
                    }}
                    className="h-9 flex-1"
                  />
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={!customSymptom.trim()}
                    onClick={addCustomSymptom}
                  >
                    Add
                  </Button>
                </div>
              </div>
              <div>
                <p className="mb-1.5 text-sm font-medium">Mood</p>
                <ChoiceChipGroup
                  label="Mood"
                  value={form.mood ?? "none"}
                  onChange={(v) => setForm({ mood: v === "none" ? null : v })}
                  options={[
                    { value: "none", label: "None" },
                    ...COMMON_MOODS.map((m) => ({ value: m, label: m })),
                  ]}
                />
              </div>
              {/* Fertility-awareness (TTC + ovulation confirmation) — collapsed by default so
                  Save stays in reach; opens when the selected day already has fertility data so
                  existing values are never hidden. Keyed by the day and its read, so switching days
                  or a day landing re-evaluates. */}
              <Disclosure
                key={`${date}|${dayUnread}`}
                label="Fertility & temperature (optional)"
                defaultOpen={Boolean(
                  form.bbt || form.lh_test || form.cervical_mucus || form.sexual_activity,
                )}
              >
                <div className="flex flex-wrap items-end gap-3">
                  <DecimalInput label={`Basal temp (${tempUnitLabel()})`} id="cy-bbt" value={form.bbt} onChange={(raw) => setForm({ bbt: raw })} error={invalidBbt ? "Enter a number." : undefined} className="w-28" />
                  <div>
                    <p className="mb-1.5 text-sm font-medium">Ovulation (LH) test</p>
                    <ChoiceChipGroup
                      label="Ovulation (LH) test"
                      value={form.lh_test ?? "none"}
                      onChange={(v) =>
                        setForm({ lh_test: v === "none" ? null : (v as "positive" | "negative") })
                      }
                      options={[
                        { value: "none", label: "None" },
                        { value: "positive", label: "Positive" },
                        { value: "negative", label: "Negative" },
                      ]}
                    />
                  </div>
                </div>
                <div>
                  <p className="mb-1.5 text-sm font-medium">Cervical mucus</p>
                  <ChoiceChipGroup
                    label="Cervical mucus"
                    value={form.cervical_mucus ?? "none"}
                    onChange={(v) =>
                      setForm({ cervical_mucus: v === "none" ? null : (v as CervicalMucus) })
                    }
                    options={[
                      { value: "none", label: "None" },
                      ...MUCUS_OPTIONS.map((m) => ({ value: m, label: MUCUS_LABEL[m] })),
                    ]}
                  />
                </div>
                <div>
                  <p className="mb-1.5 text-sm font-medium">Sex</p>
                  <ChoiceChipGroup
                    label="Sex"
                    value={form.sexual_activity ?? "none"}
                    onChange={(v) =>
                      setForm({ sexual_activity: v === "none" ? null : (v as SexualActivity) })
                    }
                    options={ACTIVITY_OPTIONS.map((a) => ({ value: a, label: ACTIVITY_LABEL[a] }))}
                  />
                </div>
              </Disclosure>
              {/* "Keep private" — the same Tier-2 opt-out medications have. A private day is
                  filtered from the physician report, the caregiver digest and the assistant's
                  context; it still rides your own archive. */}
              <label className="flex items-start gap-2.5 rounded-xl border bg-card px-3 py-2.5">
                <input
                  type="checkbox"
                  className="mt-0.5 size-4 shrink-0 accent-primary"
                  checked={keepPrivate}
                  disabled={!privacyReady}
                  onChange={(e) => setForm({ exclude_from_processing: e.target.checked })}
                />
                <span className="min-w-0">
                  <span className="flex items-center gap-1.5 text-sm font-medium">
                    <Lock className="size-3.5" aria-hidden /> Keep this day private
                  </span>
                  <span className="mt-0.5 block text-xs text-muted-foreground">
                    Excluded from shared reports, the caregiver digest and the assistant. Still
                    yours, and still in your own backups and exports.
                  </span>
                </span>
              </label>
              <Field label="Notes" htmlFor="cy-notes">
                <Textarea
                  id="cy-notes"
                  rows={2}
                  value={form.notes}
                  onChange={(e) => setForm({ notes: e.target.value })}
                />
              </Field>
              {/* Sticky footer: DialogContent is the p-6 overflow-auto scroll container, so the
                  save/clear block pins to its bottom edge (negative margins bleed to the edges)
                  and never scrolls out of reach. Sticky wrapper OUTSIDE the WriteGate so the
                  demo-mode wrapper sits inside it (block mode keeps the buttons full-width). */}
              {/* Viewers get no save controls — skip the strip entirely so they don't see an
                  empty sticky footer (WriteGate would render null inside it). */}
              {(canEdit || user?.is_demo) ? (
              <div className="sticky bottom-0 -mx-6 space-y-2 border-t bg-card px-6 py-3">
                <WriteGate block className="space-y-2">
                  <Button className="w-full" onClick={() => { if (invalidBbt) return; if (form.damaged) setAskReplace(true); else submitSave(); }} disabled={invalidBbt || save.busy || !privacyReady}>
                    {save.busy && <Spinner className="size-4 text-primary-foreground" />}
                    {form.damaged ? JOURNAL_UNREADABLE_COPY.replaceConfirm : current ? "Update entry" : "Save entry"}
                  </Button>
                  {current && (
                    <Button
                      variant="ghost"
                      size="sm"
                      className="w-full"
                      disabled={del.isPending}
                      onClick={() => {
                        if (current.unreadable) { del.reset(); setPendingDelete(current); }
                        else del.mutate({ id: current.id, updated_at: form.revision });
                      }}
                    >
                      {del.isPending ? <Spinner className="size-4" /> : <Trash2 className="size-4" />} Clear this day
                    </Button>
                  )}
                  {!pendingDelete && del.variables?.id === current?.id && <FormError message={deleteError} />}
                </WriteGate>
              </div>
              ) : (
                <p className="text-xs text-muted-foreground">
                  View-only access — ask a family owner or admin to make changes.
                </p>
              )}
              </fieldset>
              </fieldset>
              <FormWriteError id={saveErrorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
            </DialogContent>
          </GuardedDialog></QuickActionRouteScope>

          {hasData && (
            <CycleCalendar
              logByDay={logByDay}
              stats={stats}
              selected={date}
              onSelect={openLogger}
            />
          )}

          {hasData && (
            <WriteGate>
              <CycleReminderCard familyId={familyId!} memberId={activeMember} />
            </WriteGate>
          )}

          <WriteGate>
            <CycleSettingsCard familyId={familyId!} memberId={activeMember} />
          </WriteGate>

          {patterns.length > 0 && (
            <SectionCard label="Symptom patterns by phase">
              <PhasePatterns patterns={patterns} phases={patternPhases(stats)} />
            </SectionCard>
          )}

          {/* Recent log — only once there are entries (first-run shows the prompt instead). */}
          {hasData && recentEntries}

          <p className="text-xs text-muted-foreground">
            Predictions are estimates from your logged history, not medical advice or contraception
            guidance. Cycles vary — consult a clinician with any concerns.
          </p>
        </div>
      )}

      {deleteDialog}

      <ConfirmDialog
        open={askReplace && form.damaged}
        onOpenChange={setAskReplace}
        destructive
        title={JOURNAL_UNREADABLE_COPY.replaceTitle}
        description={JOURNAL_UNREADABLE_COPY.replaceBody}
        confirmLabel={JOURNAL_UNREADABLE_COPY.replaceConfirm}
        loading={save.busy}
        onConfirm={() => {
          setAskReplace(false);
          submitSave();
        }}
      />
    </div>
  );
}

/** A serif insight stat — big Newsreader number with a muted unit + caption (reference's
 *  "Insights · N cycles" 2×2). */
function SerifStat({
  value,
  unit,
  label,
  tone,
}: {
  value: React.ReactNode;
  unit?: string;
  label: string;
  tone?: "sage";
}) {
  return (
    <div>
      <p
        className={cn(
          "font-serif text-[22px] font-semibold leading-none tabular-nums",
          tone === "sage" && "text-sage",
        )}
      >
        {value}
        {unit && <span className="font-sans text-xs font-medium text-ink-3"> {unit}</span>}
      </p>
      <p className="mt-1 text-[11px] font-medium text-muted-foreground">{label}</p>
    </div>
  );
}

function CycleInsights({ stats }: { stats: CycleStats }) {
  if (stats.completedCycles === 0) {
    return (
      <SectionCard label="Insights">
        <p className="text-sm text-muted-foreground">
          Log a few periods and your average cycle length, period length and predictions will appear
          here.
        </p>
      </SectionCard>
    );
  }
  const regularity =
    stats.regularity === "regular"
      ? "Regular"
      : stats.regularity === "irregular"
        ? "Irregular"
        : "—";
  return (
    <SectionCard label={`Insights · ${stats.completedCycles} cycles`}>
      <div className="grid grid-cols-2 gap-x-2.5 gap-y-4">
        <SerifStat value={stats.avgCycleLength ?? "—"} unit="days" label="Avg cycle" />
        <SerifStat value={stats.avgPeriodLength ?? "—"} unit="days" label="Avg period" />
        <SerifStat
          value={regularity}
          label="Regularity"
          tone={stats.regularity === "regular" ? "sage" : undefined}
        />
        <SerifStat
          value={
            stats.cycleLengthRange
              ? `${stats.cycleLengthRange[0]}–${stats.cycleLengthRange[1]}`
              : "—"
          }
          label="Range"
        />
      </div>
    </SectionCard>
  );
}

/** A recurring "log your cycle" reminder — a daily calendar event (event_type "cycle") that
 *  self-clears once you've logged that day (decoupled, like the sleep reminder). */
function CycleReminderCard({ familyId, memberId }: { familyId: string; memberId: string }) {
  const errorId = `event-create-error-${useId()}`;
  useFormatPreferences();
  const qc = useQueryClient();
  const [time, setTime] = useState("20:00");
  const events = useQuery({
    // The ones turned off too: a second one is never offered beside them.
    queryKey: ["events", familyId, memberId, "with-off"],
    queryFn: () => api.listEvents(familyId, { member_id: memberId, include_off: true }),
    enabled: !!familyId && !!memberId,
  });
  const reminders = (events.data ?? []).filter(
    (e) => e.event_type === "cycle" && e.status === "scheduled",
  );
  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["events", familyId] });
    qc.invalidateQueries({ queryKey: ["notifications", familyId] });
  };
  // A retry after a lost response replays the first create instead of arming a
  // second daily reminder. The card stays mounted across a person switch, so the key follows its
  // target (see SleepReminderCard in SleepPage.tsx).
  const eventBody = (): Schemas["EventCreate"] => ({
          member_id: memberId,
          event_type: "cycle", reminder_days_before: 0,
          title: "Log your cycle",
          scheduled_for: todayIso(),
          scheduled_time: time,
          timezone: eventTimezone(time),
          recurrence_interval: 1,
          recurrence_unit: "day",
        });
  const create = useFormWrite<Schemas["EventCreate"], Awaited<ReturnType<typeof api.createEvent>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "/events" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createEvent(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => {
      invalidate();
      toast.success("Cycle reminder set");
    },
  });
  const submitEvent = () => { const body = eventBody(); create.correct(body); void create.submit(body); };
  const remove = useMutation({
    mutationFn: (id: string) => api.deleteEvent(familyId, id),
    onSuccess: () => {
      toast.success("Reminder cleared");
    },
    onSettled: (_done, error) => { if (deleteLanded(error)) invalidate(); },
  });

  return (
    <SectionCard
      label={
        <span className="inline-flex items-center gap-1.5">
          <AlarmClock className="size-3.5" /> Daily reminder
        </span>
      }
    >
      <FormWriteError id={errorId} write={create} onRetry={create.retry} onStartNewAfterReview={create.startNewAfterReview} />
      {reminders.length > 0 ? (
        <div className="space-y-2">
          {reminders.map((r) => (
            <div
              key={r.id}
              className="flex items-center justify-between gap-3 rounded-md border bg-card px-3 py-2"
            >
              <span className="text-sm">
                Daily{r.scheduled_time ? ` at ${eventTimeLabel(r)}` : ""} — “Log your cycle”{r.remind === false ? " · off" : ""}
              </span>
              <span className="ml-auto"><TurnOnReminder familyId={familyId} event={r} /></span>
              <Button variant="ghost" size="sm" disabled={remove.isPending} onClick={() => remove.mutate(r.id)}>
                {remove.isPending && remove.variables === r.id && <Spinner className="size-4" />}
                Clear
              </Button>
            </div>
          ))}
          {/* Only while the reminder it is about is still listed. */}
          {reminders.some((r) => r.id === remove.variables) && (
            <FormError message={deleteFailure(remove.error, "Could not clear the reminder. Try again.")} />
          )}
        </div>
      ) : (
        <fieldset disabled={create.editsLocked} aria-describedby={create.error ? errorId : undefined} className="flex flex-wrap items-end gap-2">
          <Field label="Time" htmlFor="cy-rem-time">
            <Input
              id="cy-rem-time"
              type="time"
              value={time}
              onChange={(e) => setTime(e.target.value)}
              className="w-auto"
            />
          </Field>
          <Button onClick={() => submitEvent()} disabled={create.editsLocked}>
            {create.busy && <Spinner className="size-4 text-primary-foreground" />}
            Remind me daily
          </Button>
        </fieldset>
      )}
      <p className="mt-2 text-xs text-muted-foreground">
        We'll nudge you to log each day; the reminder clears itself once you've logged that day.
      </p>
    </SectionCard>
  );
}

/** Expected typical cycle/period length — seeds predictions before enough cycles are logged
 *  to measure the real averages. Tier-0 (guidance numbers, like a metric reference range). */
function CycleSettingsCard({ familyId, memberId }: { familyId: string; memberId: string }) {
  const qc = useQueryClient();
  const prefQ = useQuery({
    queryKey: ["cycle-preference", familyId, memberId],
    queryFn: () => api.getCyclePreference(familyId, memberId),
    enabled: !!familyId && !!memberId,
  });
  const [cycle, setCycle] = useState("");
  const [period, setPeriod] = useState("");
  const [suppresses, setSuppresses] = useState(false);
  // Seed the inputs once the saved values load (empty string = no override).
  useEffect(() => {
    setCycle(prefQ.data?.expected_cycle_length?.toString() ?? "");
    setPeriod(prefQ.data?.expected_period_length?.toString() ?? "");
    setSuppresses(prefQ.data?.suppresses_ovulation ?? false);
  }, [
    prefQ.data?.expected_cycle_length,
    prefQ.data?.expected_period_length,
    prefQ.data?.suppresses_ovulation,
  ]);

  const save = useMutation({
    mutationFn: () =>
      api.setCyclePreference(familyId, memberId, {
        expected_cycle_length: cycle.trim() ? Number(cycle) : null,
        expected_period_length: period.trim() ? Number(period) : null,
        suppresses_ovulation: suppresses,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["cycle-preference", familyId, memberId] });
      toast.success("Saved");
    },
    onError: (e) => toast.error(e instanceof ApiError ? e.message : "Could not save."),
  });

  return (
    <SectionCard label="Expected cycle length">
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Cycle length (days)" htmlFor="cy-exp-cycle">
          <Input
            id="cy-exp-cycle"
            type="number"
            min={15}
            max={90}
            placeholder="e.g. 28"
            value={cycle}
            onChange={(e) => setCycle(e.target.value)}
            className="w-28"
          />
        </Field>
        <Field label="Period length (days)" htmlFor="cy-exp-period">
          <Input
            id="cy-exp-period"
            type="number"
            min={1}
            max={15}
            placeholder="e.g. 5"
            value={period}
            onChange={(e) => setPeriod(e.target.value)}
            className="w-28"
          />
        </Field>
        <Button onClick={() => save.mutate()} disabled={save.isPending}>
          {save.isPending && <Spinner className="size-4 text-primary-foreground" />}
          Save
        </Button>
      </div>
      <p className="mt-2 text-xs text-muted-foreground">
        Used to predict your next period and fertile window from your very first logged cycle.
        Once you've logged a few cycles, your measured average takes over. Leave blank to use the
        28-day default.
      </p>
      {/* Ovulation-suppressing contraception. Asked, never inferred from your medication list:
          deriving contraception use from a supplement name is exactly the inference the
          reproductive threat model refuses to make. */}
      <label className="mt-3 flex items-start gap-2.5 border-t pt-3">
        <input
          type="checkbox"
          className="mt-0.5 size-4 shrink-0 accent-primary"
          checked={suppresses}
          onChange={(e) => setSuppresses(e.target.checked)}
        />
        <span className="min-w-0">
          <span className="text-sm font-medium">
            My contraception stops ovulation
          </span>
          <span className="mt-0.5 block text-xs text-muted-foreground">
            For a continuous pill, hormonal IUD or implant. Periods and symptoms are still
            tracked; the fertile window and ovulation day are hidden, because there isn't one to
            predict. Remember to press Save.
          </span>
        </span>
      </label>
    </SectionCard>
  );
}

const PHASE_BAR_COLOR: Record<Phase, string> = {
  menstrual: "bg-clay",
  follicular: "bg-steel",
  fertile: "bg-primary",
  luteal: "bg-ochre",
  late: "bg-clay",
  pregnancy: "bg-plum",
  postpartum: "bg-plum",
  unknown: "bg-muted",
};

function PhasePatterns({ patterns, phases }: { patterns: SymptomPattern[]; phases: Phase[] }) {
  const shown = patterns.slice(0, 8);
  // Bar LENGTH encodes how often the symptom occurs, scaled to the most frequent one; the
  // phase split rides inside that length. Normalising every bar to 100% made a 14-day symptom
  // and a 4-day symptom identical, so the chart implied everything was equally common.
  const busiest = Math.max(1, ...shown.map((p) => p.total));
  return (
    <div className="space-y-3">
      {shown.map((p) => {
        // Per-phase counts belong in the accessible name, not only a hover title.
        const breakdown = phases
          .filter((ph) => p.byPhase[ph] > 0)
          .map((ph) => `${PHASE_LABEL[ph]} ${p.byPhase[ph]}`)
          .join(", ");
        return (
          <div key={p.symptom}>
            <div className="mb-1 flex items-center justify-between text-sm">
              <span className="capitalize">{p.symptom}</span>
              <span className="text-xs text-muted-foreground">
                {p.total} day{p.total === 1 ? "" : "s"}
                {p.topPhase ? ` · mostly in ${PHASE_LABEL[p.topPhase].toLowerCase()}` : ""}
              </span>
            </div>
            <div className="h-2 overflow-hidden rounded-full bg-muted">
              <div
                className="flex h-full"
                style={{ width: `${(p.total / busiest) * 100}%` }}
                role="img"
                aria-label={`${p.symptom}: ${p.total} days — ${breakdown}`}
              >
                {phases.map((ph) => {
                  const w = p.total ? (p.byPhase[ph] / p.total) * 100 : 0;
                  return w > 0 ? (
                    <div
                      key={ph}
                      className={cn("h-full", PHASE_BAR_COLOR[ph])}
                      style={{ width: `${w}%` }}
                    />
                  ) : null;
                })}
              </div>
            </div>
          </div>
        );
      })}
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted-foreground">
        {phases.map((ph) => (
          <span key={ph} className="inline-flex items-center gap-1">
            <span className={cn("size-2 rounded-full", PHASE_BAR_COLOR[ph])} /> {PHASE_LABEL[ph]}
          </span>
        ))}
      </div>
    </div>
  );
}

/** In place of the status card while the pregnancies or cycle settings aren't known.
 *  TWIN: Android `ui/CycleScreen.kt` / iOS `Screens/CycleScreen.swift`, same copy. */
function CycleStatusUnknown({
  logs,
  cycle,
}: {
  logs: CycleLog[];
  cycle: ReturnType<typeof useCycleOptions>;
}) {
  useFormatPreferences();
  if (cycle.options.state !== "unavailable") return <Spinner />;
  // The day count needs no settings. It does need the pregnancies: there is no cycle day during
  // one, or after it until a period.
  const dayOnly =
    cycle.pregnancies.state === "known"
      ? analyzeCycles(logs, undefined, cycleOptionsFor(cycle.pregnancies.value, null))
      : null;
  return (
    <SectionCard className="space-y-2">
      {dayOnly?.currentCycleDay != null && dayOnly.lastPeriodStart && (
        <p className="text-sm text-muted-foreground">
          Day {dayOnly.currentCycleDay}. Your last logged period started{" "}
          {formatDate(dayOnly.lastPeriodStart)}.
        </p>
      )}
      <PollReadError
        message="Your pregnancies or cycle settings could not be loaded, so the current phase and next-period prediction are not shown."
        onRetry={cycle.retry}
        checking={cycle.checking}
      />
    </SectionCard>
  );
}

/** The cycle-day ring: a phase-coloured donut (period/follicular/fertile/luteal sized by the
 *  user's average cycle), a marker at today's cycle day, the phase chip, and next-period /
 *  fertile-window readouts — the reference's hero. */
function CurrentStatus({ stats }: { stats: CycleStats }) {
  useFormatPreferences();
  if (stats.phase === "pregnancy") {
    return (
      <SectionCard className="flex flex-col items-center justify-center gap-3 text-center">
        <span
          className={cn(
            "inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-[12.5px] font-semibold",
            PHASE_CHIP.pregnancy,
          )}
        >
          {PHASE_LABEL.pregnancy}
        </span>
        <p className="max-w-xs py-2 text-sm text-muted-foreground">
          Period and fertile-window predictions are paused during pregnancy. Track your pregnancy
          on the Pregnancy page; cycle predictions resume once it ends.
        </p>
      </SectionCard>
    );
  }

  if (stats.phase === "postpartum") {
    return (
      <SectionCard className="flex flex-col items-center justify-center text-center">
        <span
          className={cn(
            "inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-[12.5px] font-semibold",
            PHASE_CHIP.postpartum,
          )}
        >
          {PHASE_LABEL.postpartum}
        </span>
        <p className="max-w-xs py-2 text-sm text-muted-foreground">
          Predictions are paused until your first period after the birth. Cycles often take
          months to return, especially while breastfeeding. Log a period day and your cycle
          picks up from there.
        </p>
      </SectionCard>
    );
  }

  if (!stats.lastPeriodStart) {
    return (
      <SectionCard className="flex items-center justify-center">
        <p className="py-6 text-center text-sm text-muted-foreground">
          Log your most recent period (set the flow on its days) to see your current cycle day,
          phase and next-period prediction.
        </p>
      </SectionCard>
    );
  }

  const cycleLen = stats.avgCycleLength ?? 28;
  const periodLen = Math.min(stats.avgPeriodLength ?? 5, cycleLen);
  const ovDay = Math.max(periodLen + 1, cycleLen - 14);
  const fertileLen = 6; // 5 days before ovulation + the ovulation day
  const lutealLen = Math.max(0, cycleLen - ovDay);
  const follicularLen = Math.max(0, cycleLen - periodLen - fertileLen - lutealLen);
  const C = 2 * Math.PI * 52; // ring circumference

  const segs: { color: string; days: number }[] = [
    { color: "text-clay", days: periodLen },
    { color: "text-steel", days: follicularLen },
    { color: "text-primary", days: fertileLen },
    { color: "text-ochre", days: lutealLen },
  ];
  let acc = 0;
  const arcs = segs.map((s, i) => {
    const len = (s.days / cycleLen) * C;
    const offset = -(acc / cycleLen) * C;
    acc += s.days;
    return {
      key: i,
      color: s.color,
      dash: `${len.toFixed(1)} ${(C - len).toFixed(1)}`,
      offset: offset.toFixed(1),
    };
  });

  const f = Math.min(Math.max(stats.currentCycleDay ?? 1, 1), cycleLen) / cycleLen;
  const ang = ((-90 + f * 360) * Math.PI) / 180;
  const markerX = 60 + 52 * Math.cos(ang);
  const markerY = 60 + 52 * Math.sin(ang);

  const dn = stats.daysUntilNextPeriod;
  // A late period is the headline, not a negative countdown.
  const nextLabel =
    stats.daysLate !== null
      ? `${stats.daysLate} day${stats.daysLate === 1 ? "" : "s"} late`
      : dn == null
        ? "—"
        : dn === 0
          ? "Today"
          : `${dn} day${dn === 1 ? "" : "s"}`;
  const fw = stats.fertileWindow;
  const range = stats.nextPeriodRange;

  return (
    <SectionCard>
      <div className="flex justify-center">
        <svg
          viewBox="0 0 120 120"
          width={200}
          height={200}
          role="img"
          aria-label={`Cycle day ${stats.currentCycleDay} of ${cycleLen}, ${PHASE_LABEL[
            stats.phase
          ].toLowerCase()}`}
        >
          <g transform="rotate(-90 60 60)" fill="none" strokeWidth={11}>
            {arcs.map((a) => (
              <circle
                key={a.key}
                cx={60}
                cy={60}
                r={52}
                stroke="currentColor"
                className={a.color}
                strokeDasharray={a.dash}
                strokeDashoffset={a.offset}
              />
            ))}
          </g>
          <circle cx={markerX} cy={markerY} r={5.5} className="fill-card stroke-primary" strokeWidth={3.5} />
          <text
            x={60}
            y={54}
            textAnchor="middle"
            className="fill-ink-3 text-[12px] font-semibold"
            style={{ letterSpacing: ".04em" }}
          >
            DAY
          </text>
          <text x={60} y={78} textAnchor="middle" className="fill-foreground font-serif text-[30px] font-semibold">
            {stats.currentCycleDay}
          </text>
        </svg>
      </div>

      <div className="mt-1 text-center">
        <span
          className={cn(
            "inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-[12.5px] font-semibold",
            PHASE_CHIP[stats.phase],
          )}
        >
          {stats.phase === "fertile" && <Flower2 className="size-[15px]" />}
          {stats.phase === "menstrual" && <DropletIcon className="size-[15px]" />}
          {PHASE_LABEL[stats.phase]}
        </span>
      </div>

      <div className="mt-4 flex border-t pt-4">
        <div className="flex-1 text-center">
          <p className="font-serif text-lg font-semibold">{nextLabel}</p>
          <p className="mt-0.5 text-[11px] font-medium text-muted-foreground">
            Next period
            {/* The confidence WINDOW, not a false-precise single day — it widens with the
                user's own variability, and the help centre already promises it. */}
            {range
              ? ` · ${formatDate(range[0], { month: "short", day: "numeric" })}–${formatDate(
                  range[1],
                  { day: "numeric" },
                )}`
              : stats.nextPeriod
                ? ` · ${formatDate(stats.nextPeriod, { month: "short", day: "numeric" })}`
                : ""}
            {stats.predictionIsEstimate ? " (est.)" : ""}
          </p>
        </div>
        {fw && (
          <div className="flex-1 border-l text-center">
            <p className="font-serif text-lg font-semibold">
              {formatDate(fw[0], { month: "short", day: "numeric" })}–
              {formatDate(fw[1], { day: "numeric" })}
            </p>
            <p className="mt-0.5 text-[11px] font-medium text-muted-foreground">
              Fertile window
              {/* Name the ovulation day in words. It used to reach the UI only as a coloured
                  dot in the calendar grid, so anyone trying to conceive had to hunt for it. */}
              {stats.ovulation
                ? ` · ovulation ${formatDate(stats.ovulation, {
                    month: "short",
                    day: "numeric",
                  })}${stats.ovulationConfirmed ? " (confirmed)" : " (est.)"}`
                : ""}
            </p>
          </div>
        )}
      </div>
      {stats.phase === "late" && (
        <p className="mt-3 rounded-xl bg-clay-tint px-3 py-2 text-xs text-clay">
          Your period is {stats.daysLate} days later than predicted. Cycles shift for many
          ordinary reasons — stress, illness, travel, a change in routine. Log a day when it
          arrives and the prediction re-centres itself.
        </p>
      )}

      <div className="mt-3.5 flex flex-wrap gap-x-3 gap-y-2">
        {(
          [
            ["Period", "bg-clay"],
            ["Follicular", "bg-steel"],
            ["Fertile", "bg-primary"],
            ["Luteal", "bg-ochre"],
          ] as const
        ).map(([label, color]) => (
          <span
            key={label}
            className="inline-flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground"
          >
            <span className={cn("size-2.5 rounded-[3px]", color)} /> {label}
          </span>
        ))}
      </div>

      {stats.periodStarts.length >= 3 && (
        <p className="mt-2 text-xs text-muted-foreground">
          Last cycles:{" "}
          {stats.periodStarts
            .slice(-4)
            .map((s, i, a) => (i === 0 ? null : daysBetween(s, a[i - 1])))
            .filter((n): n is number => n !== null)
            .join(" · ")}{" "}
          days
        </p>
      )}

      {stats.insight && (
        <p className="mt-3 rounded-md border border-ochre/40 bg-ochre-tint px-3 py-2 text-xs text-ochre">
          {stats.insight}
        </p>
      )}
    </SectionCard>
  );
}

function CycleCalendar({
  logByDay,
  stats,
  selected,
  onSelect,
}: {
  logByDay: Map<string, CycleLog>;
  stats: CycleStats;
  selected: string;
  onSelect: (iso: string) => void;
}) {
  // Reuse the dashboard calendar element (MonthGrid): clicking a day opens the logger,
  // each day is tinted/dotted by its cycle phase, and the phase key sits in the footer.
  const [sy, sm] = selected.split("-").map(Number);
  const [month, setMonth] = useState({ y: sy, m: sm - 1 });

  return (
    <MonthGrid
      month={month}
      onMonthChange={setMonth}
      selectedDate={selected}
      // A day can't be logged before it happens. The logger's own date input is capped at
      // today, but the grid used to open it on ANY cell — including future months reachable
      // through the month picker — and a future-dated flow entry forges a phantom period start
      // that corrupts every derived average.
      onDayClick={(iso) => {
        if (daysBetween(iso, todayIso()) > 0) return;
        onSelect(iso);
      }}
      cellClassName={(_d, { dIso }) => {
        const mark = classifyDay(dIso, logByDay, stats);
        return cn(mark && MARK_STYLE[mark].tint, dIso === selected && "ring-2 ring-inset ring-primary");
      }}
      renderDay={(_d, { dIso }) => {
        const mark = classifyDay(dIso, logByDay, stats);
        return mark ? (
          <span className={cn("mt-0.5 block size-1.5 rounded-full", MARK_STYLE[mark].dot)} />
        ) : null;
      }}
      // Colour is the visual channel; the aria-label suffix carries the same meaning for
      // screen readers ("Period, logged", "Fertile window", …).
      dayLabel={(_d, { dIso }) => {
        const mark = classifyDay(dIso, logByDay, stats);
        if (!mark) return undefined;
        const { label } = MARK_STYLE[mark];
        return mark !== "logged" && logByDay.has(dIso) ? `${label}, logged` : label;
      }}
      footer={
        <div className="flex flex-wrap gap-x-3 gap-y-1 border-t p-3 text-[11px] text-muted-foreground">
          {Object.entries(MARK_STYLE).map(([k, v]) => (
            <span key={k} className="inline-flex items-center gap-1">
              <span className={cn("size-2 rounded-full", v.dot)} /> {v.label}
            </span>
          ))}
        </div>
      }
    />
  );
}
