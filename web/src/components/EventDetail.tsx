import { RegimenEventDisplayProvider, useLiveRegimenDisplay } from "@/components/RegimenEventDisplay";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  Ban,
  CalendarPlus,
  Calendar as CalendarIcon,
  Check,
  CircleSlash,
  ClipboardCheck,
  FlaskConical,
  MapPin,
  Moon,
  Pencil,
  Pill,
  RefreshCw,
  ScanSearch,
  Stethoscope,
  Syringe,
  Trash2,
  User,
} from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { AddEventDialog } from "@/components/AddEventDialog";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { FormError } from "@/components/ui/form-error";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { IconTile, type Tone } from "@/components/ui/section";
import { deleteFailure, deleteLanded } from "@/lib/deleteFailure";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { canRescheduleEvent, eventTimeLabel, rescheduledEventCreate } from "@/lib/eventActions";
import { createOutcomeUnknown, newIdempotencyKey } from "@/lib/idempotency";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { useAuth } from "@/providers/AuthProvider";
import type { Schemas } from "@/lib/schema";
import { eventStatusBadge, eventTypeLabel, isEventOverdue, recurrenceLabel, relativeDay } from "@/lib/schedule";
import type { CalendarEvent, EventType } from "@/lib/types";
import { useMinuteClock } from "@/lib/useMinuteClock";
import { cn, formatDate, today } from "@/lib/utils";

/** Per-event-type tinted tile tone + glyph for the detail header (mirrors the
 *  category colour-coding used across list rows). */
const EVENT_TONE: Record<string, Tone> = {
  appointment: "ochre",
  test: "steel",
  screening: "plum",
  vaccination: "sage",
  treatment: "clay",
  review: "teal",
  medication: "clay",
  measurement: "teal",
  supplement: "sage",
  sleep: "plum",
  other: "muted",
};

function EventGlyph({ type }: { type: EventType }) {
  switch (type) {
    case "appointment":
    case "review":
      return <Stethoscope />;
    case "test":
      return <FlaskConical />;
    case "screening":
      return <ScanSearch />;
    case "vaccination":
      return <Syringe />;
    case "medication":
    case "supplement":
      return <Pill />;
    case "measurement":
      return <Activity />;
    case "sleep":
      return <Moon />;
    case "treatment":
      return <ClipboardCheck />;
    default:
      return <CalendarIcon />;
  }
}

type Outcome = "completed" | "cancelled" | "missed";

// Idempotency-Keys for resolving an event. Module scope, so the calendar row, this view
// and EventPage share them and they outlive a remount (closing and reopening the dialog, or a
// rolled row moving to another agenda section). A key follows the OCCURRENCE, not the calendar
// day: the same occurrence keeps its key across local midnight (a 23:55 resolve whose response
// was lost is retried at 00:05 from a row still showing that day). It also remembers the local
// day it was made `on`, so an open tab that lives for days cannot let a lost response nobody
// retried answer the NEXT occurrence's resolve as a replay (nothing logged, "Marked attended").
//   event id → the key of a resolve not yet confirmed, and the occurrence its first attempt was
//   made on;
const pendingResolveKeys = new Map<string, { key: string; day: string; on: string; capturedAt: number; status: Outcome; uncertain?: boolean }>();
//   `event id|occurrence` → the key that a confirmed resolve of that occurrence used.
const resolvedOccurrenceKeys = new Map<string, string>();
window.addEventListener(LOCAL_PHI_CLEARED_EVENT, () => { pendingResolveKeys.clear(); resolvedOccurrenceKeys.clear(); });

/** An edit PATCHes the date its form holds, which can put the event back on an occurrence that
 *  was already resolved — resolving it again is a new resolve, not a replay of the old one. */
function forgetResolvedOccurrences(familyId: string, eventId: string) {
  for (const k of resolvedOccurrenceKeys.keys()) {
    if (k.startsWith(`${sessionEpoch()}|${familyId}|${eventId}|`)) resolvedOccurrenceKeys.delete(k);
  }
}

/**
 * Resolve an event under an Idempotency-Key, so a retry after a lost response is answered from
 * the first attempt instead of resolving again.
 *
 * Resolving a living reminder (a daily supplement or reading) logs it and rolls the SAME row on
 * to its next day. The client cannot tell a lost response from a failed request, and a refetch
 * in between (SSE reconnect, refetch-on-reconnect) already shows that next day. An explicit
 * Retry owns its frozen key and outcome even then. Another launcher may reuse the key only
 * for the same occurrence and outcome; conflicting actions require history review. Keyed by
 * the day on screen instead, the retry logged a phantom dose for tomorrow, which
 * also silenced tomorrow's reminder. Twins: Android `CalendarScreen.kt` / iOS `CalendarScreen.swift`
 * (a frozen resolve attempt retained by each event detail).
 *
 * The key follows the OCCURRENCE, not the calendar day: an unconfirmed key is kept past midnight
 * while the row still shows the occurrence it was made for, and is replaced only on a later day
 * AND a different occurrence. A confirmed key is remembered for the occurrence it resolved, on
 * any day, so a tap on a row that has not refreshed yet replays rather than resolving the next
 * occurrence; the next occurrence gets a fresh key.
 */
export async function resolveEventKeyed(
  familyId: string,
  event: CalendarEvent,
  status: Outcome,
  createKey?: string,
): Promise<CalendarEvent> {
  const scope = `${sessionEpoch()}|${familyId}|${event.id}`;
  let key = resolvedOccurrenceKeys.get(`${scope}|${event.scheduled_for}`);
  let frozenStatus = status;
  let day = event.scheduled_for;
  if (!key) {
    let pending = pendingResolveKeys.get(scope);
    if (pending) {
      const age = Date.now() - pending.capturedAt;
      if (age < 0 || age >= 6 * 86400000) {
        pendingResolveKeys.delete(scope);
        throw new ApiError(409, "Check saved history before starting a new attempt.", undefined, true);
      }
      const ownsAttempt = createKey === pending.key;
      const sameOccurrence = event.scheduled_for === pending.day;
      if (!ownsAttempt && !sameOccurrence && today() > pending.on) pending = undefined;
      else if ((!ownsAttempt && !sameOccurrence) || status !== pending.status) {
        throw new ApiError(409, "Check saved history before starting a different resolve.", undefined, true);
      }
    }
    if (!pending) {
      pending = { key: createKey ?? newIdempotencyKey(), day: event.scheduled_for, on: today(), capturedAt: Date.now(), status };
      pendingResolveKeys.set(scope, pending);
    }
    key = pending.key; frozenStatus = pending.status; day = pending.day;
  }
  const attempt = pendingResolveKeys.get(scope);
  let next: CalendarEvent;
  try {
    next = await api.resolveEvent(familyId, event.id, frozenStatus, day, { idempotencyKey: key });
  } catch (error) {
    // A refusal the person can correct stored nothing, so the next tap may choose another outcome.
    // After an answer that was lost, the first outcome stays: it may have been recorded.
    if (attempt?.key === key) {
      if (createOutcomeUnknown(error)) attempt.uncertain = true;
      else if (!attempt.uncertain && error instanceof ApiError && (error.status === 422 || error.status === 428)) pendingResolveKeys.delete(scope);
    }
    throw error;
  }
  const pending = pendingResolveKeys.get(scope);
  if (pending?.key === key) {
    pendingResolveKeys.delete(scope);
    resolvedOccurrenceKeys.set(`${scope}|${pending.day}`, key);
  }
  return next;
}

/** Explicit history review retires shared pending authority before a fresh resolve action. */
export function forgetPendingEventResolve(familyId: string, eventId: string) {
  pendingResolveKeys.delete(`${sessionEpoch()}|${familyId}|${eventId}`);
}

const OUTCOME_TOAST: Record<Outcome, string> = {
  completed: "Marked attended",
  cancelled: "Marked cancelled",
  missed: "Marked missed",
};

/**
 * Full event detail + actions (resolve / reschedule / delete) with NO outer
 * chrome, so it renders identically inside `EventDetailDialog` (a modal) and
 * `EventPage` (a routable page) — one implementation, per the component-
 * centralisation principle. `onDone` fires after an action that should close the
 * view: the dialog closes; the page navigates back to the calendar.
 */
export function EventDetailBody(props: Parameters<typeof EventDetailContent>[0]) {
  return <RegimenEventDisplayProvider familyId={props.familyId}><EventDetailContent {...props} /></RegimenEventDisplayProvider>;
}
function EventDetailContent({
  familyId,
  event,
  memberName,
  onDone,
  onPendingChange,
  renderContent,
  inDialog = false,
}: {
  familyId: string;
  event: CalendarEvent;
  memberName: string;
  onDone: () => void;
  onPendingChange?: (pending: boolean) => void;
  renderContent?: (content: React.ReactNode) => React.ReactNode;
  inDialog?: boolean;
}) {
  useFormatPreferences();
  const { display } = useLiveRegimenDisplay();
  const view = display(event);
  const qc = useQueryClient();
  const { user } = useAuth();
  const [confirmDel, setConfirmDel] = useState(false);
  const [rescheduling, setRescheduling] = useState(false);
  const [newDate, setNewDate] = useState("");
  // Cancelling a RECURRING event asks whether to cancel just this occurrence or the whole
  // series; a one-off cancels straight away.
  const [cancelChoice, setCancelChoice] = useState(false);

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["events", familyId] });
    qc.invalidateQueries({ queryKey: ["notifications", familyId] });
    // A supplement reminder's "set" state is delivered on the supplements query (reminder_times
    // / reminder_event_id), NOT on ["events"], so cancelling/deleting one here would otherwise
    // leave the Supplements page stale. All other reminder surfaces key off ["events", familyId].
    qc.invalidateQueries({ queryKey: ["supplements", familyId] });
  };

  const resolve = useFormWrite<{ event: CalendarEvent; status: Outcome }, CalendarEvent>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: event.id, endpoint: `events/${event.id}/resolve` },
    failureMessage: (error) => error instanceof ApiError && error.status === 422 ? error.message : null,
    send: async (snapshot) => ({ outcome: "confirmed", result: await resolveEventKeyed(snapshot.owner.familyId, snapshot.body.event, snapshot.body.status, snapshot.key) }),
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      refresh();
      const base = OUTCOME_TOAST[snapshot.body.status];
      toast.success(ack.result?.id !== snapshot.body.event.id ? `${base} — next one scheduled` : base);
      onDone();
    },
  });
  const resolveStatus = (status: Outcome) => { void resolve.submit({ event, status }); };
  const reschedule = useFormWrite<Schemas["EventCreate"], CalendarEvent>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: event.id, endpoint: "events" },
    failureMessage: (error) => error instanceof ApiError && error.status === 422 ? error.message : null,
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createEvent(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => { refresh(); toast.success("Rescheduled — new event added"); onDone(); },
  });
  const unresolved = (resolve.snapshot !== null && resolve.phase !== "confirmed") || (reschedule.snapshot !== null && reschedule.phase !== "confirmed");
  useEffect(() => { onPendingChange?.(unresolved); }, [unresolved, onPendingChange]);
  useEffect(() => {
    if (!unresolved) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [unresolved]);
  const rescheduleFor = (date: string) => { const body = rescheduledEventCreate(event, date); reschedule.correct(body); void reschedule.submit(body); };

  const del = useMutation({
    mutationFn: () => api.deleteEvent(familyId, event.id),
    onSuccess: () => {
      toast.success("Event removed");
      onDone();
    },
    onSettled: (_done, error) => { if (deleteLanded(error)) refresh(); },
  });

  // Cancelling the whole series stops all future occurrences. A recurring event is one row
  // that rolls/spawns forward on resolve, so deleting it ends the series (past resolved
  // occurrences, if any, stay as history).
  const cancelSeries = useMutation({
    mutationFn: () => api.deleteEvent(familyId, event.id),
    onSuccess: () => {
      toast.success("Series cancelled — no more occurrences");
      onDone();
    },
    onSettled: (_done, error) => { if (deleteLanded(error)) refresh(); },
  });

  const recur = recurrenceLabel(event.recurrence_interval, event.recurrence_unit);
  const recurring = event.recurrence_interval != null;
  // Cancel: recurring → ask occurrence vs series; one-off → cancel straight away.
  const startCancel = () => (recurring ? setCancelChoice(true) : resolveStatus("cancelled"));
  const overdue = isEventOverdue(event, useMinuteClock());
  const busy = resolve.editsLocked || reschedule.editsLocked;
  const statusBadge = eventStatusBadge(event.status);

  const content = (
    <>
      <div className={cn("flex items-center gap-3.5", inDialog && "flex-wrap pr-[max(3rem,48px)]")}>
        <IconTile
          tone={EVENT_TONE[event.event_type] ?? "muted"}
          size={54}
          className="[&_svg]:size-7"
        >
          <EventGlyph type={event.event_type} />
        </IconTile>
        <div className="min-w-0 flex-1 space-y-1">
          <h2 className="font-serif text-2xl font-semibold leading-tight">{view.title}</h2>
          <p className="text-sm text-muted-foreground">
            {eventTypeLabel(event.event_type)} · {memberName}
            {event.status === "scheduled" ? ` · ${relativeDay(event.scheduled_for)}` : ""}
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
          {view.keptPrivate && <Badge variant="outline">Kept private</Badge>}
          {statusBadge && <Badge variant={statusBadge.variant}>{statusBadge.label}</Badge>}
          {overdue && <Badge variant="destructive">Overdue</Badge>}
        </div>
      </div>

      <dl className="mt-3 space-y-2.5 text-sm">
        <Row icon={<User className="size-4" />} label="Person">
          <Link to={`/people/${event.member_id}`} className="text-primary hover:underline">
            {memberName}
          </Link>
        </Row>
        <Row label="When">
          {formatDate(event.scheduled_for)}
          {event.scheduled_time ? ` · ${eventTimeLabel(event)}` : ""}
          {event.completed_on ? ` · attended ${formatDate(event.completed_on)}` : ""}
        </Row>
        {recur && (
          <Row icon={<RefreshCw className="size-4" />} label="Repeats">
            {recur}
          </Row>
        )}
        {event.location && (
          <Row icon={<MapPin className="size-4" />} label="Location">
            {event.location}
          </Row>
        )}
        {event.notes && (
          <Row label="Notes">
            <span className="whitespace-pre-wrap">{event.notes}</span>
          </Row>
        )}
        <Row label="Reminder">{event.reminder_days_before} day(s) before</Row>
      </dl>

      <FormWriteError id="event-resolve-error" write={resolve} onRetry={resolve.retry} onStartNewAfterReview={() => { resolve.startNewAfterReview(); forgetPendingEventResolve(familyId, event.id); refresh();
        // A dialog holds the event as it was opened; close it so the person reopens the current one.
        if (inDialog) onDone(); }} />
      <FormWriteError id="event-reschedule-error" write={reschedule} onRetry={reschedule.retry} onStartNewAfterReview={reschedule.startNewAfterReview} />
      {/* Past, still-scheduled → prompt for what happened. */}
      {overdue && (
        <WriteGate block>
          <div className="mt-3 rounded-md border border-destructive/30 bg-destructive/5 p-3">
            <p className="text-sm font-medium">
              This was due {relativeDay(event.scheduled_for)}. What happened?
            </p>
            <div className="mt-2 flex flex-wrap gap-2">
              <Button size="sm" onClick={() => resolveStatus("completed")} disabled={busy}>
                <Check /> Attended
              </Button>
              <Button size="sm" variant="outline" onClick={startCancel} disabled={busy}>
                <Ban /> Cancelled
              </Button>
              <Button size="sm" variant="outline" onClick={() => resolveStatus("missed")} disabled={busy}>
                <CircleSlash /> Missed
              </Button>
            </div>
            <p className="mt-3 text-xs text-muted-foreground">
              {canRescheduleEvent(event) ? "Reschedule below, or " : "You can "}
              <Link to={`/people/${event.member_id}`} className="text-primary hover:underline">
                add a diagnosis, medication, reading, or document for {memberName} →
              </Link>
            </p>
          </div>
        </WriteGate>
      )}

      {/* Inline reschedule (book a future occurrence with the same details). */}
      {canRescheduleEvent(event) && rescheduling && (
        <fieldset disabled={busy} aria-describedby="event-reschedule-error" className="mt-3 flex items-end gap-2">
          <Field label="New date" htmlFor="resched-date">
            <Input
              id="resched-date"
              type="date"
              min={today()}
              value={newDate}
              onChange={(e) => setNewDate(e.target.value)}
            />
          </Field>
          <Button
            className="shrink-0"
            disabled={!newDate || reschedule.editsLocked || resolve.editsLocked}
            onClick={() => newDate && rescheduleFor(newDate)}
          >
            Reschedule
          </Button>
          <Button className="shrink-0" variant="ghost" onClick={() => setRescheduling(false)}>
            Cancel
          </Button>
        </fieldset>
      )}

      <WriteGate block>
        <fieldset disabled={busy} aria-describedby="event-resolve-error" className="mt-4 flex flex-wrap justify-end gap-2">
          <Button variant="ghost" onClick={() => setConfirmDel(true)} disabled={del.isPending}>
            <Trash2 /> Delete
          </Button>
          {/* Full edit, incl. recurrence — reuses the create form (edit mode). On
              save it refreshes and closes this view (avoids showing stale data). */}
          <AddEventDialog
            familyId={familyId}
            event={event}
            onSaved={() => {
              forgetResolvedOccurrences(familyId, event.id);
              onDone();
            }}
            trigger={
              <Button variant="outline">
                <Pencil /> Edit
              </Button>
            }
          />
          {canRescheduleEvent(event) && !rescheduling && (
            <Button variant="outline" onClick={() => setRescheduling(true)}>
              <CalendarPlus /> Reschedule
            </Button>
          )}
          {event.status === "scheduled" && !overdue && (
            <>
              <Button variant="outline" onClick={startCancel} disabled={busy}>
                <Ban /> Cancel
              </Button>
              <Button onClick={() => resolveStatus("completed")} disabled={busy}>
                <Check /> Mark done
              </Button>
            </>
          )}
        </fieldset>
      </WriteGate>

      <ConfirmDialog
        open={confirmDel}
        onOpenChange={(o) => { setConfirmDel(o); if (!o) del.reset(); }}
        error={deleteFailure(del.error, "Could not delete the event. Try again.")}
        destructive
        title={`Delete “${view.title}”?`}
        description="This removes the event. This can't be undone."
        confirmLabel="Delete"
        loading={del.isPending}
        onConfirm={() => del.mutate()}
      />

      {/* Recurring cancel: this occurrence (series continues) vs the whole series. */}
      <Dialog open={cancelChoice} onOpenChange={(o) => { if (!cancelSeries.isPending) { setCancelChoice(o); cancelSeries.reset(); } }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Cancel “{view.title}”?</DialogTitle>
            <DialogDescription>
              This repeats{recur ? ` ${recur.toLowerCase()}` : ""}. Cancel just this one, or stop
              the whole series?
            </DialogDescription>
          </DialogHeader>
          <div className="mt-2 grid gap-2">
            <Button
              variant="outline"
              disabled={busy || cancelSeries.isPending}
              onClick={() => {
                setCancelChoice(false);
                cancelSeries.reset();
                resolveStatus("cancelled");
              }}
            >
              <Ban /> Just this occurrence
            </Button>
            <Button
              variant="outline"
              className="text-destructive hover:text-destructive"
              disabled={cancelSeries.isPending}
              onClick={() => cancelSeries.mutate()}
            >
              {cancelSeries.isPending ? <Spinner className="size-4" /> : <CircleSlash />} This and all future (the series)
            </Button>
            <FormError message={deleteFailure(cancelSeries.error, "Could not cancel the series. Try again.")} />
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
  return renderContent ? renderContent(content) : content;
}

function Row({
  icon,
  label,
  children,
}: {
  icon?: React.ReactNode;
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex gap-3">
      <dt className="flex w-24 shrink-0 items-center gap-1.5 text-muted-foreground">
        {icon}
        {label}
      </dt>
      <dd className="min-w-0 flex-1 font-medium">{children}</dd>
    </div>
  );
}
