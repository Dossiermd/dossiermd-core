import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { ErasureStatusCard } from "@/components/ErasureStatusCard";
import { RecoveryReveal } from "@/components/RecoveryReveal";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ERASURE_COPY } from "@/lib/erasure";
import type { Schemas } from "@/lib/schema";
import { useAuth } from "./AuthProvider";
import { useUnit } from "./UnitProvider";

// ↔ Android ui/LeaveFamilyDialog.kt / iOS Screens/LeaveFamilyDialog.swift.
export const MOVED_OUT_TITLE = "Your new family is ready";
export const MOVED_OUT_BODY = "You now have your own family with a copy of your data. It has its own recovery phrase, shown once below.";
export const MOVE_OUT_UNCONFIRMED_TITLE = "Check your families";
export const MOVE_OUT_UNCONFIRMED = "We couldn't confirm the move. If you now have your own family, make a new recovery phrase for it in Settings → Security.";
export const BRIDGE_REQUEST_SENT = "Connection request sent. Sharing starts after both confirmations.";

interface AcceptedLeave {
  familyId: string;
  familyName: string;
  result: Partial<Schemas["LeaveFamilyOut"]>;
  /** Set when the person moved out into their own new family, which has its own wording. */
  movedOut?: { requestSent: boolean };
  /** The answer was lost: there may be a new family, whose phrase was lost with it. */
  unconfirmed?: boolean;
  onDismiss: () => void;
}
const LeaveFamilyResultContext = createContext<((accepted: AcceptedLeave) => void) | null>(null);

/** Mounted above the pages: family switches and profile reads cannot discard a recovery phrase.
 * The accepted result lives only in memory, until the user dismisses it. */
export function LeaveFamilyResultProvider({ children }: { children: ReactNode }) {
  const [held, setHeld] = useState<(AcceptedLeave & { userId?: string }) | null>(null);
  const qc = useQueryClient();
  const { user, refreshUser } = useAuth();
  const userId = user?.id;
  // The form calls the function it had when it was sent, so an answer that lands after another
  // login took over still names the login that asked, and is never shown to the new one.
  const accept = useCallback((leave: AcceptedLeave) => setHeld({ ...leave, userId }), [userId]);
  const accepted = held && held.userId === userId ? held : null;
  const { setActiveUnitId } = useUnit();
  const dismiss = () => {
    if (!accepted) return;
    setHeld(null);
    qc.removeQueries({ predicate: (q) => q.queryKey[1] === accepted.familyId });
    const nextFamilyId = accepted.result.copy_family_id ?? accepted.result.new_family_id;
    if (nextFamilyId) setActiveUnitId(nextFamilyId);
    void qc.invalidateQueries({ queryKey: ["close-account-preview"] });
    void refreshUser();
    accepted.onDismiss();
  };
  return <LeaveFamilyResultContext.Provider value={accept}>
    {children}
    {accepted && <LeaveFamilyResult accepted={accepted} onDismiss={dismiss} />}
  </LeaveFamilyResultContext.Provider>;
}

export function useLeaveFamilyResult() {
  const accept = useContext(LeaveFamilyResultContext);
  if (!accept) throw new Error("useLeaveFamilyResult must be used within LeaveFamilyResultProvider");
  return accept;
}

function LeaveFamilyResult({ accepted, onDismiss }: { accepted: AcceptedLeave; onDismiss: () => void }) {
  const [completed, setCompleted] = useState(false);
  const { familyName, result, movedOut, unconfirmed } = accepted;
  if (unconfirmed) {
    return <Dialog open onOpenChange={(open) => { if (!open) onDismiss(); }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{MOVE_OUT_UNCONFIRMED_TITLE}</DialogTitle>
          <DialogDescription>{MOVE_OUT_UNCONFIRMED}</DialogDescription>
        </DialogHeader>
        <Button onClick={onDismiss}>Done</Button>
      </DialogContent>
    </Dialog>;
  }
  return <Dialog open onOpenChange={(open) => { if (!open && !result.recovery_code) onDismiss(); }}>
    <DialogContent
      onEscapeKeyDown={(event) => { if (result.recovery_code) event.preventDefault(); }}
      onInteractOutside={(event) => { if (result.recovery_code) event.preventDefault(); }}>
      <DialogHeader>
        <DialogTitle>{movedOut ? MOVED_OUT_TITLE : "You have left the family"}</DialogTitle>
        <DialogDescription>{movedOut ? MOVED_OUT_BODY : `You have left ${familyName}.`}</DialogDescription>
      </DialogHeader>
      <div className="space-y-4">
        {result.request_id && <>
          <p className="text-sm">{completed ? "Your data has been deleted according to your choice." : "Your data is being deleted according to your choice. Your access to this family has ended."}</p>
          <ErasureStatusCard requestId={result.request_id} onCompleted={() => setCompleted(true)} />
        </>}
        {!movedOut && <p className="text-sm text-muted-foreground">{ERASURE_COPY.notReached}</p>}
        {movedOut?.requestSent && <p className="text-sm">{BRIDGE_REQUEST_SENT}</p>}
        {result.recovery_code ? <RecoveryReveal code={result.recovery_code} continueLabel="Done" onContinue={onDismiss} />
          : <Button onClick={onDismiss}>Done</Button>}
      </div>
    </DialogContent>
  </Dialog>;
}
