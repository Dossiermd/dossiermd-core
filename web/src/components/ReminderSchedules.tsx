import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlarmClock } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { useLiveRegimenDisplay } from "@/components/RegimenEventDisplay";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { EmptyState, LoadError, PageSkeleton } from "@/components/ui/feedback";
import { DividedList, SectionCard } from "@/components/ui/section";
import { Switch } from "@/components/ui/switch";
import { api, sessionEpoch } from "@/lib/api";
import { normalizeForSave, scheduleOf, scheduleProblem, setRemind } from "@/lib/doseSchedule";
import { eventTimeLabel } from "@/lib/eventActions";
import { useFeatureFlags } from "@/lib/featureFlags";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { isReminderEvent, recurrenceLabel, showsInReminders } from "@/lib/schedule";
import { FINISHED_STATUSES, nextInfusion, STATUS_LABEL, type TreatmentCycleItem } from "@/lib/treatment";
import type { CalendarEvent, Supplement } from "@/lib/types";
import { effectiveTimeZone, formatClock, formatDate, today } from "@/lib/utils";

type Row = {
  id: string;
  title: string;
  subtitle: string;
  /** Shown where there is no switch. */
  state: string;
  on: boolean;
  onOpen: () => void;
  /** The item as it was read: a new one settles the switch. */
  source: object;
  /** Absent where the reminder can't be turned on or off here. */
  write?: (on: boolean) => Promise<unknown>;
};

function ReminderRow({ row, onSaved }: { row: Row; onSaved: () => void }) {
  // What the switch was last set to, until its list has been read again.
  const [chosen, setChosen] = useState<boolean | null>(null);
  useEffect(() => setChosen(null), [row.source]);
  const change = useMutation({
    mutationFn: (on: boolean) => row.write!(on),
    onMutate: setChosen,
    onSuccess: onSaved,
    onError: (err) => {
      setChosen(null);
      toast.error(`${row.title}: ${err instanceof Error && err.message ? err.message : "Couldn’t change this reminder. Try again."}`);
    },
  });
  const badge = <Badge variant={row.on ? "success" : "secondary"}>{row.state}</Badge>;
  return (
    <div className="flex items-center gap-3 py-2.5">
      <button type="button" onClick={row.onOpen} className="min-w-0 flex-1 text-left">
        <span className="block truncate text-sm font-semibold">{row.title}</span>
        <span className="mt-0.5 block text-[12px] font-medium text-muted-foreground">{row.subtitle}</span>
      </button>
      {row.write ? (
        <WriteGate fallback={badge}>
          <Switch
            aria-label={`Remind about ${row.title}`}
            checked={chosen ?? row.on}
            disabled={change.isPending}
            onCheckedChange={(on) => change.mutate(on)}
          />
        </WriteGate>
      ) : (
        badge
      )}
    </div>
  );
}

/** Every reminder the unit has, each with a switch where it can be turned on or off here.
 *  TWIN: Android ui/ReminderSchedules.kt ↔ iOS Screens/ReminderSchedules.swift. */
export function ReminderSchedules({ familyId, events, memberId, nameOf, onOpen, action }: {
  familyId: string;
  /** Read with the reminders that are off. */
  events: CalendarEvent[];
  /** "" = everyone. */
  memberId: string;
  nameOf: (id: string) => string;
  onOpen: (event: CalendarEvent) => void;
  action?: ReactNode;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const flag = useFeatureFlags();
  const { display, selfId, unlocked, ownRows, feedback } = useLiveRegimenDisplay();
  const readsDoses = flag("medications") || flag("supplements");
  // Private items are the person's own, and come from the page's one uncached read of them. While
  // it reads again its last rows stay, so a switch doesn't vanish under the finger.
  const owner = `${familyId}|${selfId}|${sessionEpoch()}`;
  const kept = useRef<{ owner: string; rows: Supplement[] } | null>(null);
  if (!unlocked || feedback) kept.current = null;
  else if (ownRows) kept.current = { owner, rows: ownRows };
  const own = ownRows ?? (kept.current?.owner === owner ? kept.current.rows : null);
  const [settled, setSettled] = useState(false);
  // A failed private read says so itself; everyone's other doses are still listed.
  useEffect(() => { if (ownRows || feedback) setSettled(true); }, [ownRows, feedback]);
  const doses = useQuery({
    queryKey: ["supplements", familyId, "reminders"],
    // Only what isn't private is cached.
    queryFn: async () => (await api.listSupplements(familyId)).filter((d) => !d.exclude_from_processing),
    enabled: readsDoses && settled,
  });
  const readsTreatments = flag("treatments");
  const treatments = useQuery({
    queryKey: ["treatments", familyId, "reminders"],
    queryFn: () => api.listTreatmentCycles(familyId),
    enabled: readsTreatments,
  });
  const saved = () => {
    for (const key of ["supplements", "treatments", "events", "notifications"]) void qc.invalidateQueries({ queryKey: [key, familyId] });
  };
  const todayIso = today();
  const mine = (row: { member_id: string }) => !memberId || row.member_id === memberId;
  const join = (...parts: (string | null | undefined | false)[]) => parts.filter(Boolean).join(" · ");

  const doseRow = (dose: Supplement): Row => {
    const times = dose.reminder_times ?? [];
    const asNeeded = (dose.schedule?.pattern ?? dose.frequency) === "as_needed";
    const inactive = !dose.active || !!dose.course_complete;
    const on = !inactive && !asNeeded && (times.length > 0 || !!dose.reminder_event_id);
    return {
      id: `dose/${dose.id}`,
      source: dose,
      title: dose.name,
      subtitle: join(nameOf(dose.member_id), times.map((t) => formatClock(t)).join(", "), dose.exclude_from_processing && "Kept private"),
      state: inactive ? "Inactive" : asNeeded ? "As needed" : on ? "On" : "Off",
      on,
      onOpen: () => navigate(`/${dose.kind === "supplement" ? "supplements" : "medications"}/${dose.member_id}`),
      write: inactive || asNeeded ? undefined : async (next) => {
        const current = scheduleOf(dose, todayIso);
        const schedule = normalizeForSave(setRemind(current, next), current.tz ?? effectiveTimeZone());
        const problem = next ? scheduleProblem(schedule) : null;
        if (problem) throw new Error(problem);
        return api.updateSupplement(familyId, dose.id, { schedule });
      },
    };
  };
  const eventRow = (event: CalendarEvent): Row => {
    const on = event.remind !== false;
    return {
      id: `event/${event.id}`,
      source: event,
      title: display(event).title,
      subtitle: join(nameOf(event.member_id), recurrenceLabel(event.recurrence_interval, event.recurrence_unit), eventTimeLabel(event),
        formatDate(event.scheduled_for, { month: "short", day: "numeric" })),
      state: on ? "On" : "Off",
      on,
      onOpen: () => onOpen(event),
      // A treatment's days follow the treatment's own row.
      write: event.supplement_id || event.treatment_cycle_id ? undefined : (remind) => api.updateEvent(familyId, event.id, { remind }),
    };
  };
  const treatmentRow = (course: TreatmentCycleItem): Row => {
    const on = !!course.reminders_event_id;
    const finished = (FINISHED_STATUSES as readonly string[]).includes(course.status);
    // The server turns reminders on only for an active course with a treatment day still ahead.
    const canTurnOn = course.status === "active" && !!nextInfusion(course, todayIso);
    return {
      id: `treatment/${course.id}`,
      source: course,
      title: course.regimen,
      subtitle: join(nameOf(course.member_id), `${course.cycle_length_days}-day cycles`),
      state: finished ? "Finished" : on ? "On" : canTurnOn ? "Off" : course.status === "active" ? "No upcoming day" : STATUS_LABEL[course.status] ?? "Off",
      on,
      onOpen: () => navigate(`/treatments/${course.member_id}`),
      write: finished || !(on || canTurnOn) ? undefined : (next) => (next ? api.armTreatmentReminders : api.disarmTreatmentReminders)(familyId, course.id),
    };
  };

  // Doses are listed from their own regimens.
  const sources = events.filter((e) => mine(e) && e.status === "scheduled" && e.event_type !== "supplement" && showsInReminders(e, todayIso));
  const sections: [string, Row[]][] = [
    ["Doses", (readsDoses ? [...(doses.data ?? []), ...(own ?? []).filter((d) => d.exclude_from_processing && d.active)] : [])
      .filter((d) => mine(d) && flag(d.kind === "supplement" ? "supplements" : "medications"))
      .map(doseRow)],
    ["Measurements", sources.filter((e) => e.event_type === "measurement").map(eventRow)],
    ["Appointments & treatments", [
      ...sources.filter((e) => !isReminderEvent(e)).map(eventRow),
      ...(readsTreatments ? treatments.data ?? [] : []).filter(mine).map(treatmentRow),
    ]],
    ["Sleep & other reminders", sources.filter((e) => isReminderEvent(e) && e.event_type !== "measurement").map(eventRow)],
  ];
  const shown = sections.filter(([, rows]) => rows.length > 0);
  const waiting = (readsDoses && (doses.isPending || !own)) || (readsTreatments && treatments.isPending);
  const failed = (readsDoses && (doses.isError || !!feedback)) || (readsTreatments && treatments.isError);

  return (
    <>
      {shown.map(([label, rows]) => (
        <SectionCard key={label} label={label}>
          <DividedList>{rows.map((row) => <ReminderRow key={row.id} row={row} onSaved={saved} />)}</DividedList>
        </SectionCard>
      ))}
      {readsDoses && doses.isError && (
        <LoadError variant="inline" title="Dose schedules couldn’t be loaded." onRetry={() => void doses.refetch()} retrying={doses.isFetching} />
      )}
      {readsTreatments && treatments.isError && (
        <LoadError variant="inline" title="Treatment reminders couldn’t be loaded." onRetry={() => void treatments.refetch()} retrying={treatments.isFetching} />
      )}
      {shown.length === 0 && waiting && !failed && <PageSkeleton kind="list" rows={3} />}
      {/* Only when every list was read: a failed one may hold reminders. */}
      {shown.length === 0 && !waiting && !failed && (
        <EmptyState
          icon={<AlarmClock />}
          title="No reminders set up"
          description="Set a reminder for a medication, a supplement, an appointment, a reading, your sleep or anything else, and we’ll nudge you when it’s due."
          action={action}
        />
      )}
    </>
  );
}
