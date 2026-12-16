import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { HubCopy } from "@/lib/hubs";

/** The version-conflict choice: someone saved this hub while you were editing. */
export function HubConflictDialog({
  open,
  busy,
  onLoadTheirs,
  onKeepMine,
  onDismiss,
}: {
  open: boolean;
  busy: boolean;
  onLoadTheirs: () => void;
  onKeepMine: () => void;
  onDismiss: () => void;
}) {
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onDismiss()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{HubCopy.conflictTitle}</DialogTitle>
          <DialogDescription>
            Their version was saved while you were editing. Load theirs to see it (your changes are dropped), or keep
            yours to save it over theirs.
          </DialogDescription>
        </DialogHeader>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" disabled={busy} onClick={onLoadTheirs}>
            {HubCopy.loadTheirs}
          </Button>
          <Button disabled={busy} onClick={onKeepMine}>
            {HubCopy.keepMine}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
