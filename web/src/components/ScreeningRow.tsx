import type { Schemas } from "@/lib/schema";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { useAuth } from "@/providers/AuthProvider";
import { useQueryClient } from "@tanstack/react-query";
import { CalendarPlus, ShieldCheck } from "lucide-react";
import { useId, useEffect, useState } from "react";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { toast } from "sonner";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { ScreeningStatusRow } from "@/components/ScreeningStatusRow";
import { api, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import type { ScreeningDef, ScreeningStatus } from "@/lib/screening";
import { today as todayIso } from "@/lib/utils";

// One shared home for the screening status pill, the coverage row, and the schedule dialog —
// reused by the Screening page AND the condition hub's annual-review card (one concept, one
// component). See lib/screening.ts for the coverage math (screeningPlan).

export { SCREENING_STATE_PILL } from "@/components/ScreeningStatusRow";
export function ScreeningRow({ p, onSchedule }: { p: ScreeningStatus; onSchedule: () => void }) {
  return (
    <ScreeningStatusRow
      p={p}
      action={
        (p.state === "due" || p.state === "overdue" || p.state === "no_record") && (
          <WriteGate>
            <Button variant="outline" size="sm" onClick={onSchedule}>
              <CalendarPlus /> Schedule
            </Button>
          </WriteGate>
        )
      }
    />
  );
}

/** Creates a screening calendar event titled with the catalog label (which is what the planner
 *  matches on), recurring on the catalog's recall interval. Shared by ScreeningPage + the hub. */
export function ScheduleScreeningDialog({
  familyId,
  memberId,
  def,
  onClose,
  open = true,
}: {
  familyId: string;
  memberId: string;
  def: ScreeningDef;
  onClose: () => void;
  open?: boolean;
}) {
  const qc = useQueryClient();
  const [date, setDate] = useState("");
  const errorId = `event-create-error-${useId()}`;
  const [confirmLeave, setConfirmLeave] = useState(false);
  // The launcher keeps this component mounted while the presentation is closed.
  const eventBody = (): Schemas["EventCreate"] => ({
          member_id: memberId,
          event_type: "screening",
          title: def.label,
          scheduled_for: date,
          reminder_days_before: 30,
          recurrence_interval: def.intervalYears > 0 ? def.intervalYears : null,
          recurrence_unit: def.intervalYears > 0 ? "year" : null,
        });
  const save = useFormWrite<Schemas["EventCreate"], Awaited<ReturnType<typeof api.createEvent>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId, endpoint: "/events" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createEvent(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => {
      qc.invalidateQueries({ queryKey: ["events", familyId] });
      toast.success("Screening scheduled");
      setDate(""); onClose();
    },
  });
  const submitEvent = () => { const body = eventBody(); save.correct(body); void save.submit(body); };

  useEffect(() => { setDate(""); setConfirmLeave(false); }, [familyId, memberId]);
  useEffect(() => {
    const clear = () => { setDate(""); setConfirmLeave(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  useEffect(() => {
    if (!save.snapshot) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [save.snapshot]);

  return (
    <>
    <Dialog open={open} onOpenChange={(next) => { if (!next) { if (save.snapshot) setConfirmLeave(true); else onClose(); } }}>
      <DialogContent>
        <form aria-describedby={save.error ? errorId : undefined}
          onSubmit={(e) => {
            e.preventDefault();
            if (date) submitEvent();
          }}
        >
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <ShieldCheck className="size-4" /> Schedule {def.label.toLowerCase()}
            </DialogTitle>
            <DialogDescription>
              Adds a calendar event with a 30-day reminder
              {def.intervalYears > 0
                ? ` that repeats every ${def.intervalYears === 1 ? "year" : `${def.intervalYears} years`}.`
                : " (a one-off)."}
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={save.editsLocked} className="mt-4 space-y-4">
            <Field label="Date" htmlFor="scr-date">
              <Input
                id="scr-date"
                type="date"
                required
                min={todayIso()}
                value={date}
                onChange={(e) => setDate(e.target.value)}
              />
            </Field>
            <Button type="submit" className="w-full" disabled={!date || save.editsLocked}>
              {save.busy && <Spinner className="size-4 text-primary-foreground" />}
              Schedule
            </Button>
          </fieldset>
          <FormWriteError id={errorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
        </form>
      </DialogContent>
    </Dialog>
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      description="Your details stay here while this page is open. If you reload or leave the page, check your saved history before starting a new entry."
      confirmLabel="Leave form" onConfirm={() => { setConfirmLeave(false); onClose(); }} />
    </>
  );
}
