import { GuardedDialog } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, useId } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, sessionEpoch } from "@/lib/api";
import { CYCLE_DAY_PRIVATE, isCycleDayPrivate, isCycleDayUnreadable } from "@/lib/cycle";
import { JOURNAL_UNREADABLE_COPY } from "@/lib/journal";
import type { Member } from "@/lib/types";
import { today } from "@/lib/utils";

/**
 * Standalone "log intimacy" quick-log — record sexual activity (protected / unprotected) for a
 * day with NO period/fertility context, reachable from the header + / ⌘K for anyone. It writes
 * only the `sexual_activity` field (stored as a day entry server-side), and its history is the
 * top-level Intimacy page — nobody has to open Cycle.
 */
export function LogIntimacyDialog({
  familyId,
  member,
  open,
  onOpenChange,
}: {
  familyId: string;
  member: Member;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [date, setDate] = useState(today());
  const viewHistory = () => {
    onOpenChange(false);
    navigate(`/intimacy/${member.id}`);
  };

  // A controlled open drives the `open` prop directly, so Radix never fires
  // onOpenChange(true) to trigger a reset — re-initialise on the rising edge.
  const wasOpen = useRef(open);
  useEffect(() => {
    if (open && !wasOpen.current && !log.snapshot) setDate(today());
    wasOpen.current = open;
  }, [open]);

  const logErrorId = useId();
  const log = useFormWrite<Parameters<typeof api.logIntimacy>[1], Awaited<ReturnType<typeof api.logIntimacy>>>({
    owner: { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId: familyId ?? "", subjectId: member.id, endpoint: "intimacy-log" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await api.logIntimacy(owner.familyId, body, { idempotencyKey: key }) }),
    failureMessage: (err) => (isCycleDayPrivate(err) ? CYCLE_DAY_PRIVATE : isCycleDayUnreadable(err) ? JOURNAL_UNREADABLE_COPY.refused : null),
    correctable: (err) => isCycleDayPrivate(err) || isCycleDayUnreadable(err),
    onAcknowledged: () => {
      toast.success("Saved in Intimacy", {
        action: { label: "View", onClick: viewHistory },
      });
      qc.invalidateQueries({ queryKey: ["cycle", familyId] });
      onOpenChange(false);
    },
  });

  function submitLog(sexual_activity: "protected" | "unprotected") {
    const capturedBody = (() => { 
      return { member_id: member.id, logged_on: date, sexual_activity };
    })();
    log.correct(capturedBody);
    void log.submit(capturedBody);
  }

  return (
    <GuardedDialog open={open} onOpenChange={onOpenChange} writes={[log]}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Log intimacy</DialogTitle>
          <DialogDescription>
            For {member.display_name}. Record sexual activity for a day. Saved in Intimacy, and never included in reports or
            shares.
          </DialogDescription>
        </DialogHeader>
        <fieldset disabled={log.editsLocked} aria-describedby={logErrorId} className="mt-2 space-y-4">
          <Field label="Date" htmlFor="intimacy-date">
            <Input
              id="intimacy-date"
              type="date"
              className="w-44"
              max={today()}
              value={date}
              onChange={(e) => e.target.value && setDate(e.target.value)}
            />
          </Field>
          <div className="flex gap-2">
            <Button className="flex-1" disabled={log.editsLocked} onClick={() => submitLog("protected")}>
              {log.busy && <Spinner className="size-4 text-primary-foreground" />}
              Protected
            </Button>
            <Button
              variant="outline"
              className="flex-1"
              disabled={log.editsLocked}
              onClick={() => submitLog("unprotected")}
            >
              Unprotected
            </Button>
          </div>
          <Button variant="link" disabled={log.editsLocked} onClick={viewHistory}>
            View intimacy history
          </Button>
        </fieldset>
      
<FormWriteError id={logErrorId} write={log} onRetry={log.retry} onStartNewAfterReview={log.startNewAfterReview} />
</DialogContent>
    </GuardedDialog>
  );
}
