import { RegimenEventDisplayProvider, useLiveRegimenDisplay } from "@/components/RegimenEventDisplay";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useFeatureFlags } from "@/lib/featureFlags";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  ArrowRight,
  AlarmClock,
  CalendarClock,
  CalendarDays,
  Check,
  Moon,
  Pill,
  RefreshCw,
  Stethoscope,
  Syringe,
  TestTube,
  Trash2,
} from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { AddEventDialog } from "@/components/AddEventDialog";
import { CalendarWidget } from "@/components/CalendarWidget";
import { forgetPendingEventResolve, resolveEventKeyed } from "@/components/EventDetail";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { useAuth } from "@/providers/AuthProvider";
import { EventDetailDialog } from "@/components/EventDetailDialog";
import { MemberFilterChips } from "@/components/MemberChip";
import { PageHeader } from "@/components/PageHeader";
import { UnitSwitcher } from "@/components/UnitSwitcher";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Disclosure } from "@/components/ui/disclosure";
import { EmptyState, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { DividedList, IconTile, SectionCard, type Tone } from "@/components/ui/section";
import { api, ApiError, sessionEpoch } from "@/lib/api";
import {
  eventStatusBadge,
  eventTypeLabel,
  isOverdue,
  eventChronologicalOrder,
  isReminderDue,
  isReminderEvent,
  reminderDueOrder,
  reminderTimeNote,
  recurrenceLabel,
  relativeDay,
} from "@/lib/schedule";
import type { CalendarEvent, EventType } from "@/lib/types";
import { formatDate, today } from "@/lib/utils";
import { eventTimeLabel } from "@/lib/eventActions";
import { useMinuteClock } from "@/lib/useMinuteClock";
import { useUnit } from "@/providers/UnitProvider";

// Per-type accent tone for the row's icon tile (overdue rows override to destructive).
const EVENT_TONE: Record<string, Tone> = {
  appointment: "ochre",
  review: "ochre",
  test: "steel",
  screening: "steel",
  vaccination: "sage",
  treatment: "clay",
  medication: "clay",
  supplement: "sage",
  measurement: "teal",
  sleep: "plum",
  other: "muted",
};
function eventTone(t: EventType): Tone {
  return EVENT_TONE[t] ?? "muted";
}

function eventIcon(t: EventType): ReactNode {
  switch (t) {
    case "measurement":
      return <Activity />;
    case "supplement":
    case "medication":
      return <Pill />;
    case "sleep":
      return <Moon />;
    case "appointment":
    case "review":
      return <Stethoscope />;
    case "vaccination":
      return <Syringe />;
    case "test":
    case "screening":
      return <TestTube />;
    default:
      return <CalendarDays />;
  }
}

function EventRow({
  familyId,
  event,
  memberName,
  onOpen,
}: {
  familyId: string;
  event: CalendarEvent;
  memberName: string;
  onOpen: (event: CalendarEvent) => void;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const [confirmDel, setConfirmDel] = useState(false);
  const { display } = useLiveRegimenDisplay();
  const view = display(event);
  const overdue = event.status === "scheduled" && isOverdue(event.scheduled_for);
  const recur = recurrenceLabel(event.recurrence_interval, event.recurrence_unit);
  const statusBadge = eventStatusBadge(event.status);

  // Resolving/deleting an event also changes its reminders (a Notification is cascade-deleted
  // with the event server-side), so always refresh the bell too — otherwise a deleted event's
  // reminder lingers in NotificationsBell until the 5-min poll.
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["events", familyId] });
    qc.invalidateQueries({ queryKey: ["notifications", familyId] });
  };

  // Keyed, with the same key as the detail view, so a retry after a lost response cannot
  // resolve the reminder's NEXT occurrence as well (see resolveEventKeyed).
  const { user } = useAuth();
  const complete = useFormWrite<CalendarEvent, CalendarEvent>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: event.id, endpoint: `events/${event.id}/resolve` },
    send: async (snapshot) => ({ outcome: "confirmed", result: await resolveEventKeyed(snapshot.owner.familyId, snapshot.body, "completed", snapshot.key) }),
    onAcknowledged: () => { refresh(); toast.success(recur ? "Done — next one scheduled" : "Marked done"); },
  });
  const del = useMutation({
    mutationFn: () => api.deleteEvent(familyId, event.id),
    onSuccess: () => {
      refresh();
      toast.success("Event removed");
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not remove."),
  });

  // Reference subtitle shape: "Type · 28 Jun 08:00 · Person", keeping the extra
  // relative-day + location context the existing page surfaced.
  const subtitle = [
    eventTypeLabel(event.event_type),
    `${formatDate(event.scheduled_for, { month: "short", day: "numeric" })}${
      event.scheduled_time ? ` ${eventTimeLabel(event)}` : ""
    }`,
    memberName,
    event.status === "scheduled" ? relativeDay(event.scheduled_for) : null,
    event.location || null,
    reminderTimeNote(event, today()),
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <div aria-describedby={complete.error ? `event-row-error-${event.id}` : undefined} className="group flex flex-wrap items-center gap-3 py-2.5">
      <button
        type="button"
        onClick={() => onOpen(event)}
        className="flex min-w-0 flex-1 items-center gap-3 text-left"
      >
        {overdue ? (
          <span
            className="grid size-[34px] shrink-0 place-items-center rounded-[10px] bg-destructive/10 text-destructive [&_svg]:size-[18px]"
            aria-hidden
          >
            {eventIcon(event.event_type)}
          </span>
        ) : (
          <IconTile tone={eventTone(event.event_type)}>{eventIcon(event.event_type)}</IconTile>
        )}
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <p className="truncate text-sm font-semibold">{view.title}</p>
            {view.keptPrivate && <Badge variant="outline">Kept private</Badge>}
            {recur && (
              <Badge variant="outline">
                <RefreshCw className="size-3" /> {recur}
              </Badge>
            )}
            {overdue && <Badge variant="destructive">Overdue</Badge>}
            {statusBadge && <Badge variant={statusBadge.variant}>{statusBadge.label}</Badge>}
          </div>
          <p className="mt-0.5 truncate text-[12px] font-medium text-muted-foreground">{subtitle}</p>
        </div>
      </button>
      <WriteGate block>
        <div className="flex shrink-0 items-center gap-1 opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100">
          {event.status === "scheduled" && (
            <Button
              variant="ghost"
              size="icon"
              aria-label="Mark done"
              onClick={() => void complete.submit(event)}
              disabled={complete.editsLocked}
            >
              <Check />
            </Button>
          )}
          <Button
            variant="ghost"
            size="icon"
            aria-label="Delete event"
            onClick={() => setConfirmDel(true)}
          >
            <Trash2 />
          </Button>
        </div>
      </WriteGate>
      <FormWriteError id={`event-row-error-${event.id}`} write={complete} onRetry={complete.retry} onStartNewAfterReview={() => { complete.startNewAfterReview(); forgetPendingEventResolve(familyId, event.id); refresh(); }} />
      <ConfirmDialog
        open={confirmDel}
        onOpenChange={setConfirmDel}
        destructive
        title={`Delete “${view.title}”?`}
        description="This removes the event. This can't be undone."
        confirmLabel="Delete"
        loading={del.isPending}
        onConfirm={() => del.mutate()}
      />
    </div>
  );
}

/**
 * A stack of daily supplements makes "Today" a wall of identical "Take X" rows that
 * buries the appointment sitting among them. On the calendar agenda the routine
 * dose/log nudges therefore collapse under one expandable group *below* the real
 * events; on the Reminders page (where every row IS a reminder) they stay expanded.
 * Only worth collapsing once there are a few of them.
 */
const ROUTINE_GROUP_MIN = 3;

function routineGroupLabel(events: CalendarEvent[]): string {
  const noun = events.every((e) => e.event_type === "supplement") ? "Doses" : "Reminders";
  return `${noun} · ${events.length}`;
}

/** A grouped agenda card (Today / Overdue / Upcoming / Past) — hidden when empty. */
function AgendaSection({
  title,
  tone,
  events,
  familyId,
  nameOf,
  onOpen,
  groupRoutine = false,
}: {
  title: string;
  tone?: "error";
  events: CalendarEvent[];
  familyId: string;
  nameOf: (id: string) => string;
  onOpen: (event: CalendarEvent) => void;
  /** Collapse this section's recurring dose/log reminders behind a disclosure. */
  groupRoutine?: boolean;
}) {
  if (events.length === 0) return null;
  const routine = groupRoutine ? events.filter((e) => isReminderEvent(e.event_type)) : [];
  const grouped = routine.length >= ROUTINE_GROUP_MIN;
  const primary = grouped ? events.filter((e) => !isReminderEvent(e.event_type)) : events;
  const row = (e: CalendarEvent) => (
    <EventRow
      key={e.id}
      familyId={familyId}
      event={e}
      memberName={nameOf(e.member_id)}
      onOpen={onOpen}
    />
  );
  return (
    <SectionCard
      label={tone === "error" ? <span className="text-destructive">{title}</span> : title}
      action={
        <span className="text-[12px] font-semibold tabular-nums text-ink-3">{events.length}</span>
      }
    >
      {primary.length > 0 && <DividedList>{primary.map(row)}</DividedList>}
      {grouped && (
        <div className={primary.length > 0 ? "pt-3" : undefined}>
          <Disclosure label={routineGroupLabel(routine)}>
            <DividedList>{routine.map(row)}</DividedList>
          </Disclosure>
        </div>
      )}
    </SectionCard>
  );
}

/**
 * Past events can be hundreds of rows in a live family (every past appointment,
 * every resolved reminder). Collapse them behind a Disclosure that shows the
 * count in its header, and page the reveal in chunks so opening it doesn't
 * dump the whole history at once.
 */
const PAST_INITIAL = 50;
const PAST_CHUNK = 100;

function PastAgendaSection({
  events,
  familyId,
  nameOf,
  onOpen,
}: {
  events: CalendarEvent[];
  familyId: string;
  nameOf: (id: string) => string;
  onOpen: (event: CalendarEvent) => void;
}) {
  const [visibleCount, setVisibleCount] = useState(PAST_INITIAL);
  if (events.length === 0) return null;
  const shown = events.slice(0, visibleCount);
  const remaining = events.length - shown.length;
  return (
    <Disclosure label={`Past · ${events.length} ${events.length === 1 ? "item" : "items"}`}>
      <DividedList>
        {shown.map((e) => (
          <EventRow
            key={e.id}
            familyId={familyId}
            event={e}
            memberName={nameOf(e.member_id)}
            onOpen={onOpen}
          />
        ))}
      </DividedList>
      {remaining > 0 && (
        <div className="flex justify-center pt-2">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setVisibleCount((c) => c + PAST_CHUNK)}
          >
            Show older ({remaining} more)
          </Button>
        </div>
      )}
    </Disclosure>
  );
}

/**
 * The calendar agenda — and, in `variant="reminders"`, the dedicated Reminders
 * page (the same view filtered to recurring "log a reading" reminders, with the
 * add button pre-set to a measurement reminder). One page powers both so the
 * event rows, detail dialog, and resolve/recur logic never diverge.
 */
export function SchedulePage(props: { variant?: "calendar" | "reminders" }) {
  const { activeUnit } = useUnit();
  return <RegimenEventDisplayProvider familyId={activeUnit?.id ?? ""}><ScheduleContent {...props} /></RegimenEventDisplayProvider>;
}
function ScheduleContent({ variant = "calendar" }: { variant?: "calendar" | "reminders" }) {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id;
  const reminders = variant === "reminders";
  const flag = useFeatureFlags();
  const [search, setSearch] = useSearchParams();
  // Person filter: "" = everyone's schedule; a member id = just theirs ("my reminders").
  // A canonical ?member= deep link wins over the persisted preference so links from another
  // surface always open the person they describe.
  const filterKey = `mm-schedule-member:${familyId ?? ""}`;
  const linkedMember = search.get("member");
  const [storedMember, setStoredMember] = useState<string>(
    () =>
      linkedMember ??
      (typeof localStorage === "undefined" ? "" : localStorage.getItem(filterKey) ?? ""),
  );
  const filterMember = linkedMember ?? storedMember;

  // A URL-driven choice also becomes the remembered choice for the next unscoped visit.
  useEffect(() => {
    if (linkedMember === null) return;
    setStoredMember(linkedMember);
    try {
      localStorage.setItem(filterKey, linkedMember);
    } catch {
      // Private-mode storage failures just lose the persistence, never the filter.
    }
  }, [filterKey, linkedMember]);

  const pickMember = (id: string) => {
    setStoredMember(id);
    try {
      localStorage.setItem(filterKey, id);
    } catch {
      // Private-mode storage failures just lose the persistence, never the filter.
    }
    const next = new URLSearchParams(search);
    if (id) next.set("member", id);
    else next.delete("member");
    setSearch(next, { replace: true });
  };

  const events = useQuery({
    queryKey: ["events", familyId],
    queryFn: () => api.listEvents(familyId!),
    enabled: !!familyId,
  });
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const [selected, setSelected] = useState<CalendarEvent | null>(null);
  const now = useMinuteClock();

  if (!activeUnit) return <LoadingScreen />;
  const nameOf = (id: string) =>
    members.data?.find((m) => m.id === id)?.display_name ?? "Someone";

  // Drop a stale persisted filter (person deleted / another family's id).
  const filterValid = !filterMember || (members.data ?? []).some((m) => m.id === filterMember);
  const memberFilter = filterValid ? filterMember : "";
  const addButton = members.data ? (
    <WriteGate>
      <AddEventDialog
        key={`add-event-${memberFilter || "everyone"}`}
        familyId={activeUnit.id}
        members={members.data}
        defaultType={reminders ? "measurement" : "appointment"}
        defaultMemberId={memberFilter || undefined}
      />
    </WriteGate>
  ) : undefined;

  const todayIso = today();
  const all = (events.data ?? [])
    .filter((e) => !reminders || isReminderEvent(e.event_type))
    .filter((e) => !memberFilter || e.member_id === memberFilter)
    .sort(eventChronologicalOrder);
  const scheduled = all.filter((e) => e.status === "scheduled");
  const overdue = scheduled.filter((e) => isOverdue(e.scheduled_for));
  // Today's still-scheduled items get their own agenda bucket (the design's
  // "Today · <date>" card) and so leave the forward-looking "Upcoming" list.
  const todayEvents = scheduled.filter((e) => e.scheduled_for === todayIso);
  // On the Reminders page the server's due instant decides: a 20:00 reminder is upcoming at 09:00.
  const dueNow = scheduled.filter((e) => isReminderDue(e, now)).sort(reminderDueOrder);
  const upcoming = reminders
    ? scheduled.filter((e) => !isReminderDue(e, now)).sort(reminderDueOrder)
    : scheduled.filter((e) => !isOverdue(e.scheduled_for) && e.scheduled_for !== todayIso);
  // Past = anything resolved (attended / cancelled / missed).
  const past = all.filter((e) => e.status !== "scheduled").reverse();

  const emptyState = (
    <EmptyState
      icon={reminders ? <AlarmClock /> : <CalendarClock />}
      title={reminders ? "No reminders yet" : "Nothing scheduled yet"}
      description={
        reminders
          ? "Set a recurring reminder — to take a supplement, weigh in every Monday, log your sleep, or check blood pressure daily — and we’ll nudge you when each is due. Supplement reminders are set up on the Supplements page; sleep reminders on the Sleep page."
          : "Add an appointment or a recurring test (like an annual eye screening) and we’ll remind you when it’s due."
      }
      action={addButton}
    />
  );

  return (
    <div className={reminders ? "mx-auto max-w-[820px]" : ""}>
      <PageHeader
        title={reminders ? "Reminders" : "Calendar"}
        actions={
          <>
            <UnitSwitcher />
            {!reminders && <Link className={buttonVariants({variant: "outline"})} to="/reminders">Reminders</Link>}
            {addButton}
          </>
        }
      />

      {/* Whose schedule? "Everyone" keeps the family view; picking a person shows
          just their events/reminders — so a "log your cycle" nudge can't read as yours. */}
      {members.data && (
        <MemberFilterChips
          familyId={activeUnit.id}
          members={members.data}
          value={memberFilter}
          onChange={pickMember}
          allLabel="Everyone"
          className="mb-4"
        />
      )}

      {reminders && <WriteGate><div className="mb-4 flex flex-wrap gap-3">
        <Link className="inline-flex min-h-11 items-center gap-2 text-sm underline" to={`/calendar${memberFilter ? `?member=${encodeURIComponent(memberFilter)}` : ""}`}>
          Go to calendar to add an event <ArrowRight className="size-4" aria-hidden />
        </Link>
        {flag("medications") && <Link className="inline-flex min-h-11 items-center gap-2 text-sm underline" to={`/medications${memberFilter ? `/${encodeURIComponent(memberFilter)}` : ""}?do=add-supplement`}>
          Go to medications to add an item <ArrowRight className="size-4" aria-hidden />
        </Link>}
      </div></WriteGate>}
      {events.isLoading ? (
        <PageSkeleton kind="list" rows={5} />
      ) : reminders ? (
        all.length === 0 ? (
          emptyState
        ) : (
          <div className="flex flex-col gap-4">
            <AgendaSection
              title="Due now"
              tone="error"
              events={dueNow}
              familyId={activeUnit.id}
              nameOf={nameOf}
              onOpen={setSelected}
            />
            <AgendaSection
              title="Upcoming"
              events={upcoming}
              familyId={activeUnit.id}
              nameOf={nameOf}
              onOpen={setSelected}
            />
            <AgendaSection
              title="Past"
              events={past}
              familyId={activeUnit.id}
              nameOf={nameOf}
              onOpen={setSelected}
            />
          </div>
        )
      ) : (
        <div className="grid gap-4 lg:grid-cols-[1.6fr_1fr]">
          <div className="min-w-0">
            <CalendarWidget familyId={activeUnit.id} memberId={memberFilter || undefined} />
          </div>
          <div className="flex min-w-0 flex-col gap-4">
            {all.length === 0 ? (
              emptyState
            ) : (
              <>
                <AgendaSection
                  title={`Today · ${formatDate(todayIso, { month: "short", day: "numeric" })}`}
                  events={todayEvents}
                  familyId={activeUnit.id}
                  nameOf={nameOf}
                  onOpen={setSelected}
                  groupRoutine
                />
                <AgendaSection
                  title="Overdue"
                  tone="error"
                  events={overdue}
                  familyId={activeUnit.id}
                  nameOf={nameOf}
                  onOpen={setSelected}
                  groupRoutine
                />
                <AgendaSection
                  title="Upcoming"
                  events={upcoming}
                  familyId={activeUnit.id}
                  nameOf={nameOf}
                  onOpen={setSelected}
                  groupRoutine
                />
                <PastAgendaSection
                  events={past}
                  familyId={activeUnit.id}
                  nameOf={nameOf}
                  onOpen={setSelected}
                />
              </>
            )}
          </div>
        </div>
      )}

      <EventDetailDialog
        familyId={activeUnit.id}
        event={selected}
        memberName={selected ? nameOf(selected.member_id) : ""}
        onOpenChange={(o) => !o && setSelected(null)}
      />
    </div>
  );
}
