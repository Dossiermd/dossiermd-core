import { type ReactNode, useEffect, useState } from "react";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog } from "@/components/ui/dialog";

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

/** A create form's frame: a `Dialog` that asks before it closes over an unconfirmed save
 * (`unresolved`). The save and its fields stay for the next open. A Cancel button inside it is a
 * `DialogClose`, so that it asks too. TWIN: Android ui/WriteDialogs.kt `leaveGuard` / iOS
 * UI/DialogSheet.swift `unresolved`. */
export function GuardedDialog({ open, onOpenChange, unresolved, children }: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  unresolved: boolean;
  children: ReactNode;
}) {
  const [confirmLeave, setConfirmLeave] = useState(false);
  // Nothing left to ask about: the answer arrived, or the session ended.
  useEffect(() => { if (!unresolved) setConfirmLeave(false); }, [unresolved]);
  return (
    <>
      <Dialog open={open} onOpenChange={(o) => { if (!o && unresolved) setConfirmLeave(true); else onOpenChange(o); }}>
        {children}
      </Dialog>
      <LeaveFormDialog open={open && confirmLeave} onOpenChange={setConfirmLeave} onLeave={() => onOpenChange(false)} />
    </>
  );
}
