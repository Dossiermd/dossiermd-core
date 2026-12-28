import { useEffect, useState } from "react";
import { Check } from "lucide-react";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Button } from "@/components/ui/button";
import { EVENT_MOVED, type FormWriteHandle } from "@/lib/useFormWrite";

type WritePresentation = Pick<FormWriteHandle<unknown, unknown>, "phase" | "error" | "busy" | "canRetry" | "editsLocked" | "failureRevision">;

/** One associated announcer per failure transition; callers associate the form with id.
 * Retry resends the attempt as it was sent, so it is offered only while the fields are locked to
 * that attempt. After a refusal that unlocked them, the form's own button sends what they show now,
 * under the same key. `nothingToCorrect`: a write with no fields to change (a one-tap entry, a chosen file).
 * TWIN: Android FormWriteState.canRetry/canReplay ↔ iOS CreateSubmit.canRetry/canReplay.
 * Reviewed reset mirrors Android FormActionMessage / iOS FormActionMessage. */
export function FormWriteError({ id, write, onRetry, onStartNewAfterReview, recoveryHint, nothingToCorrect }: {
  id: string;
  nothingToCorrect?: boolean;
  recoveryHint?: string;
  write: WritePresentation;
  onRetry: () => void | Promise<void>;
  onStartNewAfterReview?: () => void;
}) {
  const [reviewOpen, setReviewOpen] = useState(false);
  const canStartNew = !!onStartNewAfterReview && !write.busy && !write.canRetry
    && (write.phase === "parked" || write.phase === "failed");
  // Nothing was saved, so there is no history to check: the reset only reads the event again.
  const moved = write.error === EVENT_MOVED;
  useEffect(() => { if (!canStartNew) setReviewOpen(false); }, [canStartNew]);
  if (!write.error) {
    const message = write.phase === "confirmed" ? "Saved" : write.phase === "queued" ? "Saved on this device — waiting to sync." : null;
    return message ? <p id={id} role="status" className="flex items-center gap-1.5 text-xs text-muted-foreground"><Check aria-hidden className="size-3.5 shrink-0" />{message}</p> : null;
  }
  return (
    <div className="space-y-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm">
      <p id={id} key={write.failureRevision} role="alert" className="text-destructive">{write.error}</p>
      {!moved && <p className="text-muted-foreground">{recoveryHint ?? "Your details stay here while this page is open. If you reload or leave the page, check your saved history before starting a new entry."}</p>}
      {write.canRetry && (write.editsLocked || nothingToCorrect) && <Button type="button" variant="outline" size="sm" aria-describedby={id} disabled={write.busy} onClick={() => { void onRetry(); }}>Retry</Button>}
      {canStartNew && <Button type="button" variant="outline" size="sm" aria-describedby={id} onClick={() => { if (moved) onStartNewAfterReview?.(); else setReviewOpen(true); }}>{moved ? "Refresh" : "Start a new entry"}</Button>}
      <ConfirmDialog open={reviewOpen && canStartNew} onOpenChange={setReviewOpen}
        title="Start a new entry?"
        description="Check your saved history first. This entry may already have been saved. Starting again could create a duplicate."
        confirmLabel="Start new entry" cancelLabel="Keep this entry" onConfirm={() => { setReviewOpen(false); onStartNewAfterReview?.(); }} />
    </div>
  );
}
