import { type QueryKey, useMutation, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { FormWriteError } from "@/components/FormWriteError";
import { LeaveFormDialog } from "@/components/LeaveFormDialog";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { type FormWriteHandle, useFormWrite, type WriteAck, type WriteSnapshot } from "@/lib/useFormWrite";
import { useAuth } from "@/providers/AuthProvider";

/**
 * The life of an add-or-edit dialog for one kind of record: opening, saving, closing and clearing.
 * The dialog keeps its own fields and renders them inside `RecordDialog`.
 *
 * A create is a form write (frozen body and key, safe to retry). An edit is an idempotent update.
 * The dialog never closes over a save in flight, and asks before it closes over a create whose
 * answer never arrived. The fields never outlive the signed-in person, family or `subjectId` they
 * were typed for, nor a clearing of the local health data.
 */
export function useRecordDialog<Body, Result>(options: {
  familyId: string;
  /** The person a create belongs to, when the page is about one person. */
  subjectId?: string;
  endpoint: string;
  /** An edit of a saved record. The page mounts an edit instance per open. */
  editing: boolean;
  /** Controlled open: an edit instance, or a host that opens the dialog itself. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  send: (snapshot: WriteSnapshot<Body>) => Promise<WriteAck<Result>>;
  update: (body: Body) => Promise<unknown>;
  /** Puts the fields back to a new record's. */
  reset: () => void;
  /** The lists a save changes. */
  refresh: readonly QueryKey[];
  messages: { added: string; updated: string; updateFailed: string };
  /** Plain words for a refusal this form knows; null leaves it to the shared copy. */
  explainRefusal?: (error: ApiError) => string | null;
}) {
  const { familyId, subjectId = "", endpoint, editing, reset, messages } = options;
  const [internalOpen, setInternalOpen] = useState(false);
  const [confirmLeave, setConfirmLeave] = useState(false);
  const { user } = useAuth();
  const explain = (err: unknown) => (err instanceof ApiError ? (options.explainRefusal?.(err) ?? null) : null);
  const qc = useQueryClient();
  const errorId = useId();
  const epoch = sessionEpoch();

  const setOpen = (open: boolean) => {
    options.onOpenChange?.(open);
    if (options.open === undefined) setInternalOpen(open);
  };
  const finish = () => {
    setOpen(false);
    // The add dialog stays mounted between opens.
    if (!editing) reset();
  };
  const saved = () => {
    for (const queryKey of options.refresh) qc.invalidateQueries({ queryKey });
    toast.success(editing ? messages.updated : messages.added);
    finish();
  };
  const update = useMutation({
    mutationFn: options.update,
    onSuccess: saved,
    onError: (err) => toast.error(explain(err) ?? (err instanceof ApiError ? err.message : messages.updateFailed)),
  });
  const write = useFormWrite<Body, Result>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId, endpoint },
    send: options.send,
    failureMessage: (err) => explain(err) ?? (err instanceof ApiError && err.status === 422 ? "Check the details you entered." : null),
    onAcknowledged: saved,
  });
  const busy = update.isPending || write.busy;

  const latest = useRef(reset);
  latest.current = reset;
  const scope = [familyId, user?.id, epoch, subjectId].join(":");
  const previousScope = useRef(scope);
  useEffect(() => {
    if (previousScope.current === scope) return;
    previousScope.current = scope;
    latest.current();
    setConfirmLeave(false);
  }, [scope]);
  useEffect(() => {
    const clear = () => {
      latest.current();
      setConfirmLeave(false);
    };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);

  return {
    open: options.open ?? internalOpen,
    editing,
    busy,
    write,
    errorId,
    confirmLeave,
    setConfirmLeave,
    setOpen,
    close: () => {
      if (busy) return;
      if (write.unconfirmed) setConfirmLeave(true);
      else if (write.snapshot) setOpen(false); // Refused: the fields stay for the next open.
      else finish();
    },
    save: (body: Body) => {
      if (editing) {
        update.mutate(body);
        return;
      }
      if (write.phase === "failed" && !write.editsLocked) write.correct(body);
      void write.submit(body);
    },
  };
}

/** The frame of an add-or-edit dialog: title, fields, Save, and the recovery of a failed create.
 * A create shows its `trigger`; a host that opens the dialog itself passes none. */
export function RecordDialog({ dialog, trigger, title, description, valid, submitLabel, onSubmit, children }: {
  dialog: Omit<ReturnType<typeof useRecordDialog<never, unknown>>, "save" | "write"> & {
    write: Pick<
      FormWriteHandle<never, unknown>,
      "phase" | "error" | "busy" | "canRetry" | "failureRevision" | "editsLocked" | "retry" | "startNewAfterReview"
    >;
  };
  trigger?: ReactNode;
  title: string;
  description: string;
  valid: boolean;
  submitLabel: string;
  onSubmit: () => void;
  children: ReactNode;
}) {
  const { write, busy, errorId } = dialog;
  return (
    <>
      <Dialog open={dialog.open} onOpenChange={(open) => (open ? dialog.setOpen(true) : dialog.close())}>
        {!dialog.editing && trigger && <DialogTrigger asChild>{trigger}</DialogTrigger>}
        <DialogContent>
          <form
            aria-describedby={write.error ? errorId : undefined}
            onSubmit={(e) => {
              e.preventDefault();
              if (valid) onSubmit();
            }}
          >
            <DialogHeader>
              <DialogTitle>{title}</DialogTitle>
              <DialogDescription>{description}</DialogDescription>
            </DialogHeader>
            <fieldset disabled={write.editsLocked} className="mt-4 min-w-0 space-y-4">
              {children}
              <Button type="submit" className="w-full" disabled={!valid || busy}>
                {busy && <Spinner className="size-4 text-primary-foreground" />}
                {submitLabel}
              </Button>
            </fieldset>
            <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
          </form>
        </DialogContent>
      </Dialog>
      <LeaveFormDialog open={dialog.confirmLeave} onOpenChange={dialog.setConfirmLeave} onLeave={() => dialog.setOpen(false)} />
    </>
  );
}
