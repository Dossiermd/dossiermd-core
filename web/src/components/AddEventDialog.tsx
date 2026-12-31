import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlarmClock, CalendarPlus } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { Field } from "@/components/ui/label";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Spinner } from "@/components/ui/feedback";
import { Switch } from "@/components/ui/switch";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { clinicalTextFieldErrors } from "@/lib/clinicalText";
import { useFormWrite, type FormWriteHandle, type WriteSnapshot } from "@/lib/useFormWrite";
import { newIdempotencyKey } from "@/lib/idempotency";
import { DECEASED_NO_REMINDERS, DeceasedNotice } from "@/components/DeceasedNotice";
import { FormWriteError } from "@/components/FormWriteError";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import type { Schemas } from "@/lib/schema";
import { eventTimezone } from "@/lib/eventActions";
import { adoptZoneLabel, proposalZoneNote } from "@/lib/zoneNote";
import { EVENT_TYPES, METRICS, metricLabel, reminderZoneMissing } from "@/lib/schedule";
import { useOptionalOperatorFlag } from "@/lib/featureFlags";
import { SCREENINGS } from "@/lib/screening";
import { cn, effectiveTimeZone, today } from "@/lib/utils";
import { livingFirst } from "@/components/MemberChip";
import type { CalendarEvent, EventDraft, EventType, Member, MetricType, RecurrenceUnit } from "@/lib/types";

// Mon=0 … Sun=6 (Python/back-end weekday convention).
const WEEKDAYS = [
  { value: 0, short: "Mon" },
  { value: 1, short: "Tue" },
  { value: 2, short: "Wed" },
  { value: 3, short: "Thu" },
  { value: 4, short: "Fri" },
  { value: 5, short: "Sat" },
  { value: 6, short: "Sun" },
];
type EndMode = "never" | "on" | "after";

const parseWeekdays = (csv: string | null | undefined): Set<number> =>
  new Set(
    (csv ?? "")
      .split(",")
      .map(Number)
      .filter((n) => Number.isInteger(n) && n >= 0 && n <= 6),
  );

/**
 * Schedule a new event, or — when `event` is passed — edit an existing one
 * (including its recurrence). One form for both flows so create and edit never
 * diverge. In edit mode it PATCHes via updateEvent and the person is fixed.
 *
 * `draft` prefills a fresh form (e.g. an appointment found in a forwarded email).
 * `onSubmitDraft` collects the edited values for the host's request instead of calling
 * the API, showing only the fields an EventDraft carries.
 */
export function AddEventDialog({
  familyId,
  members = [],
  event,
  trigger,
  onSaved,
  defaultType = "appointment",
  customReminder = false,
  defaultMemberId,
  allowMultipleMembers = false,
  open: controlledOpen,
  onOpenChange,
  hideTrigger = false,
  draft,
  onSubmitDraft,
  timeNote,
}: {
  familyId: string;
  members?: Member[];
  event?: CalendarEvent;
  trigger?: ReactNode;
  onSaved?: () => void;
  // Initial event type for a fresh event (e.g. the Reminders page opens it on
  // "measurement"). Ignored in edit mode, which uses the event's own type.
  defaultType?: EventType;
  /** A fresh reminder the person words themselves. Ignored in edit mode, which reads the event. */
  customReminder?: boolean;
  /** Pre-selected person for a fresh event (e.g. the active member on a member-scoped
   *  page). Falls back to "self". */
  defaultMemberId?: string;
  /** Let a fresh event be booked for several people at once — the same event is created
   *  once per selected member (each gets its own reminder + can be resolved separately).
   *  Used by "Book a class". Ignored in edit mode. */
  allowMultipleMembers?: boolean;
  /** Optional controlled-open — lets a host (e.g. the header quick-add) open this
   *  dialog programmatically. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** Render no trigger at all — for a host that owns the open state entirely. */
  hideTrigger?: boolean;
  /** Prefill a fresh form. Ignored in edit mode. */
  draft?: EventDraft;
  /** Return the edited values instead of saving. Ignored in edit mode. */
  onSubmitDraft?: (d: EventDraft) => void;
  /** Explain the wall-clock zone when editing a forwarded-email proposal. */
  timeNote?: string;
}) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const isEdit = !!event;
  // A forwarded-email proposal: the host owns the person and the write.
  const collect = !isEdit && !!onSubmitDraft;
  const initialDraft = isEdit ? undefined : draft;
  // A custom reminder: its type is fixed, and it needs a title.
  // TWIN: Android ui/WriteDialogs.kt ↔ iOS Screens/WriteDialogs.swift AddEventDialog.
  const custom = !collect && (event ? event.event_type === "other" && !!event.is_reminder : customReminder);
  // Opened from the Reminders page: the dialog is a reminder creator. The type is fixed, the
  // appointment-style "remind me N days before" is dropped and it starts today, every day.
  // A sleep reminder is a nudge to log the night, at bedtime.
  const sleep = !collect && (event?.event_type ?? defaultType) === "sleep";
  const reminderMode = !isEdit && !collect && (custom || sleep || defaultType === "measurement");
  const freshTitle = !isEdit && sleep ? "Log your sleep" : "";
  const freshTime = !isEdit && sleep ? "22:00" : "";
  const freshType: EventType = custom ? "other" : defaultType;
  const freshDate = reminderMode ? today() : "";
  const freshUnit: RecurrenceUnit = reminderMode ? "day" : "year";
  const [internalOpen, setInternalOpen] = useState(controlledOpen ?? false);
  const open = internalOpen;
  const setOpen = (o: boolean) => {
    onOpenChange?.(o);
    setInternalOpen(o);
  };
  const initialMemberId =
    event?.member_id ?? initialDraft?.member_id ?? defaultMemberId ?? members.find((m) => m.is_self)?.id ?? "";
  const [memberId, setMemberId] = useState(initialMemberId);
  // Multi-person booking (classes): a set of members the event is created for.
  const [memberIds, setMemberIds] = useState<Set<string>>(
    () => new Set(initialMemberId ? [initialMemberId] : []),
  );

  // A shared dialog can stay mounted while its host changes from one person's calendar to
  // another. Refresh its owner while closed so reopening cannot silently create for the old
  // person (or the signed-in user).
  useEffect(() => {
    if (isEdit || open || captured.current) return;
    setMemberId(initialMemberId);
    setMemberIds(new Set(initialMemberId ? [initialMemberId] : []));
  }, [initialMemberId, isEdit, open]);
  const multiMember = allowMultipleMembers && !isEdit && !collect;
  const toggleMember = (id: string) =>
    setMemberIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const [type, setType] = useState<EventType>(event?.event_type ?? freshType);
  const [metric, setMetric] = useState<MetricType>(event?.metric_type ?? "weight");
  const [customMetric, setCustomMetric] = useState(event?.custom_metric ?? "");
  // Which screening a "Screening" event is: what the Screening page counts, whatever the title.
  // TWIN: Android ui/WriteDialogs.kt ↔ iOS Screens/WriteDialogs.swift AddEventDialog.
  const [screeningKey, setScreeningKey] = useState(event?.screening_key ?? "");
  const offersScreenings = useOptionalOperatorFlag()?.("screening") ?? false;
  const [title, setTitle] = useState(event?.title ?? initialDraft?.title ?? freshTitle);
  const [date, setDate] = useState(event?.scheduled_for ?? initialDraft?.scheduled_for ?? freshDate);
  const [time, setTime] = useState(event?.scheduled_time ?? initialDraft?.scheduled_time ?? freshTime);
  const [adoptZone, setAdoptZone] = useState(false);
  const [reminderDays, setReminderDays] = useState(String(event?.reminder_days_before ?? 7));
  const [repeats, setRepeats] = useState(event ? !!event.recurrence_interval : reminderMode);
  const [interval, setInterval] = useState(String(event?.recurrence_interval ?? 1));
  const [unit, setUnit] = useState<RecurrenceUnit>(event?.recurrence_unit ?? freshUnit);
  const [weekdays, setWeekdays] = useState<Set<number>>(() =>
    parseWeekdays(event?.recurrence_weekdays),
  );
  const [endMode, setEndMode] = useState<EndMode>(
    event?.recurrence_until ? "on" : event?.recurrence_count != null ? "after" : "never",
  );
  const [until, setUntil] = useState(event?.recurrence_until ?? "");
  const [count, setCount] = useState(String(event?.recurrence_count ?? 10));
  const [notes, setNotes] = useState(event?.notes ?? "");
  const [location, setLocation] = useState(event?.location ?? initialDraft?.location ?? "");
  // 16 KiB of UTF-8 per free-text field, checked before anything is sent or collected.
  const [textErrors, setTextErrors] = useState<Partial<Record<"title" | "notes" | "location", string>>>({});

  // A draft host can keep the dialog mounted. Reseed only when it opens, so a new
  // draft object on a host rerender never overwrites an edit in progress.
  const wasOpen = useRef(open);
  useEffect(() => {
    if (open && !wasOpen.current && draft && !isEdit) {
      setMemberId(draft.member_id);
      setMemberIds(new Set(draft.member_id ? [draft.member_id] : []));
      setTitle(draft.title ?? "");
      setDate(draft.scheduled_for);
      setTime(draft.scheduled_time ?? "");
      setLocation(draft.location ?? "");
    }
    wasOpen.current = open;
  }, [open, draft, isEdit]);

  // A reminder, as opposed to an appointment or a forwarded-email proposal.
  const reminder = custom || sleep || (!collect && type === "measurement");
  const zoneNote = event ? proposalZoneNote(event.timezone ?? null, effectiveTimeZone()) : timeNote;

  const [attempts, setAttempts] = useState<EventCreateAttempt[]>([]);
  const [writes, setWrites] = useState<Record<string, EventCreateHandle>>({});
  const acknowledged = useRef(new Set<string>());
  const [confirmLeave, setConfirmLeave] = useState(false);
  const captured = useRef(false);
  const locked = attempts.length > 0 && (Object.keys(writes).length < attempts.length || Object.values(writes).some((w) => w.editsLocked));

  const toggleWeekday = (d: number) =>
    setWeekdays((prev) => {
      const next = new Set(prev);
      if (next.has(d)) next.delete(d);
      else next.add(d);
      return next;
    });

  const reset = () => {
    setMemberId(initialMemberId);
    setCustomMetric("");
    setScreeningKey("");
    setTitle(freshTitle);
    setDate(freshDate);
    setTime(freshTime);
    setReminderDays("7");
    setRepeats(reminderMode);
    setInterval("1");
    setUnit(freshUnit);
    setWeekdays(new Set());
    setEndMode("never");
    setUntil("");
    setCount("10");
    setNotes("");
    setLocation("");
    setTextErrors({});
    setMemberIds(new Set(initialMemberId ? [initialMemberId] : []));
    setAttempts([]); setWrites({}); acknowledged.current.clear(); captured.current = false;
  };

  // Common fields; recurrence sent as explicit null when off so editing can CLEAR
  // a previously-recurring schedule (PATCH only changes fields that are present).
  const payload = () => ({
    event_type: type,
    is_reminder: custom,
    metric_type: type === "measurement" ? metric : null,
    custom_metric:
      type === "measurement" && metric === "other" ? customMetric.trim() || null : null,
    screening_key: type === "screening" ? screeningKey || null : null,
    title:
      title ||
      (type === "measurement"
        ? `Measure ${metric === "other" ? customMetric.trim() || "reading" : metricLabel(metric).toLowerCase()}`
        : title),
    scheduled_for: date,
    scheduled_time: time || null,
    timezone: eventTimezone(time, event, adoptZone),
    // A reminder fires on the day itself — no appointment-style advance notice.
    reminder_days_before: reminder ? 0 : Number(reminderDays),
    recurrence_interval: repeats ? Number(interval) : null,
    recurrence_unit: repeats ? unit : null,
    recurrence_weekdays:
      repeats && unit === "week" && weekdays.size
        ? [...weekdays].sort((a, b) => a - b).join(",")
        : null,
    recurrence_until: repeats && endMode === "on" && until ? until : null,
    recurrence_count: repeats && endMode === "after" && count ? Number(count) : null,
    notes: notes || null,
    location: location || null,
  });

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["events", familyId] });
    qc.invalidateQueries({ queryKey: ["notifications", familyId] });
  };
  const mutation = useMutation({
    mutationFn: () => api.updateEvent(familyId, event!.id, payload()),
    onSuccess: () => { refresh(); toast.success("Event updated"); setOpen(false); onSaved?.(); },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not save."),
  });
  const report = (id: string, write: EventCreateHandle) => setWrites((old) => ({ ...old, [id]: write }));
  const confirm = (id: string) => {
    acknowledged.current.add(id);
    refresh();
    if (acknowledged.current.size !== attempts.length) return;
    toast.success(reminder ? "Reminder added" : multiMember ? `Booked for ${attempts.length} people` : "Event scheduled");
    setOpen(false); reset(); onSaved?.();
  };
  const requestOpen = (next: boolean) => {
    if (!next && attempts.some(({ owner: { subjectId } }) =>
      !acknowledged.current.has(subjectId) && (writes[subjectId]?.unconfirmed ?? true))) { setConfirmLeave(true); return; }
    setOpen(next);
    if (!next && !isEdit && attempts.length === 0) reset();
  };
  useEffect(() => {
    if (controlledOpen !== undefined && controlledOpen !== open) requestOpen(controlledOpen);
    // Controlled hosts ask to close; an unresolved attempt still needs confirmation.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [controlledOpen]);
  useEffect(() => {
    const clear = () => { reset(); setConfirmLeave(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const ownerScope = `${familyId}|${user?.id}|${epoch}`;
  const previousScope = useRef(ownerScope);
  useEffect(() => {
    if (previousScope.current !== ownerScope) { previousScope.current = ownerScope; reset(); }
  }, [ownerScope]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!locked) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [locked]);

  return (
    <>
    {attempts.map((attempt) => <EventCreateChild key={attempt.owner.subjectId} attempt={attempt} report={report} onConfirmed={confirm} />)}
    <Dialog open={open} onOpenChange={requestOpen}>
      {!hideTrigger && (
        <DialogTrigger asChild>
          {trigger ??
            (reminderMode ? (
              <Button>
                <AlarmClock /> Add reminder
              </Button>
            ) : (
              <Button>
                <CalendarPlus /> Add event
              </Button>
            ))}
        </DialogTrigger>
      )}
      <DialogContent>
        <form aria-describedby={Object.keys(writes).map((id) => `event-write-${id}`).join(" ") || undefined}
          onSubmit={(e) => {
            e.preventDefault();
            const tooLong = clinicalTextFieldErrors({ title, notes, location }, ["title", "notes", "location"] as const);
            setTextErrors(tooLong);
            if (Object.keys(tooLong).length > 0) return;
            if (collect) {
              onSubmitDraft!({
                member_id: memberId,
                scheduled_for: date,
                scheduled_time: time || null,
                title: title || null,
                location: location || null,
              });
              setOpen(false);
              return;
            }
            if (multiMember && memberIds.size === 0) {
              toast.error("Pick at least one person.");
              return;
            }
            if (isEdit) { mutation.mutate(); return; }
            if (captured.current && locked) return;
            captured.current = true;
            const body = payload();
            // TWIN: Android ClassBookingDialog / iOS AddEventDialog. A definite refusal
            // permits correction of unfinished children, retaining every key, age and target.
            if (attempts.length > 0) {
              setAttempts(attempts.map((attempt) => {
                const id = attempt.owner.subjectId;
                if (acknowledged.current.has(id)) return attempt;
                const reviewed = writes[id]?.phase === "editing" && writes[id]?.snapshot === null;
                return { ...attempt, ...(reviewed ? {
                  key: newIdempotencyKey(), capturedAtMs: Date.now(), capturedMonoMs: performance.now(),
                } : {}), body: { member_id: id, ...body } };
              }));
              return;
            }
            setAttempts((multiMember ? [...memberIds] : [memberId]).map((id) => ({
              owner: { epoch, userId: user?.id ?? "", familyId, subjectId: id, endpoint: "events" },
              body: { member_id: id, ...body },
              key: newIdempotencyKey(), capturedAtMs: Date.now(), capturedMonoMs: performance.now(),
            })));
          }}
        >
          <DialogHeader>
            <DialogTitle>
              {collect
                ? "Edit event"
                : isEdit
                  ? reminder
                    ? "Edit reminder"
                    : "Edit event"
                  : reminderMode
                    ? "Add a reminder"
                    : "Schedule an event"}
            </DialogTitle>
            <DialogDescription>
              {isEdit || collect
                ? "Update the details, schedule, or repeats."
                : custom
                  ? "A nudge in your own words. We’ll remind you on each day it’s due, from the time you set."
                : sleep
                  ? "A nudge to log how you slept. We’ll remind you on each day it’s due, from the time you set."
                : reminderMode
                  ? "A recurring nudge to log a reading (weight, blood pressure, …). We’ll remind you on each day it’s due, from the time you set."
                  : "An appointment, test, or vaccination — set it to repeat and we’ll remind you."}
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={locked || mutation.isPending} className="mt-4 space-y-4">
            {!isEdit && !collect &&
              (multiMember ? (
                <Field label="People" htmlFor="ev-members">
                  <div
                    id="ev-members"
                    className="max-h-44 space-y-0.5 overflow-auto rounded-md border border-line p-1.5"
                  >
                    {members.map((m) => (
                      <label
                        key={m.id}
                        className="flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-sm hover:bg-muted"
                      >
                        <input
                          type="checkbox"
                          className="size-4 accent-primary"
                          checked={memberIds.has(m.id)}
                          disabled={attempts.length > 0}
                          onChange={() => toggleMember(m.id)}
                        />
                        <span>
                          {m.display_name}
                          {m.is_self ? " (you)" : ""}
                          {m.is_deceased ? " (deceased)" : ""}
                        </span>
                      </label>
                    ))}
                  </div>
                  <p className="mt-1 text-xs text-muted-foreground">
                    Each person gets their own class booking and reminder.
                  </p>
                </Field>
              ) : (
                <Field label="Person" htmlFor="ev-member">
                  <Select
                    id="ev-member"
                    required
                    value={memberId}
                    onChange={(e) => setMemberId(e.target.value)}
                  >
                    <option value="">Select…</option>
                    {livingFirst(members).map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.display_name}
                        {m.is_self ? " (you)" : ""}
                        {m.is_deceased ? " (deceased)" : ""}
                      </option>
                    ))}
                  </Select>
                  <DeceasedNotice person={members.find((m) => m.id === memberId)}>{DECEASED_NO_REMINDERS}</DeceasedNotice>
                </Field>
              ))}
            {!reminderMode && !collect && !custom && !sleep && (
              <div className="grid grid-cols-2 gap-3">
                <Field label="Type" htmlFor="ev-type">
                  <Select id="ev-type" value={type} onChange={(e) => setType(e.target.value as EventType)}>
                    {/* A medication's reminders come from its own schedule. */}
                    {EVENT_TYPES.filter((t) => t.value !== "medication" || event?.event_type === "medication").map((t) => (
                      <option key={t.value} value={t.value}>
                        {t.label}
                      </option>
                    ))}
                  </Select>
                </Field>
                {/* "Remind me N days before" is an appointment concept; a measurement
                    reminder fires on the day, so it's hidden for those. */}
                {type !== "measurement" && (
                  <Field label="Remind me" htmlFor="ev-remind" hint="Days before.">
                    <Input
                      id="ev-remind"
                      type="number"
                      min={0}
                      max={365}
                      value={reminderDays}
                      onChange={(e) => setReminderDays(e.target.value)}
                    />
                  </Field>
                )}
              </div>
            )}
            {!collect && offersScreenings && type === "screening" && (
              <Field
                label="Which screening?"
                htmlFor="ev-screening"
                hint="Choose one to count this on the Screening page."
              >
                <Select id="ev-screening" value={screeningKey} onChange={(e) => setScreeningKey(e.target.value)}>
                  <option value="">Not in this list</option>
                  {SCREENINGS.map((s) => (
                    <option key={s.key} value={s.key}>
                      {s.label}
                    </option>
                  ))}
                </Select>
              </Field>
            )}
            {!collect && type === "measurement" && (
              <Field label="Measurement" htmlFor="ev-metric" hint="What to record each time.">
                <Select
                  id="ev-metric"
                  value={metric}
                  onChange={(e) => setMetric(e.target.value as MetricType)}
                >
                  {METRICS.map((m) => (
                    <option key={m.value} value={m.value}>
                      {m.label}
                    </option>
                  ))}
                </Select>
              </Field>
            )}
            {!collect && type === "measurement" && metric === "other" && (
              <Field
                label="Custom metric name"
                htmlFor="ev-custom-metric"
                hint="Use the exact series name (e.g. hydration) so logging it clears this reminder."
              >
                <Input
                  id="ev-custom-metric"
                  value={customMetric}
                  onChange={(e) => setCustomMetric(e.target.value)}
                  placeholder="e.g. hydration"
                />
              </Field>
            )}
            <Field
              label="Title"
              htmlFor="ev-title"
              error={textErrors.title}
              hint={!collect && type === "measurement" ? "Optional — defaults to the measurement name." : undefined}
            >
              <Input
                id="ev-title"
                required={collect || type !== "measurement"}
                autoFocus
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder={
                  !collect && type === "measurement" ? `Measure ${metricLabel(metric).toLowerCase()}` : custom ? "e.g. Change the water filter" : "e.g. Diabetic eye screening"
                }
              />
            </Field>
            <div className="grid grid-cols-2 gap-3">
              <Field
                label={reminder ? "Start date" : "Date"}
                htmlFor="ev-date"
                hint={reminder ? "When the reminder series begins." : undefined}
              >
                <Input id="ev-date" type="date" required value={date} onChange={(e) => setDate(e.target.value)} />
              </Field>
              <Field label="Time" htmlFor="ev-time" hint={reminder ? "Optional. Without one, it shows all day." : "Optional."}>
                <Input id="ev-time" type="time" value={time} onChange={(e) => setTime(e.target.value)} aria-describedby={zoneNote ? "ev-time-note" : undefined} />
                {zoneNote && <p id="ev-time-note" className="text-xs text-muted-foreground">{zoneNote}</p>}
                {event && time === event.scheduled_time && reminderZoneMissing(event) && (
                  <div className="mt-2 flex items-center justify-between gap-2">
                    <label htmlFor="ev-zone" className="text-xs text-muted-foreground">{adoptZoneLabel(effectiveTimeZone())}</label>
                    <Switch id="ev-zone" checked={adoptZone} onCheckedChange={setAdoptZone} />
                  </div>
                )}
              </Field>
            </div>

            {collect ? (
              <Field label="Location" htmlFor="ev-loc" error={textErrors.location}>
                <Input id="ev-loc" value={location} onChange={(e) => setLocation(e.target.value)} />
              </Field>
            ) : (
              <Disclosure label="Repeat & details" defaultOpen={isEdit || reminderMode}>
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <label htmlFor="ev-repeats" className="text-sm font-medium">
                      Repeats
                    </label>
                    <p className="text-xs text-muted-foreground">Set a recurring schedule.</p>
                  </div>
                  <Switch id="ev-repeats" checked={repeats} onCheckedChange={setRepeats} />
                </div>

                {repeats && (
                  <>
                    <Field label="Frequency" htmlFor="ev-interval">
                      <div className="flex items-center gap-2">
                        <span className="shrink-0 text-sm text-muted-foreground">Every</span>
                        <Input
                          id="ev-interval"
                          type="number"
                          min={1}
                          max={120}
                          className="w-20 shrink-0"
                          value={interval}
                          onChange={(e) => setInterval(e.target.value)}
                          aria-label="Interval"
                        />
                        <Select
                          className="min-w-0 flex-1"
                          value={unit}
                          onChange={(e) => setUnit(e.target.value as RecurrenceUnit)}
                          aria-label="Unit"
                        >
                          <option value="day">day(s)</option>
                          <option value="week">week(s)</option>
                          <option value="month">month(s)</option>
                          <option value="year">year(s)</option>
                        </Select>
                      </div>
                    </Field>

                    {unit === "week" && (
                      <div className="space-y-1.5">
                        <p className="text-sm font-medium">
                          On days{" "}
                          <span className="font-normal text-muted-foreground">
                            (leave empty to use the start day)
                          </span>
                        </p>
                        <div className="flex flex-wrap gap-1.5">
                          {WEEKDAYS.map((d) => {
                            const on = weekdays.has(d.value);
                            return (
                              <button
                                key={d.value}
                                type="button"
                                aria-pressed={on}
                                onClick={() => toggleWeekday(d.value)}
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
                      </div>
                    )}

                    <div className="grid grid-cols-2 gap-3">
                      <Field label="Ends" htmlFor="ev-ends">
                        <Select
                          id="ev-ends"
                          value={endMode}
                          onChange={(e) => setEndMode(e.target.value as EndMode)}
                        >
                          <option value="never">Never</option>
                          <option value="on">On date</option>
                          <option value="after">After N times</option>
                        </Select>
                      </Field>
                      {endMode === "on" && (
                        <Field label="End date" htmlFor="ev-until">
                          <Input
                            id="ev-until"
                            type="date"
                            min={date || undefined}
                            value={until}
                            onChange={(e) => setUntil(e.target.value)}
                          />
                        </Field>
                      )}
                      {endMode === "after" && (
                        <Field label="Occurrences" htmlFor="ev-count">
                          <Input
                            id="ev-count"
                            type="number"
                            min={1}
                            max={1000}
                            value={count}
                            onChange={(e) => setCount(e.target.value)}
                          />
                        </Field>
                      )}
                    </div>
                  </>
                )}

                <Field label="Location" htmlFor="ev-loc" error={textErrors.location}>
                  <Input id="ev-loc" value={location} onChange={(e) => setLocation(e.target.value)} />
                </Field>
                <Field label="Notes" htmlFor="ev-notes" error={textErrors.notes}>
                  <Textarea id="ev-notes" value={notes} onChange={(e) => setNotes(e.target.value)} />
                </Field>
              </Disclosure>
            )}

            <Button type="submit" className="w-full" disabled={mutation.isPending}>
              {mutation.isPending && <Spinner className="size-4 text-primary-foreground" />}
              {isEdit || collect ? "Save changes" : reminderMode ? "Add reminder" : "Schedule"}
            </Button>
          </fieldset>
          {multiMember && attempts.length > 0 && <p role="status" className="mt-3 text-sm">Booked for {acknowledged.current.size} of {attempts.length}</p>}
          {Object.entries(writes).map(([id, write]) => <div key={id} className="mt-2 space-y-1">
            {multiMember && <p className="text-sm font-medium">{members.find((member) => member.id === id)?.display_name ?? "Person"}: {acknowledged.current.has(id) ? "Booked" : "Not confirmed"}</p>}
            <FormWriteError id={`event-write-${id}`} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
          </div>)}
        </form>
      </DialogContent>
    </Dialog>
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => setOpen(false)} />
    </>
  );
}

type EventCreateHandle = FormWriteHandle<Schemas["EventCreate"], CalendarEvent>;
type EventCreateAttempt = WriteSnapshot<Schemas["EventCreate"]>;
// Each selected person owns the canonical primitive for its entire mounted attempt, even
// while the dialog is hidden. Confirmed children never participate in another child's Retry.
function EventCreateChild({ attempt, report, onConfirmed }: {
  attempt: EventCreateAttempt;
  report: (id: string, write: EventCreateHandle) => void;
  onConfirmed: (id: string) => void;
}) {
  const write = useFormWrite<Schemas["EventCreate"], CalendarEvent>({
    owner: attempt.owner,
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createEvent(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => onConfirmed(attempt.owner.subjectId),
  });
  useEffect(() => { write.correct(attempt.body); void write.submit(attempt.body, attempt); }, [attempt]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { report(attempt.owner.subjectId, write); }, [write.phase, write.failureRevision]); // eslint-disable-line react-hooks/exhaustive-deps
  return null;
}
