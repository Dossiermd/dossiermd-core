import { useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useState, type ReactNode } from "react";
import { ErasureStatusCard } from "@/components/ErasureStatusCard";
import { RecoveryReveal } from "@/components/RecoveryReveal";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { ERASURE_COPY } from "@/lib/erasure";
import type { Schemas } from "@/lib/schema";
import { useAuth } from "./AuthProvider";
import { useUnit } from "./UnitProvider";

interface AcceptedLeave {
  familyId: string;
  familyName: string;
  result: Schemas["LeaveFamilyOut"];
  onDismiss: () => void;
}
const LeaveFamilyResultContext = createContext<((accepted: AcceptedLeave) => void) | null>(null);

/** Mounted above the pages: family switches and profile reads cannot discard a recovery phrase.
 * The accepted result lives only in memory, until the user dismisses it. */
export function LeaveFamilyResultProvider({ children }: { children: ReactNode }) {
  const [accepted, setAccepted] = useState<AcceptedLeave | null>(null);
  const qc = useQueryClient();
  const { refreshUser } = useAuth();
  const { setActiveUnitId } = useUnit();
  const dismiss = () => {
    if (!accepted) return;
    setAccepted(null);
    qc.removeQueries({ predicate: (q) => q.queryKey[1] === accepted.familyId });
    const nextFamilyId = accepted.result.copy_family_id ?? accepted.result.new_family_id;
    if (nextFamilyId) setActiveUnitId(nextFamilyId);
    void qc.invalidateQueries({ queryKey: ["close-account-preview"] });
    void refreshUser();
    accepted.onDismiss();
  };
  return <LeaveFamilyResultContext.Provider value={setAccepted}>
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
  const { familyName, result } = accepted;
  return <Dialog open onOpenChange={(open) => { if (!open && !result.recovery_code) onDismiss(); }}>
    <DialogContent
      onEscapeKeyDown={(event) => { if (result.recovery_code) event.preventDefault(); }}
      onInteractOutside={(event) => { if (result.recovery_code) event.preventDefault(); }}>
      <DialogHeader>
        <DialogTitle>You have left the family</DialogTitle>
        <DialogDescription>You have left {familyName}.</DialogDescription>
      </DialogHeader>
      <div className="space-y-4">
        {result.request_id && <>
          <p className="text-sm">{completed ? "Your data has been deleted according to your choice." : "Your data is being deleted according to your choice. Your access to this family has ended."}</p>
          <ErasureStatusCard requestId={result.request_id} onCompleted={() => setCompleted(true)} />
        </>}
        <p className="text-sm text-muted-foreground">{ERASURE_COPY.notReached}</p>
        {result.recovery_code ? <RecoveryReveal code={result.recovery_code} continueLabel="Done" onContinue={onDismiss} />
          : <Button onClick={onDismiss}>Done</Button>}
      </div>
    </DialogContent>
  </Dialog>;
}
