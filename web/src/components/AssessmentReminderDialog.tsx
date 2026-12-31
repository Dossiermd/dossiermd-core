import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";
import { toast } from "sonner";
import {
  RETAKE_CADENCES,
  type RetakeCadence,
  addMonthsIso,
} from "@/components/TakeAssessmentDialog";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { PollReadError } from "@/components/PollReadError";
import { PrivateOmittedLine } from "@/components/PrivateOmittedLine";
import { currentRead, sectionReadError } from "@/lib/readState";
import { LoadingScreen } from "@/components/ui/feedback";
import {
  QuestionnairePicker,
  QuestionnaireRow,
} from "@/components/QuestionnairePicker";
import { canStartQuestionnaire } from "@/lib/questionnaires";
import { ApiError, api, sessionEpoch, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import type { Schemas } from "@/lib/schema";
import type { CalendarEvent } from "@/lib/types";
import { today } from "@/lib/utils";

/** Map a scheduled assessment event's recurrence back to its cadence label. */
function cadenceLabel(e: CalendarEvent): string {
  const c = RETAKE_CADENCES.find(
    (c) => c.interval === e.recurrence_interval && c.unit === e.recurrence_unit,
  );
  return c?.label ?? "Recurring";
}

/**
 * Set up a *recurring reminder* to take a questionnaire — the standalone flow behind the
 * Assessments page's top-right "Reminders" button (you don't have to take one first). Pick a
 * questionnaire, then a cadence; it creates the same recurring `assessment` reminder event the
 * post-take prompt does (one definition — RETAKE_CADENCES + createEvent shape are shared with
 * TakeAssessmentDialog). A questionnaire that ALREADY has a reminder is shown as "Reminder set"
 * (not schedulable again) with an "Edit schedule" affordance that reuses this same dialog to
 * change the cadence or remove it. Twin: Android `AssessmentsScreen` reminder button +
 * ScheduleRetakeDialog.
 */
export function AssessmentReminderDialog({
  familyId,
  memberId,
  memberName,
  trigger,
}: {
  familyId: string;
  memberId: string;
  memberName: string;
  trigger: ReactNode;
}) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const [open, setOpen] = useState(false);
  const [key, setKey] = useState("");

  const catalog = useQuery({
    queryKey: ["questionnaire-catalog", familyId],
    queryFn: () => api.getQuestionnaireCatalog(familyId),
    enabled: !!familyId && open,
    staleTime: Infinity,
  });
  const defs = catalog.data?.questionnaires ?? [];
  const def = defs.find((d) => d.key === key && canStartQuestionnaire(d));

  // Existing recurring reminders for this member, keyed by questionnaire — so a questionnaire
  // that's already scheduled is greyed out (never stacked) and instead offers "Edit schedule".
  const events = useQuery({
    // The ones turned off too: a second one is never offered beside them.
    queryKey: ["events", familyId, memberId, "with-off"],
    queryFn: () => api.listEvents(familyId, { member_id: memberId, include_off: true }),
    enabled: !!familyId && !!memberId && open,
  });
  // These reads decide a write: a failed refresh also blocks a new series.
  // Twins: Android/iOS AssessmentReminderDialog.
  const catalogRead = currentRead(catalog);
  const eventsRead = currentRead(events);
  const scheduled = new Map<string, CalendarEvent>();
  for (const e of events.data ?? []) {
    // One that is on wins over one that is off.
    if (e.event_type === "assessment" && e.questionnaire_key && e.status === "scheduled"
      && (e.remind !== false || !scheduled.has(e.questionnaire_key))) {
      scheduled.set(e.questionnaire_key, e);
    }
  }
  const editing = key ? scheduled.get(key) : undefined;

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["events"] });
    qc.invalidateQueries({ queryKey: ["notifications"] });
  };

  const write = useFormWrite<Schemas["EventCreate"], CalendarEvent>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: "events" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createEvent(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => { invalidate(); toast.success("Reminder scheduled"); setOpen(false); setKey(""); },
  });
  const schedule = useMutation({
    mutationFn: (c: RetakeCadence) => api.updateEvent(familyId, editing!.id, {
      recurrence_interval: c.interval, recurrence_unit: c.unit, scheduled_for: addMonthsIso(today(), c.months), remind: true,
    }),
    onSuccess: () => { invalidate(); toast.success("Reminder updated"); setOpen(false); setKey(""); },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not schedule a reminder."),
  });
  const create = (c: RetakeCadence) => {
    const body: Schemas["EventCreate"] = { member_id: memberId, event_type: "assessment", questionnaire_key: def!.key,
      scheduled_for: addMonthsIso(today(), c.months), recurrence_interval: c.interval,
      recurrence_unit: c.unit, reminder_days_before: 0, title: `Take ${def!.short_name}` };
    write.correct(body); void write.submit(body);
  };
  useEffect(() => {
    const clear = () => { setKey(""); setConfirmLeave(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  const remove = useMutation({
    mutationFn: () => api.deleteEvent(familyId, editing!.id),
    onSuccess: () => {
      invalidate();
      toast.success("Reminder removed");
      setKey(""); // back to the picker; the questionnaire is now schedulable again
    },
    onError: (err) =>
      toast.error(err instanceof ApiError ? err.message : "Could not remove the reminder."),
  });

  const busy = schedule.isPending || remove.isPending || write.editsLocked;
  // TWIN: Android/iOS AssessmentReminderDialog and TakeAssessmentDialog: only an active
  // request blocks dismissal; a frozen attempt can leave through confirmation.
  const requestBusy = schedule.isPending || remove.isPending || write.busy;

  return (
    <>
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!o && requestBusy) return;
        if (!o && write.unconfirmed) { setConfirmLeave(true); return; }
        setOpen(o);
        if (!o && !write.snapshot) setKey("");
      }}
    >
      <DialogTrigger asChild>{trigger}</DialogTrigger>
      <DialogContent hideClose={requestBusy} aria-describedby={write.error ? "assessment-reminder-error" : undefined}>
        <DialogHeader>
          <DialogTitle>Assessment reminders</DialogTitle>
          <DialogDescription>
            {def
              ? editing
                ? `Change how often we remind ${memberName} to take the ${def.short_name}.`
                : `How often should we remind ${memberName} to take the ${def.short_name}?`
              : `Get a recurring reminder to take a questionnaire for ${memberName}, so you can track changes over time.`}
          </DialogDescription>
        </DialogHeader>
        <PrivateOmittedLine resources={["events"]} memberId={memberId} familyId={familyId} />

        {catalogRead.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError("questionnaires")}
            onRetry={() => void catalog.refetch()}
            checking={catalog.isFetching}
          />
        ) : eventsRead.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError("this person's events")}
            onRetry={() => void events.refetch()}
            checking={events.isFetching}
          />
        ) : catalogRead.state === "pending" || eventsRead.state === "pending" || catalog.isFetching || events.isFetching ? (
          <LoadingScreen />
        ) : !def ? (
          <div className="mt-4">
            {/* ONE picker component, shared with TakeAssessmentDialog — this list was
                previously copy-pasted markup, which is exactly the drift the house rule
                forbids. The bespoke row for an
                already-scheduled instrument rides `renderRow`. */}
            <QuestionnairePicker
              defs={defs}
              onPick={setKey}
              renderRow={(d) => {
                const existing = scheduled.get(d.key);
                if (!existing) return <QuestionnaireRow key={d.key} def={d} onPick={setKey} />;
                return (
                  <div
                    key={d.key}
                    className="flex items-center justify-between gap-3 rounded-md border bg-muted/40 p-3"
                  >
                    <div className="min-w-0 opacity-70">
                      <p className="truncate text-sm font-medium">{d.name}</p>
                      <p className="text-[11px] font-medium text-primary">
                        Reminder {existing.remind === false ? "off" : "set"} · {cadenceLabel(existing)}
                      </p>
                    </div>
                    <Button
                      variant="outline"
                      size="sm"
                      className="shrink-0"
                      onClick={() => setKey(d.key)}
                    >
                      Edit schedule
                    </Button>
                  </div>
                );
              }}
            />
          </div>
        ) : (
          <div className="mt-4 grid gap-2">
            {RETAKE_CADENCES.map((c) => {
              const current =
                !!editing &&
                editing.recurrence_interval === c.interval &&
                editing.recurrence_unit === c.unit;
              return (
                <Button
                  key={c.label}
                  variant={current ? "default" : "outline"}
                  className="justify-between"
                  disabled={busy}
                  onClick={() => editing ? schedule.mutate(c) : create(c)}
                >
                  <span>
                    {c.label}
                    {current && " · current"}
                  </span>
                  {!editing && (
                    <span className="text-xs text-muted-foreground">
                      first {addMonthsIso(today(), c.months)}
                    </span>
                  )}
                </Button>
              );
            })}
            {editing && (
              <Button
                variant="ghost"
                className="mt-1 text-destructive hover:text-destructive"
                disabled={busy}
                onClick={() => remove.mutate()}
              >
                Remove reminder
              </Button>
            )}
            <Button variant="ghost" className="mt-1" disabled={busy} onClick={() => setKey("")}>
              ← Choose a different questionnaire
            </Button>
          </div>
        )}
        <FormWriteError id="assessment-reminder-error" write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
      </DialogContent>
    </Dialog>
    <LeaveFormDialog open={confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => setOpen(false)} />
    </>
  );
}
