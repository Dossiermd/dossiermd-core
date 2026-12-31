import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { CaptureRangeContext } from "@/components/CaptureRangeContext";
import {
  DayRowWriter,
  newDayRow,
  type DayRowDraft,
  type DayRowState,
  type DayRowWrite,
  type MeasurementCreateBody,
  type MeasurementCreateResult,
} from "@/components/MeasurementDaySheet";
import {
  FUTURE_TIME,
  MeasurementOffsetChoice,
  MeasurementValueInputs,
  OFFSET_REQUIRED,
  measurementSoftPrompt,
} from "@/components/MeasurementReadingFields";
import type { CaptureDraft } from "@/lib/measurementSummary";
import { DeceasedNotice } from "@/components/DeceasedNotice";
import { MeasurementPicker } from "@/components/MeasurementPicker";
import { MeasurementUnitField } from "@/components/MeasurementUnitField";
import { MemberSelect } from "@/components/MemberSelect";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Combobox } from "@/components/ui/combobox";
import { Field } from "@/components/ui/label";
import { Input, Textarea } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { api, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { useFormWrite, type WriteAck, type WriteOwner, type WriteSnapshot } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import {
  hasJumpRule,
  measurementDraftError,
  measurementServerRefusal,
  type MeasurementFormError,
} from "@/lib/measurementBounds";
import {
  IMPORT_UNAVAILABLE,
  isCalendarDate,
  lastReadingDay,
  MAX_DAY_READINGS,
  MEASUREMENT_AFTER_DEATH,
  MEASUREMENT_DATE_INVALID,
  MEASUREMENT_DATE_NEEDED,
  MEASUREMENT_TIME_GAP,
  READING_SAVED_NEXT,
  measurementDaySummary,
  measurementTimeOptions,
  nextMeasurementTime,
  type MeasurementEntryTime,
} from "@/lib/measurementBackEntry";
import { ownWrite } from "@/lib/realtime";
import { dropsCreateKey } from "@/lib/idempotency";
import {
  glucoseDefaultUnit,
  measurementSeriesKey,
  metricDefaultUnit,
  metricIsPaired,
  metricUnitOptions,
  seriesLabel,
} from "@/lib/schedule";
import { CLOCK_AHEAD, refusedAsFuture } from "@/lib/readingClock";
import { customMetricNames, newestFirst } from "@/lib/measurementPicker";
import { measurementIndexQuery } from "@/lib/useMeasurementSeries";
import { useMeasurementBounds } from "@/lib/useMeasurementBounds";
import type { Measurement, Member, MetricType } from "@/lib/types";
import { measurementForComputation, normaliseMeasurementUnit } from "@/lib/units";
import { DECIMAL_HINT, effectiveTimeZone, parseNumber, tempUnitLabel, today as todayIso, zonedIso } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";

type UnitSystem = "metric" | "imperial";

// The user's last-used unit per metric becomes their default — so someone who logs
// weight in lb or height in ft only picks it once. Stored locally (display-only).
const unitPrefKey = (m: MetricType) => `mm.unit.${m}`;
function defaultUnit(m: MetricType, system: UnitSystem, country: string | null | undefined): string {
  // Temperature honours the account-wide °C/°F preference (Settings → Profile). Blood glucose
  // follows the account COUNTRY (mg/dL vs mmol/L is a regional clinical convention), not the
  // metric/imperial toggle. Everything else follows the synced unit system.
  if (m === "temperature") return tempUnitLabel();
  if (m === "blood_glucose") return glucoseDefaultUnit(country);
  return metricDefaultUnit(m, system);
}
function rememberedUnit(
  m: MetricType,
  system: UnitSystem,
  country: string | null | undefined,
): string {
  // Every custom series shares this one metric: the last one's unit says nothing about the next.
  if (m === "other") return "";
  try {
    const stored=localStorage.getItem(unitPrefKey(m));
    return stored ? normaliseMeasurementUnit(m,stored) ?? defaultUnit(m,system,country) : defaultUnit(m,system,country);
  } catch {
    return defaultUnit(m, system, country);
  }
}
/** Remember only registry choices for known metrics; custom series keep their own text unit. */
function rememberUnit(m: MetricType, unit: string) {
  if (m === "other") return;
  const known = metricUnitOptions(m, "metric").concat(metricUnitOptions(m, "imperial"));
  if (known.length > 0 && !known.some((u) => u.toLowerCase() === unit.trim().toLowerCase())) return;
  try {
    localStorage.setItem(unitPrefKey(m), unit);
  } catch {
    /* ignore — preference is best-effort */
  }
}

// TWIN: Android ui/AddMeasurementDialog.kt ↔ iOS Screens/PersonScreen.swift AddMeasurementDialog.
export function AddMeasurementDialog({
  familyId,
  member,
  defaultMetric = "weight",
  defaultCustom = "",
  knownCustom = [],
  members,
  open: controlledOpen,
  onOpenChange,
  hideTrigger = false,
  onSaved,
  trigger,
  initialMode = "single",
  initialUnit,
  importHref,
}: {
  familyId: string;
  /** Who the reading is for — or, with `members`, who the person picker starts on. */
  member: Member;
  defaultMetric?: MetricType;
  /** Pre-filled custom-series name (metric "other") — e.g. from a reminder deep-link. */
  defaultCustom?: string;
  knownCustom?: string[];
  /** Opened from outside a person's page (quick add): show a person picker over these, and
   *  suggest the chosen person's own custom names instead of `knownCustom`. */
  members?: Member[];
  // Controlled-open support: the metric-input page opens this pre-filled.
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  hideTrigger?: boolean;
  /** A notification after EACH acknowledged reading — never a request to close or navigate. */
  onSaved?: () => void;
  /** Replaces the default "Log measurement" button (e.g. a first-run setup CTA). */
  trigger?: ReactNode;
  /** Open on one reading or on the day sheet ("Enter several readings"). */
  initialMode?: "single" | "day";
  /** The unit the launching chart shows. A string wins over the remembered unit (`""` = unitless);
   *  omitted/null keeps the remembered/account default. Applied only to a fresh opening. */
  initialUnit?: string | null;
  /** The file importer for this person and series, when it is usable here; null/omitted shows
   *  why it isn't in the day sheet. */
  importHref?: string | null;
}) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { user } = useAuth();
  // Synced across the user's devices (Settings → Appearance → Measurement units).
  const unitSystem: UnitSystem = user?.unit_system ?? "metric";
  const country = user?.country;
  const [open, setInternalOpen] = useState(controlledOpen ?? false);
  const [confirmLeave, setConfirmLeave] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const setOpen = (o: boolean) => {
    onOpenChange?.(o);
    setInternalOpen(o);
  };
  const [metric, setMetric] = useState<MetricType>(defaultMetric);
  const [customName, setCustomName] = useState(defaultCustom);
  // A series of the person's own that is still being named, rather than one picked by its name.
  const [naming, setNaming] = useState(false);
  const [unit, setUnit] = useState(() => initialUnit ?? rememberedUnit(defaultMetric, unitSystem, user?.country));
  const [mode, setMode] = useState<"single" | "day">(initialMode);
  const [value, setValue] = useState("");
  const [value2, setValue2] = useState("");
  // When opened from a reminder (controlled), prefill today so it logs "now" by default.
  const [date, setDate] = useState(hideTrigger ? todayIso() : "");
  const [time, setTime] = useState("");
  const [notes, setNotes] = useState("");
  const [subjectId, setSubjectId] = useState(member.id);
  // A day sheet with unconfirmed rows stays bound to its own person across a host person switch
  // (their frozen bodies and keys are never dropped or re-targeted).
  // Decided during render, so the rows' writers never see the new person even for one render.
  const boundMember = useRef(member);
  const heldRef = useRef<Member | null>(null);
  const retryableRef = useRef(false); // the previous render's answer (assigned below)
  const [, forceRender] = useState(0);
  if (heldRef.current?.id === member.id) heldRef.current = null; // back to the held person
  else if (!heldRef.current && boundMember.current.id !== member.id && retryableRef.current) heldRef.current = boundMember.current;
  if (!heldRef.current) boundMember.current = member;
  const heldFor = heldRef.current;
  const subject = members?.find((m) => m.id === subjectId) ?? (heldFor?.id === subjectId ? heldFor : member);
  const paired = metricIsPaired(metric);
  const isOther = metric === "other";
  const pickedSeries = !isOther ? metric : naming || !customName ? "other" : `other:${customName}`;
  const [openedSeries, setOpenedSeries] = useState<string>(pickedSeries);
  const recent90 = useQuery({ ...measurementIndexQuery(familyId, subject.id), enabled: open });
  // Local "today" (YYYY-MM-DD) — caps the date picker so no future date is selectable.
  const today = todayIso();

  // The newest reading of every series over ten years: the person's own ones stay listed, and reusing
  // a name keeps the series whole instead of starting "keytones" beside "Ketones".
  const newestReadings = useQuery({
    queryKey: ["measurements", familyId, subject.id, "newest-of-each"],
    queryFn: () => api.listLatestMeasurements(familyId, { member_id: subject.id, active_days: 3650 }),
    enabled: open,
  });
  // A failed read leaves the usual three tiles.
  const readings = useMemo(() => recent90.isPending || newestReadings.isPending ? undefined
    : [...new Map([...(recent90.data?.readings ?? []), ...(newestReadings.data ?? [])].map((m) => [m.id, m])).values()],
  [recent90.isPending, recent90.data, newestReadings.isPending, newestReadings.data]);
  const suggestions = members ? customMetricNames(newestReadings.data ?? []) : knownCustom;

  // The account zone every typed wall time is read in (strict, gap-refusing candidates).
  const zone = effectiveTimeZone();
  // A kept-open save's next reading time: its exact instant (seconds and offset included) while
  // the shown date/time still say it.
  const [generated, setGenerated] = useState<MeasurementEntryTime | null>(null);
  // The chosen instant when a typed time falls in the repeated hour of a clock change.
  const [offsetAt, setOffsetAt] = useState<number | null>(null);
  // Build the ISO timestamp, never in the future. A bare past date is logged at
  // midday to avoid TZ date-drift; a bare today is logged at "now" (pinned at submit,
  // below), and so is a blank date, whatever the time field holds; an explicit future
  // date/time, an invalid date, a nonexistent (DST gap) time or an unresolved repeated hour is refused inline.
  // Someone who has died has no "now": their reading needs its own date.
  const lastDay = lastReadingDay(subject, today);
  const dayError = (day: string) =>
    !day ? MEASUREMENT_DATE_NEEDED
      : !isCalendarDate(day) ? MEASUREMENT_DATE_INVALID
        : day <= today && day > lastDay ? MEASUREMENT_AFTER_DEATH : null;
  const buildMeasuredAt = (): { iso?: string } | { error: string } => {
    if (!date && !subject.is_deceased) return {}; // now
    const refused = dayError(date);
    if (refused) return { error: refused };
    if (!time) {
      if (date > today) return { error: FUTURE_TIME };
      if (date === today) return {}; // today -> now
      return { iso: zonedIso(date, "12:00") };
    }
    let at: number;
    if (generated && generated.date === date && generated.time === time) at = generated.instantMs;
    else {
      const options = measurementTimeOptions(date, time, zone);
      if (!options.length) return { error: MEASUREMENT_TIME_GAP };
      const chosen = options.length === 1 ? options[0] : options.find((o) => o.instantMs === offsetAt);
      if (!chosen) return { error: OFFSET_REQUIRED };
      at = chosen.instantMs;
    }
    if (at > Date.now()) return { error: FUTURE_TIME };
    return { iso: new Date(at).toISOString() };
  };

  useEffect(() => setOffsetAt(null), [date, time]);
  const pickSeries = (series: string, newName?: string) => {
    const m = (series.startsWith("other:") ? "other" : series) as MetricType;
    const name = newName ?? (m === "other" ? series.slice(6) : "");
    if (series === pickedSeries && (newName === undefined || name === customName)) return;
    setMetric(m);
    setNaming(series === "other");
    setCustomName(name);
    // A custom series keeps the unit it was last logged in.
    const last = m === "other" ? newestFirst(readings ?? []).find((r) => measurementSeriesKey(r) === series) : undefined;
    setUnit(last?.unit ?? rememberedUnit(m, unitSystem, country));
    setValue("");
    setValue2("");
  };

  // Registry bounds refuse impossible entries inline; unusual values ask for confirmation.
  const bounds = useMeasurementBounds();
  const numeric = parseNumber(value);
  const numeric2 = parseNumber(value2);
  const [formError, setFormError] = useState<MeasurementFormError | null>(null);
  useEffect(() => setFormError(null), [value, value2, unit, metric, customName, date, time, subjectId, offsetAt]);
  // The draft's own values against the delivered server policy of this person, series
  // and proposed date (CaptureRangeContext). Informational only — Save never waits for it.
  const builtAt = buildMeasuredAt();
  const captureDraft: CaptureDraft | null = numeric === null || (isOther && !customName.trim()) || "error" in builtAt ? null : {
    memberId: subject.id, metric, customMetric: isOther ? customName.trim() : null, unit: unit || null,
    measuredAt: builtAt.iso ?? new Date().toISOString(), value: numeric, value2: paired ? numeric2 : null,
  };

  // The previous reading of the series being LOGGED — its own all-time newest (a
  // limit alone lifts the server's 90-day default), fetched only for metrics the check covers.
  // Keyed on the dialog's current metric AND the person it logs for (quick add's picker can
  // change who), so neither a switched series nor a switched person is compared against the
  // wrong one; under the ["measurements", family, member] prefix, so a save refreshes it.
  const prevQuery = useQuery({
    queryKey: ["measurements", familyId, subject.id, "prev", metric],
    queryFn: () =>
      api.listMeasurements(familyId, { member_id: subject.id, metric_type: metric, limit: 1 }),
    enabled: open && hasJumpRule(metric),
  });
  // Re-checked against the metric anyway: the guard is what keeps a stale answer honest.
  let prev: Measurement | null = null;
  for (const m of prevQuery.data ?? [])
    if (m.metric_type === metric && (!prev || Date.parse(m.measured_at) > Date.parse(prev.measured_at)))
      prev = m;

  prev = prev ? measurementForComputation(prev) : null;

  // An unusual value, a reversed blood pressure or a big jump from the last reading
  // (often a unit confusion) asks first. All are SOFT confirmations that never block;
  // a genuine reading goes through on the second Save. One evaluator for single and day rows.
  const softPrompt = measurementSoftPrompt({
    bounds, metric, unit, value, numeric, numeric2, paired, prev,
    atMs: "iso" in builtAt && builtAt.iso ? Date.parse(builtAt.iso) : Date.now(),
  });
  const [confirmedUnusual, setConfirmedUnusual] = useState(false);
  // A new value has to be re-confirmed — otherwise one confirmation would wave through
  // every later edit in the same dialog. The date/time feed the jump's elapsed days; the person
  // picked (quick add) decides whose previous reading the jump is measured against.
  useEffect(
    () => setConfirmedUnusual(false),
    [value, value2, unit, metric, customName, date, time, subjectId, offsetAt],
  );
  // "Save & add another". The disposition is frozen with the attempt (set only when no
  // attempt is unresolved), so Retry can never change what an acknowledgement does.
  const disposition = useRef<"close" | "another">("close");
  const [savedNote, setSavedNote] = useState<string | null>(null);
  const [focusTick, setFocusTick] = useState(0);
  useEffect(() => {
    if (focusTick) document.getElementById("ms-value")?.focus();
  }, [focusTick]);

  // The day sheet's run state. Rows are the only per-reading drafts; each row owns its own write.
  const [rows, setRows] = useState<DayRowDraft[]>(() => [newDayRow()]);
  const [rowErrors, setRowErrors] = useState<Record<string, MeasurementFormError>>({});
  const [rowStates, setRowStates] = useState<Record<string, DayRowState>>({});
  const [confirmedRows, setConfirmedRows] = useState<ReadonlySet<string>>(() => new Set());
  const [running, setRunning] = useState(false);
  const [rowsSlot, setRowsSlot] = useState<HTMLDivElement | null>(null);
  const runLatch = useRef(false);
  // Each row's write handle, published by its DayRowWriter on every render.
  const rowWrites = useRef(new Map<string, DayRowWrite>());
  const exposeRowWrite = useCallback((id: string, w: DayRowWrite | null) => {
    if (w) rowWrites.current.set(id, w); else rowWrites.current.delete(id);
  }, []);
  const dayStarted = Object.values(rowStates).some((r) => r.attempted) || running;
  const resetDay = () => {
    setRows([newDayRow()]);
    setRowErrors({});
    setRowStates({});
    setConfirmedRows(new Set());
    setRunning(false);
    runLatch.current = false;
  };
  const resetFields = () => {
    setValue("");
    setValue2("");
    setDate("");
    setTime("");
    setNotes("");
    setCustomName("");
    setNaming(false);
    // A series of the previous person's own is never offered to the next one.
    setOpenedSeries((s) => s.startsWith("other:") ? "other" : s);
    setFormError(null);
    setConfirmLeave(false);
    setReviewed(false);
    setGenerated(null);
    setSavedNote(null);
    setLeaveTo(null);
    resetDay();
  };
  const [leaveTo, setLeaveTo] = useState<string | null>(null);
  type Body = MeasurementCreateBody;
  type Created = MeasurementCreateResult;
  const owner: WriteOwner = { epoch: sessionEpoch(), userId: user?.id ?? "", familyId,
    subjectId: subject.id, endpoint: "measurements" };
  const currentOwner = useRef(owner);
  currentOwner.current = owner;
  const isCurrent = (submitted: WriteOwner) => {
    const current = currentOwner.current;
    return submitted.epoch === sessionEpoch() && submitted.epoch === current.epoch
      && submitted.userId === current.userId && submitted.familyId === current.familyId
      && submitted.subjectId === current.subjectId;
  };
  const afterAcknowledged = (body: Body, familyOfWrite: string) => {
    if (body.unit) rememberUnit(body.metric_type, body.unit);
    qc.invalidateQueries({ queryKey: ["events", familyOfWrite] });
  };
  // A reading's time put right after the server refused it as future. Every Retry sends it again.
  const corrected = useRef<{ key: string; from: string; to: string } | null>(null);
  // How far ahead this device's clock runs, once the server has put a time right.
  const aheadMs = useRef(0);
  const write = useFormWrite<Body, Created>({
    owner,
    send: async (snapshot) => ({ outcome: "confirmed", result: await ownWrite(
      qc, snapshot.owner.familyId, ["measurements", "notifications"], async () => {
        const { body, key, capturedAtMs, capturedMonoMs } = snapshot, from = body.measured_at!;
        const fixed = () => (corrected.current?.key === key && corrected.current.from === from ? corrected.current.to : null);
        const send = () => api.createMeasurement(snapshot.owner.familyId, { ...body, measured_at: fixed() ?? from }, { idempotencyKey: key });
        const created = await send().catch((failure) => {
          // Taken when it was saved, by this device's own clock, which runs fast: the server's
          // clock less the time since then is when it was taken. The refusal stored nothing, so
          // the key is still this reading's.
          const takenNow = Math.abs(Date.parse(from) - capturedAtMs) <= 60_000;
          if (!refusedAsFuture(failure) || !takenNow || !failure.serverTimeMs || fixed()) throw failure;
          const since = Math.max(performance.now() - capturedMonoMs, Date.now() - capturedAtMs);
          corrected.current = { key, from, to: new Date(failure.serverTimeMs - since).toISOString() };
          aheadMs.current = Date.parse(from) - Date.parse(corrected.current.to);
          return send();
        });
        // Fence the local refresh as well as the hook's success callback.
        if (!isCurrent(snapshot.owner)) throw new Error("Write owner changed");
        return created;
      }, (created) => !("idempotent_replay" in created && created.idempotent_replay === true),
      // The bell is the whole family's: a change of person must not hold back its refresh.
      (resource) => resource === "notifications" || isCurrent(snapshot.owner),
    ) }),
    failureMessage: (failure) => (refusedAsFuture(failure) ? CLOCK_AHEAD : null),
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed" || !isCurrent(snapshot.owner)) return;
      const body = snapshot.body;
      afterAcknowledged(body, snapshot.owner.familyId);
      if (disposition.current === "another") {
        // Keep person, series and unit; clear the reading; advance its instant one minute (never
        // past now) and say so. The host is only notified — it never closes or navigates.
        disposition.current = "close";
        const fix = corrected.current, taken = fix?.key === snapshot.key && fix.from === body.measured_at ? fix.to : body.measured_at!;
        // The server takes nothing more than 5 minutes ahead of it, so this clock was set right since.
        if (Date.parse(taken) > Date.now() - aheadMs.current + 5 * 60_000) aheadMs.current = 0;
        const next = nextMeasurementTime(Date.parse(taken), Date.now() - aheadMs.current, zone);
        setValue("");
        setValue2("");
        setNotes("");
        setFormError(null);
        setConfirmedUnusual(false);
        setDate(next.date);
        setTime(next.time);
        setGenerated(next);
        setSavedNote(READING_SAVED_NEXT);
        setFocusTick((t) => t + 1);
        onSaved?.();
        return;
      }
      const key = "metric_type" in ack.result ? measurementSeriesKey(ack.result)
        : measurementSeriesKey({ metric_type: body.metric_type, custom_metric: body.custom_metric ?? null });
      const who = members?.find((m) => m.id === snapshot.owner.subjectId) ?? member;
      toast.success(`${seriesLabel(key)} logged for ${who.display_name}`, {
        action: { label: "View", onClick: () => {
          if (isCurrent(snapshot.owner)) navigate(`/measurements/${snapshot.owner.subjectId}?${new URLSearchParams({ metric: key })}`);
        } },
      });
      setOpen(false);
      resetFields();
      onSaved?.();
    },
  });
  const dayUnresolved = running || Object.entries(rowStates).some(([id, r]) => r.attempted && !confirmedRows.has(id));
  const unresolved = write.snapshot !== null || dayUnresolved;
  const unconfirmed = write.unconfirmed || running || Object.entries(rowStates).some(([id, r]) => r.unconfirmed && !confirmedRows.has(id));
  // Rows whose answer can still be had (Retry, in flight). A spent or expired row is history
  // review, not a reason to hold the sheet.
  const dayRetryable = running || Object.entries(rowStates).some(([id, r]) =>
    r.attempted && !confirmedRows.has(id) && (r.canRetry || r.busy || r.phase === "submitting"));
  retryableRef.current = dayRetryable;
  const serverError = measurementServerRefusal(write.fieldErrors);
  const displayedError = formError ?? serverError;
  const requestOpen = (next: boolean) => {
    if (!next && unconfirmed) { setConfirmLeave(true); return; }
    setOpen(next);
    if (!next && !unresolved) { write.clear(); resetFields(); }
  };
  // Leaving for the importer goes through the same close confirmation.
  const goTo = (href: string) => {
    if (unconfirmed) { setLeaveTo(href); setConfirmLeave(true); return; }
    setOpen(false);
    if (!unresolved) { write.clear(); resetFields(); }
    navigate(href);
  };

  // A controlled launcher can request a close too; the same confirmation owns every exit.
  useEffect(() => {
    if (controlledOpen !== undefined && controlledOpen !== open) requestOpen(controlledOpen);
    // Only a new host request, not the confirmation's own state changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [controlledOpen]);
  useEffect(() => {
    if (!open || unresolved || dayStarted) return;
    setSubjectId(member.id);
    setMetric(defaultMetric);
    setUnit(initialUnit ?? rememberedUnit(defaultMetric, unitSystem, country));
    setCustomName(defaultCustom);
    setNaming(false);
    setOpenedSeries(defaultMetric === "other" && defaultCustom ? `other:${defaultCustom}` : defaultMetric);
    setMode(initialMode);
    if (initialMode === "day") setDate((d) => d || todayIso());
    // Reopening an unresolved attempt must never seed over its original controls.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const previousScope = useRef({ familyId, userId: user?.id, epoch: owner.epoch });
  useEffect(() => {
    const prior = previousScope.current;
    previousScope.current = { familyId, userId: user?.id, epoch: owner.epoch };
    if (prior.familyId === familyId && prior.userId === user?.id && prior.epoch === owner.epoch) return;
    resetFields();
    setSubjectId(member.id);
    // Session/unit teardown drops mounted PHI; ordinary hide keeps it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [familyId, user?.id, owner.epoch]);
  // A different person from the host (the header switcher) never inherits this person's readings:
  // typed values and every day-sheet row go. An unresolved single attempt stays parked with its
  // own person inside useFormWrite and is never sent for the new one.
  const previousMember = useRef(member.id);
  useEffect(() => {
    if (previousMember.current === member.id) return;
    previousMember.current = member.id;
    if (heldRef.current) return; // unconfirmed day rows keep their person; the warning says so
    resetFields();
    setSubjectId(member.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [member.id]);
  // Once nothing in the held sheet can still be answered, the host's person takes over.
  useEffect(() => {
    if (!heldRef.current || dayRetryable) return;
    heldRef.current = null;
    boundMember.current = member;
    resetFields();
    setSubjectId(member.id);
    forceRender((n) => n + 1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dayRetryable, member.id]);
  useEffect(() => {
    const clear = () => resetFields();
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => { window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear); currentOwner.current = { ...currentOwner.current, epoch: -1 }; };
  }, []);
  useEffect(() => {
    if (!unresolved) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [unresolved]);

  const submitSingle = (choice: "close" | "another") => {
    if (write.editsLocked) return;
    const refusal = measurementDraftError(metric, value, paired ? value2 : null, unit);
    if (refusal) { setFormError(refusal); return; }
    const built = buildMeasuredAt();
    if ("error" in built) {
      setFormError({ field: "time", message: built.error });
      return;
    }
    // An unusual-but-possible reading, a reversed BP or a big jump is confirmed, never
    // refused: a real fever, a real hypertensive crisis or a genuine large change is
    // exactly the reading that matters most.
    // The shared evaluator above handles hard limits before any soft confirmation.
    if (softPrompt && !confirmedUnusual) {
      setConfirmedUnusual(true);
      return;
    }
    const body: Body = {
      member_id: subject.id, metric_type: metric,
      custom_metric: isOther && customName.trim() ? customName.trim() : undefined,
      unit: unit || undefined, value: numeric!, value2: paired && value2 ? numeric2! : undefined,
      measured_at: built.iso ?? write.snapshot?.body.measured_at ?? new Date().toISOString(),
      notes: notes || undefined,
    };
    // The disposition belongs to the attempt: chosen once, never changed by a Retry.
    if (write.snapshot === null) disposition.current = choice;
    setSavedNote(null);
    // Only a definitive validation refusal permits correction under the original key.
    write.correct(body);
    void write.submit(body);
  };

  // ---- Day sheet: preflight every row, then ONE cursor walks the rows in order ----
  const updateRow = (id: string, patch: Partial<DayRowDraft>) => {
    setRows((all) => all.map((r) => (r.id === id ? { ...r, ...patch } : r)));
    setRowErrors((errs) => { if (!errs[id]) return errs; const next = { ...errs }; delete next[id]; return next; });
  };
  const rowLocked = (id: string) => confirmedRows.has(id) || !!rowStates[id]?.locked;
  const rowAt = (row: DayRowDraft): { iso: string } | { error: MeasurementFormError } => {
    if (!row.time) return { error: { field: "time", message: "Enter a time for this reading." } };
    const options = measurementTimeOptions(date, row.time, zone);
    if (!options.length) return { error: { field: "time", message: MEASUREMENT_TIME_GAP } };
    const chosen = options.length === 1 ? options[0] : options.find((o) => o.instantMs === row.offsetAt);
    if (!chosen) return { error: { field: "offset", message: OFFSET_REQUIRED } };
    if (chosen.instantMs > Date.now()) return { error: { field: "time", message: FUTURE_TIME } };
    return { iso: new Date(chosen.instantMs).toISOString() };
  };
  const rowPrompt = (row: DayRowDraft): string | null => {
    const at = rowAt(row);
    return measurementSoftPrompt({
      bounds, metric, unit, value: row.value, numeric: parseNumber(row.value),
      numeric2: paired ? parseNumber(row.value2) : null, paired, prev,
      atMs: "iso" in at ? Date.parse(at.iso) : Date.now(),
    });
  };
  // A header edit asks every unsent row's soft confirmation again.
  useEffect(() => {
    setRows((all) => (all.some((r) => r.softAck) ? all.map((r) => (r.softAck ? { ...r, softAck: false } : r)) : all));
  }, [metric, unit, customName, date, subjectId]);
  const runDay = async () => {
    if (runLatch.current) return; // Enter/double-click while a row is on the wire sends nothing.
    if (isOther && !customName.trim()) { setFormError({ field: "custom", message: "Enter a measurement name." }); return; }
    if (!date) { setFormError({ field: "date", message: "Choose the day these readings are from." }); return; }
    const refusedDay = dayError(date);
    if (refusedDay) { setFormError({ field: "date", message: refusedDay }); return; }
    const errors: Record<string, MeasurementFormError> = {};
    const bodies = new Map<string, Body>();
    let asked = false;
    const acks: Record<string, boolean> = {};
    for (const row of rows) {
      if (rowLocked(row.id)) continue; // a frozen attempt keeps its original body and key
      // Checked in the row's visual order: time first, then the value(s).
      const at = rowAt(row);
      const error = ("error" in at ? at.error : null)
        ?? measurementDraftError(metric, row.value, paired ? row.value2 : null, unit)
        ?? (paired && !row.value2.trim() ? { field: "value2", message: "Enter the diastolic value." } : null);
      if (error) { errors[row.id] = error; continue; }
      if (rowPrompt(row) && !row.softAck) { acks[row.id] = true; asked = true; continue; }
      bodies.set(row.id, {
        member_id: subject.id, metric_type: metric,
        custom_metric: isOther && customName.trim() ? customName.trim() : undefined,
        unit: unit || undefined, value: parseNumber(row.value)!,
        value2: paired && row.value2 ? parseNumber(row.value2)! : undefined,
        measured_at: (at as { iso: string }).iso, notes: row.notes || undefined,
      });
    }
    setRowErrors(errors);
    const firstInvalid = rows.find((r) => errors[r.id]);
    if (firstInvalid) {
      const field = errors[firstInvalid.id].field;
      const el = document.getElementById(`msd-${firstInvalid.id}-${field === "offset" ? "offset" : field === "value2" ? "value2" : field === "time" ? "time" : "value"}`);
      el?.scrollIntoView?.({ block: "center" });
      el?.focus();
      return;
    }
    if (asked) { setRows((all) => all.map((r) => (acks[r.id] ? { ...r, softAck: true } : r))); return; }
    runLatch.current = true;
    setRunning(true);
    const started = currentOwner.current;
    try {
      for (const row of rows) {
        if (confirmedRows.has(row.id) || done.current.has(row.id)) continue;
        if (!isCurrent(started)) break; // no tail dispatch for a previous owner or session
        const w = rowWrites.current.get(row.id);
        if (!w) break;
        const body = bodies.get(row.id);
        const st = rowStates[row.id];
        rowFailures.current.delete(row.id);
        // A row that needs history review (spent key, expired attempt) is skipped, never resent
        // and never a wall for the rows after it. TWIN: Android/iOS MeasurementDaySheet.
        if (st?.attempted && !st.canRetry && st.phase !== "editing" && st.phase !== "submitting") continue;
        if (st?.attempted) {
          // A definitive validation refusal is corrected under its original key; anything else
          // (unknown, 5xx, 429) resends exactly the frozen body and key. The hook re-checks both.
          if (!st.locked && st.phase === "failed" && body) { w.correct(body); await w.submit(body); }
          else await w.retry();
        } else if (body) await w.submit(body);
        if (done.current.has(row.id)) continue;
        // No send happened (an expired attempt parked) or the key is spent: the row waits for
        // history review and the rest go on. Anything else (unknown, 5xx, 429, 422) stops here.
        const failure = rowFailures.current.get(row.id);
        if (failure === undefined || dropsCreateKey(failure)) continue;
        break;
      }
    } finally {
      runLatch.current = false;
      setRunning(false);
    }
  };
  const rowFailures = useRef(new Map<string, unknown>());
  // Acknowledged rows, readable synchronously by the running cursor.
  const done = useRef(new Set<string>());
  useEffect(() => { if (confirmedRows.size === 0) done.current = new Set(); }, [confirmedRows]);
  const onRowAcknowledged = (id: string, ack: WriteAck<Created>, snapshot: WriteSnapshot<Body>) => {
    if (ack.outcome !== "confirmed" || !isCurrent(snapshot.owner)) return;
    done.current.add(id);
    setConfirmedRows((prior) => new Set(prior).add(id));
    afterAcknowledged(snapshot.body, snapshot.owner.familyId);
    onSaved?.();
  };
  const onRowState = useCallback((id: string, next: DayRowState) => {
    setRowStates((all) => ({ ...all, [id]: next }));
  }, []);
  // Parked or spent attempts: saved history decides, never this sheet's Retry.
  const needsReview = rows.filter((r) => {
    const st = rowStates[r.id];
    return !!st?.attempted && !confirmedRows.has(r.id) && !st.canRetry && st.phase !== "submitting" && st.phase !== "editing";
  }).length;
  const allSaved = rows.length > 0 && rows.every((r) => confirmedRows.has(r.id));
  // Said only between runs: while the cursor walks, "Retry the remaining …" would be premature.
  const daySummary = !running && (dayStarted || confirmedRows.size) ? measurementDaySummary(rows.length, confirmedRows.size, 0, needsReview) : null;
  const pendingAck = rows.some((r) => r.softAck && !rowLocked(r.id));

  const header = (
    <>
      {members && (
        <MemberSelect id="ms-member" members={members} value={subject.id} onChange={setSubjectId} />
      )}
      <DeceasedNotice person={subject} />
      <MeasurementPicker opened={openedSeries} picked={pickedSeries} user={user}
        readings={readings}
        disabled={mode === "day" ? dayStarted : write.editsLocked}
        onPick={(series) => pickSeries(series)} onCreate={(name) => pickSeries("other", name)} />
      {pickedSeries === "other" && (
        <Field
          label="Measurement name"
          htmlFor="ms-custom"
          hint="Reuse the same name each time to track it as a series."
        >
          <Combobox
            id="ms-custom"
            required
            value={customName}
            onChange={(name) => { setNaming(true); setCustomName(name); }}
            items={suggestions.map((n) => ({ label: n }))}
            placeholder="e.g. Ketones, Cravings, Mood (AM)"
          />
        </Field>
      )}
    </>
  );
  const unitField = (id: string) => (
    <Field label="Unit" htmlFor={id}>
      <MeasurementUnitField id={id} metric={metric} unit={unit} onChange={setUnit}
        disabled={mode === "day" ? dayStarted : write.editsLocked} invalid={displayedError?.field === "unit"}
        describedBy={displayedError?.field === "unit" ? "ms-error" : undefined} />
    </Field>
  );
  const switchMode = (next: "single" | "day") => {
    setMode(next);
    setFormError(null);
    if (next === "day") setDate((d) => d || (subject.is_deceased ? "" : today));
  };

  return (
    <>
    <Dialog open={open} onOpenChange={requestOpen}>
      {!hideTrigger && (
        <DialogTrigger asChild>
          {trigger ?? (
            // The label wraps at large text sizes instead of widening the page.
            <Button size="sm" className="h-auto flex-wrap whitespace-normal py-1">
              <Plus /> Log measurement
            </Button>
          )}
        </DialogTrigger>
      )}
      <DialogContent>
        {/* The day sheet validates every row itself (and says which row), never the browser's
            first-empty-field bubble. */}
        <form aria-describedby={write.error ? "ms-write-error" : undefined} noValidate={mode === "day"}
          onSubmit={(e) => {
            e.preventDefault();
            if (mode === "day") { void runDay(); return; }
            submitSingle("close");
          }}
        >
          <DialogHeader>
            <DialogTitle>{mode === "day" ? "Enter several readings" : "Record a measurement"}</DialogTitle>
            <DialogDescription>
              {/* With a picker, the picker says who — "For …" would go stale on a switch. */}
              {!members && `For ${subject.display_name}. `}
              Readings are encrypted and tracked over time.
            </DialogDescription>
          </DialogHeader>
          {mode === "single" ? (
          <div className="mt-4 space-y-4">
            <fieldset disabled={write.editsLocked} className="space-y-4">
            {header}
            <MeasurementValueInputs idPrefix="ms" metric={metric} paired={paired} value={value} value2={value2}
              onValue={(raw) => { setValue(raw); setSavedNote(null); }} onValue2={setValue2}
              disabled={write.editsLocked} error={displayedError} errorId="ms-error" hintId="ms-decimal-hint" autoFocus
              trailing={unitField("ms-unit")} />
            {displayedError?.message !== DECIMAL_HINT && <p id="ms-decimal-hint" className="text-xs text-muted-foreground">{DECIMAL_HINT}</p>}
            <CaptureRangeContext familyId={familyId} draft={captureDraft} offerRangeFor={subject} />
            {paired && unitField("ms-unit-p")}
            <div className="grid grid-cols-2 gap-3">
              <Field label="Date" htmlFor="ms-date" hint={subject.is_deceased ? undefined : "Blank = now."}>
                <Input id="ms-date" type="date" max={lastDay} value={date} onChange={(e) => setDate(e.target.value)} />
              </Field>
              <Field label="Time" htmlFor="ms-time" hint="Optional.">
                <Input id="ms-time" type="time" value={time} onChange={(e) => setTime(e.target.value)}
                  aria-invalid={displayedError?.field === "time" || undefined}
                  aria-describedby={displayedError?.field === "time" ? "ms-error" : undefined} />
              </Field>
            </div>
            {isCalendarDate(date) && (
              <MeasurementOffsetChoice id="ms-offset" date={date} time={time} zone={zone}
                value={generated && generated.date === date && generated.time === time ? null : offsetAt}
                onChange={setOffsetAt} disabled={write.editsLocked || (!!generated && generated.date === date && generated.time === time)} />
            )}
            {!subject.is_deceased && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="-mt-2"
                onClick={() => {
                  setDate(today);
                  setTime("");
                }}
              >
                Now
              </Button>
            )}
            <Field label="Notes" htmlFor="ms-notes" hint="Optional.">
              <Textarea id="ms-notes" value={notes} onChange={(e) => setNotes(e.target.value)} />
            </Field>
            </fieldset>
            {displayedError && <p id="ms-error" className="text-sm text-destructive" role={write.error ? undefined : "alert"}>{displayedError.message}</p>}
            {savedNote && !write.error && <p role="status" className="text-sm">{savedNote}</p>}
            {write.phase !== "confirmed" && (
              <div className="[&_button]:min-h-11 [&_button]:min-w-11">
                <FormWriteError id="ms-write-error" write={write} onRetry={() => write.retry()} />
              </div>
            )}
            {unresolved && <p className="text-sm text-muted-foreground">Reloading or leaving this page won't keep these details. Check your saved history before starting a new entry.</p>}
            {unresolved && !write.canRetry && !write.busy && <>
              <Button type="button" variant="outline" onClick={() => setReviewed(true)}>I've checked saved history</Button>
              {reviewed && <>
                <p>Starting a new entry could create a duplicate if the earlier save completed.</p>
                <Button type="button" onClick={() => { write.startNewAfterReview(); resetFields(); }}>Start a new entry</Button>
              </>}
            </>}
            {softPrompt && !formError && (
              <p role="status" className="text-[13px] text-ochre">
                {softPrompt}
              </p>
            )}
            {softPrompt && confirmedUnusual && (
              <Button type="button" variant="outline" disabled={write.editsLocked} onClick={() => {
                setConfirmedUnusual(false);
                document.getElementById("ms-value")?.focus();
              }}>Go back</Button>
            )}
            <Button type="submit" className="w-full" disabled={write.editsLocked}>
              {write.busy && <Spinner className="size-4 text-primary-foreground" />}
              {/* The label follows the action: the first "Save" acknowledges the concern shown
                  above; only then does the button read "Save anyway" — and that click saves. */}
              {softPrompt && confirmedUnusual ? "Save anyway" : "Save"}
            </Button>
            <div className="flex flex-wrap justify-evenly gap-2 [&_button]:min-h-11">
              <Button type="button" variant="ghost" disabled={write.editsLocked} onClick={() => submitSingle("another")}>
                {softPrompt && confirmedUnusual ? "Save anyway & add another" : "Save & add another"}
              </Button>
              <Button type="button" variant="ghost" disabled={unresolved} onClick={() => switchMode("day")}>Enter several readings</Button>
              <Button type="button" variant="ghost" onClick={() => requestOpen(false)}>Cancel</Button>
            </div>
          </div>
          ) : (
          <div className="mt-4 space-y-4">
            <fieldset disabled={dayStarted} className="space-y-4">
              {header}
              {unitField("ms-unit")}
              <Field label="Date" htmlFor="ms-date" hint="The day these readings are from.">
                <Input id="ms-date" type="date" max={lastDay} value={date} onChange={(e) => setDate(e.target.value)}
                  aria-invalid={displayedError?.field === "date" || undefined} />
              </Field>
            </fieldset>
            {displayedError && <p id="ms-error" className="text-sm text-destructive" role="alert">{displayedError.message}</p>}
            {heldFor && heldFor.id !== member.id && (
              <p role="alert" className="text-sm text-ochre">
                {`These readings for ${heldFor.display_name} aren't confirmed yet. Retry them, or check ${heldFor.display_name}'s saved history, before entering readings for ${member.display_name}.`}
              </p>
            )}
            <p id="msd-decimal-hint" className="text-xs text-muted-foreground">{DECIMAL_HINT}</p>
            {/* Rows render here through their writers' portals (see DayRowWriter). */}
            <div ref={setRowsSlot} className="space-y-4" />
            {daySummary && <p role="status" className="text-sm font-medium">{daySummary}</p>}
            {dayUnresolved && !running && <p className="text-sm text-muted-foreground">Reloading or leaving this page won't keep these details. Check your saved history before starting a new entry.</p>}
            <div className="flex flex-wrap gap-2 [&_button]:min-h-11">
              <Button type="button" variant="outline" disabled={dayStarted || rows.length >= MAX_DAY_READINGS}
                onClick={() => setRows((all) => [...all, newDayRow()])}>Add row</Button>
              <Button type="button" variant="ghost" disabled={dayStarted || confirmedRows.size > 0} onClick={() => switchMode("single")}>Enter one reading</Button>
              <Button type="button" variant="outline" onClick={() => requestOpen(false)}>Cancel</Button>
            </div>
            {importHref
              ? <Button type="button" variant="link" className="min-h-11 px-0" onClick={() => goTo(importHref)}>Import readings from a file</Button>
              : <p className="text-sm text-muted-foreground">{IMPORT_UNAVAILABLE}</p>}
            {allSaved
              ? <Button type="button" className="w-full min-h-11" onClick={() => requestOpen(false)}>Done</Button>
              : <Button type="submit" className="w-full min-h-11" disabled={running}>
                  {running && <Spinner className="size-4 text-primary-foreground" />}
                  {pendingAck ? "Save readings anyway" : "Save readings"}
                </Button>}
          </div>
          )}
        </form>
      </DialogContent>
    </Dialog>
    {rows.map((row) => (
      <DayRowWriter key={row.id} id={row.id} owner={owner} isCurrent={isCurrent}
        onAcknowledged={onRowAcknowledged} onState={onRowState} expose={exposeRowWrite}
        onSendFailure={(id, failure) => { rowFailures.current.set(id, failure); }}
        slot={open && mode === "day" ? rowsSlot : null}
        view={{
          index: rows.indexOf(row), draft: row, onChange: (patch) => updateRow(row.id, patch),
          metric, paired, date, zone, error: rowErrors[row.id] ?? null,
          softPrompt: row.softAck ? rowPrompt(row) : null, hintId: "msd-decimal-hint", running,
          onRetry: () => { void runDay(); },
          onRemove: rows.length > 1 && !dayStarted ? () => setRows((all) => all.filter((r) => r.id !== row.id)) : undefined,
        }} />
    ))}
    <LeaveFormDialog open={confirmLeave} onOpenChange={(o) => { setConfirmLeave(o); if (!o) setLeaveTo(null); }} onLeave={() => {
        const href = leaveTo; setLeaveTo(null); setOpen(false);
        if (href) navigate(href);
      }} />
    </>
  );
}
