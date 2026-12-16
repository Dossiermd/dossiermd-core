import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { RECOVERY_ESCROW_COPY } from "@/lib/recoveryEscrow";
import { loadRecoveryRequest } from "@/lib/recoveryEscrowDevice";

/** "A 72-hour recovery is waiting on this device." with the way back to it, on the sign-in and
 *  forgot-password pages. Shows only when this browser holds a request (`/recovery`). */
export function RecoveryWaitingNotice() {
  const [waiting, setWaiting] = useState(false);
  useEffect(() => {
    let live = true;
    void loadRecoveryRequest().then((request) => { if (live) setWaiting(request !== null); });
    return () => { live = false; };
  }, []);
  if (!waiting) return null;
  return (
    <p data-testid="recovery.signin" className="rounded-lg border bg-muted/50 p-3 text-center text-sm text-muted-foreground">
      {RECOVERY_ESCROW_COPY.signin_waiting}{" "}
      <Link to="/recovery" className="font-medium text-primary hover:underline">{RECOVERY_ESCROW_COPY.signin_continue}</Link>
    </p>
  );
}
