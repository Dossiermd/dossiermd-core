import { type ReactNode, useEffect, useState } from "react";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog } from "@/components/ui/dialog";
import type { FormWriteHandle } from "@/lib/useFormWrite";

/** The one question before a form closes over a save whose answer never arrived. `onLeave` closes
 * the form; this dialog closes itself. TWIN: Android ui/WriteDialogs.kt FormLeaveConfirmation / iOS
 * UI/DialogSheet.swift `leaveFormPrompt`. */
export function LeaveFormDialog({ open, onOpenChange, onLeave }: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onLeave: () => void;
}) {
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={onOpenChange}
      title="This save hasn't been confirmed. Leave this form?"
      description="Check your saved history before starting a new entry."
      confirmLabel="Leave form"
      cancelLabel="Keep editing"
      onConfirm={() => {
        onOpenChange(false);
        onLeave();
      }}
    />
  );
}

/** What closing a form has to know about one of its keyed saves (a `useFormWrite` handle). */
export type GuardedWrite = Pick<FormWriteHandle<unknown, unknown>, "busy" | "unconfirmed"> & {
  /** For a save the form no longer shows (another person's, or another meal's): shows it again, so
   * that the question is about what is on screen. */
  reveal?: () => void;
};

/** A create form's frame: a `Dialog` that stays open while one of its saves is on the wire, and
 * asks before it closes over one whose answer never arrived. A refusal stored nothing, so it closes
 * at once. The save and its fields stay for the
 * next open. A Cancel button inside it is a `DialogClose`, so that it follows the same rule. TWIN: Android ui/WriteDialogs.kt `leaveGuard` / iOS
 * UI/DialogSheet.swift `busy` and `unresolved`. */
export function GuardedDialog({ open, onOpenChange, writes, children }: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  writes: GuardedWrite[];
  children: ReactNode;
}) {
  const [confirmLeave, setConfirmLeave] = useState(false);
  const busy = writes.some((w) => w.busy);
  const unconfirmed = writes.filter((w) => w.unconfirmed);
  const unresolved = unconfirmed.length > 0;
  // Nothing left to ask about: the answer arrived, or the session ended.
  useEffect(() => { if (!unresolved) setConfirmLeave(false); }, [unresolved]);
  return (
    <>
      <Dialog open={open} onOpenChange={(o) => {
        if (o) onOpenChange(true);
        else if (busy) return;
        else if (unresolved) {
          if (unconfirmed.every((w) => w.reveal)) unconfirmed[0].reveal!();
          setConfirmLeave(true);
        } else onOpenChange(false);
      }}>
        {children}
      </Dialog>
      <LeaveFormDialog open={open && confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => onOpenChange(false)} />
    </>
  );
}
