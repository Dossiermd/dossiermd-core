import { Badge } from "@/components/ui/badge";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { regimenVocabulary } from "@/lib/supplements";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Pill } from "lucide-react";
import { useEffect, useState, useId } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { readFailure } from "@/lib/readFailure";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, sessionEpoch } from "@/lib/api";
import { regimenNextDueLabel, todayIn } from "@/lib/doseSchedule";
import { doseLabel, supplementSummary } from "@/lib/supplements";
import type { Supplement } from "@/lib/types";
import { today, zonedHhmm, zonedIso } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";

/**
 * Acts on a supplement reminder from the notifications bell: shows the exact
 * regimen (name, dose, schedule, timing) and logs an intake — either "as
 * prescribed" (standard dose, now) or "adjusted" (a different dose / time). On
 * either action it marks the originating notification read.
 *
 * Controlled by `open`/`onOpenChange` so the bell can open it after its dropdown
 * has closed (avoids Radix focus-return fighting the dialog).
 */
export function SupplementReminderDialog({
  familyId,
  supplementId,
  memberId,
  canEdit = false,
  memberName,
  notificationId,
  dueOn,
  reminderTime,
  open,
  onOpenChange,
}: {
  familyId: string;
  supplementId: string;
  memberId: string;
  canEdit?: boolean;
  /** Whose regimen this is — shown so a shared supplement (e.g. two people both
   *  take Vitamin D) is unambiguous about who you're logging the dose for. */
  memberName?: string;
  notificationId?: string;
  /** The day the reminder is for. */
  dueOn?: string;
  /** The reminder's own clock time ("HH:MM"). */
  reminderTime?: string | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const [adjusting, setAdjusting] = useState(false);
  const [dose, setDose] = useState("");
  const [takenDate, setTakenDate] = useState(today);
  const [openedDate, setOpenedDate] = useState(takenDate);
  const [takenTime, setTakenTime] = useState(() => zonedHhmm(new Date().toISOString()));

  const supplements = useQuery({
    queryKey: ["supplements", familyId, "notification", memberId],
    queryFn: () => api.listSupplements(familyId, { member_id: memberId, include_inactive: true }),
    enabled: open && !!familyId,
  });
  const supplement: Supplement | undefined = supplements.data?.find((s) => s.id === supplementId && s.member_id === memberId);



  const postActions = () => {
    qc.invalidateQueries({ queryKey: ["supplements", familyId] });
    qc.invalidateQueries({ queryKey: ["notifications", familyId] });
  };

  const logErrorId = useId();
  const log = useFormWrite<{ payload: Parameters<typeof api.logSupplement>[2]; target: string; input: boolean }, Awaited<ReturnType<typeof api.logSupplement>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: supplementId, endpoint: "supplement-intakes" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.logSupplement(owner.familyId, body.target, body.payload, { idempotencyKey: key }) }),
    onAcknowledged: async () => {
      if (notificationId) {
        try {
          await api.markNotificationRead(familyId, notificationId);
        } catch {
          /* best-effort; intake is logged regardless */
        }
      }
      postActions();
      toast.success("Dose logged");
      onOpenChange(false);
    },
  });

  // (Re)initialise the adjust form whenever the dialog opens / the supplement loads.
  useEffect(() => {
    if (!open || log.snapshot) return;
    setAdjusting(false);
    setTakenDate(today());
    setOpenedDate(today());
    setTakenTime(zonedHhmm(new Date().toISOString()));
  }, [open, log.snapshot]);
  useEffect(() => {
    if (supplement && !log.snapshot) setDose(doseLabel(supplement.dose, supplement.dose_unit));
  }, [supplement, log.snapshot]);

  function submitLog(adjusted: boolean) {
    const now = new Date();
    // A reminder whose day has ended on the schedule's own clock files its dose on that day; when it
    // was taken is then known only if typed. Another date picked by hand files it on the day it was
    // taken, which the server works out. TWIN: Android and iOS NotificationsScreen `lateDoseDay`.
    const tz = supplement?.schedule?.tz;
    const lateDay = tz && dueOn && dueOn < todayIn(tz, now) ? dueOn : undefined;
    const dateLeftAlone = takenDate === openedDate;
    // A time over an hour ahead today, with the date left alone, is the late day's.
    const takenAt = () => {
      const typed = zonedIso(takenDate, takenTime);
      return lateDay && dateLeftAlone && Date.parse(typed) > now.getTime() + 3_600_000 ? zonedIso(lateDay, takenTime) : typed;
    };
    // Which of the day's reminders this answers: only when the dose is filed on the reminder's day.
    // TWIN: Android and iOS `answeredReminder`.
    const onDueDay = lateDay ? dateLeftAlone || takenDate === lateDay : dateLeftAlone && dueOn === (tz ? todayIn(tz, now) : today());
    const answers = onDueDay && reminderTime ? { reminder_time: reminderTime } : {};
    const capturedBody: { payload: Parameters<typeof api.logSupplement>[2]; target: string; input: boolean } = { payload: adjusted
          ? { ...(lateDay && (dateLeftAlone || takenDate === lateDay) && { taken_on: lateDay }), dose: dose.trim() || undefined, taken_at: takenAt(), ...answers }
          : { ...(lateDay ? { taken_on: lateDay } : { taken_at: now.toISOString() }), ...answers }, target: supplementId, input: adjusted };
    log.correct(capturedBody);
    void log.submit(capturedBody);
  }

  const nextDueText = supplement ? regimenNextDueLabel(supplement, supplements.isSuccess ? supplement.doses_today : null, new Date()) : null;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 [overflow-wrap:anywhere]">
            <Pill className="size-5 text-muted-foreground" /> {regimenVocabulary(supplement?.kind).reminder}
          </DialogTitle>
          <DialogDescription>
            {memberName ? `For ${memberName} — log` : "Log"} this dose, or adjust the dose and time taken.
          </DialogDescription>
        </DialogHeader>

        <fieldset disabled={log.editsLocked} aria-describedby={logErrorId}>
        {supplements.isLoading ? (
          <div className="flex justify-center py-8">
            <Spinner className="size-6" />
          </div>
        ) : supplements.isError ? (
          <LoadError title="Couldn't load this reminder." failure={readFailure(supplements.error)} onRetry={() => supplements.refetch()} />
        ) : !supplement ? (
          <p className="py-6 text-center text-sm text-muted-foreground">
            This supplement is no longer available.
          </p>
        ) : (
          <div className="mt-2 space-y-4">
            {/* Exact regimen. */}
            <div className="rounded-md border bg-muted p-3 [overflow-wrap:anywhere]">
              <p className="[overflow-wrap:anywhere] text-sm font-medium">
                {supplement.name}
                {supplement.exclude_from_processing && <Badge variant="outline">Kept private</Badge>}
                {supplement.brand && (
                  <span className="ml-1.5 font-normal text-muted-foreground">{supplement.brand}</span>
                )}
              </p>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {supplementSummary(supplement, today())}
              </p>
              {nextDueText && <p className="mt-1 text-xs text-muted-foreground">{nextDueText}</p>}
              {memberName && (
                <p className="mt-1.5 text-xs font-medium text-foreground">For {memberName}</p>
              )}
            </div>

            {canEdit && (adjusting ? (
              <div className="space-y-3">
                <Field label="Dose taken" htmlFor="sr-dose" hint="Adjust if you took a different amount.">
                  <Input id="sr-dose" value={dose} onChange={(e) => setDose(e.target.value)} />
                </Field>
                <Field label="Date taken" htmlFor="sr-date">
                  <Input
                    id="sr-date"
                    type="date"
                    value={takenDate}
                    onChange={(e) => setTakenDate(e.target.value)}
                  />
                </Field>
                <Field label="Time taken" htmlFor="sr-time">
                  <Input
                    id="sr-time"
                    type="time"
                    value={takenTime}
                    onChange={(e) => setTakenTime(e.target.value)}
                  />
                </Field>
                <div className="flex justify-end gap-2">
                  <Button variant="ghost" onClick={() => setAdjusting(false)} disabled={log.busy}>
                    Back
                  </Button>
                  <Button onClick={() => submitLog(true)} disabled={log.busy || !takenDate || !takenTime}>
                    {log.busy && <Spinner className="size-4 text-primary-foreground" />}
                    Log adjusted dose
                  </Button>
                </div>
              </div>
            ) : (
              <div className="flex flex-col gap-2">
                <Button className="w-full" onClick={() => submitLog(false)} disabled={log.busy}>
                  {log.busy ? (
                    <Spinner className="size-4 text-primary-foreground" />
                  ) : (
                    <Check className="size-4" />
                  )}
                  Taken as prescribed
                </Button>
                <Button
                  variant="outline"
                  className="w-full"
                  onClick={() => setAdjusting(true)}
                  disabled={log.busy}
                >
                  Taken — adjust
                </Button>
              </div>
            ))}
          </div>
        )}
        </fieldset>
        {/* "Taken as prescribed" is the moment it was tapped: Retry sends that, not a later one. */}
        <FormWriteError id={logErrorId} nothingToCorrect={!adjusting && log.snapshot?.body.input === false} write={log} onRetry={log.retry} onStartNewAfterReview={log.startNewAfterReview} />
      </DialogContent>
    </Dialog>
  );
}
