// The public recipient pages' wait for a busy security-check lane: the exact
// sentence counts down from the RECEIPT deadline, the button enables only when it ends,
// expiry never retries by itself, and one click makes one call.
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { foregroundWaitMessage, remainingForegroundRetry, type ForegroundRetry } from "@/lib/foregroundAdmission";
import { formatDateTime } from "@/lib/utils";

export const FOREGROUND_READY = "You can try again now.";

export function ForegroundRetryNotice({ retry, onRetry }: { retry: ForegroundRetry; onRetry: () => void }) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  const [clicked, setClicked] = useState(false);
  const deadline = retry.wait.deadlineEpochSeconds;
  const waiting = deadline > now;
  useEffect(() => {
    if (!waiting) return;
    const timer = setTimeout(() => setNow(Date.now() / 1000), Math.max(50, Math.min(1000, (deadline - now) * 1000)));
    return () => clearTimeout(timer);
  }, [waiting, deadline, now]);
  return (
    <div className="space-y-3 text-center" role="status">
      <p className="text-sm text-muted-foreground">
        {waiting ? foregroundWaitMessage(remainingForegroundRetry(retry, now), formatDateTime(deadline * 1000)) : FOREGROUND_READY}
      </p>
      <Button
        disabled={waiting || clicked}
        onClick={() => {
          setClicked(true);
          onRetry();
        }}
      >
        Try again
      </Button>
    </div>
  );
}
