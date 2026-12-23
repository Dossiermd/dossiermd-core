import { ConfirmDialog } from "@/components/ui/confirm-dialog";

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
