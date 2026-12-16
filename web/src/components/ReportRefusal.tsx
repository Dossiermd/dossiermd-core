import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import {
  errorDetailCode,
  REPORT_RETRY_LABEL,
  reportAvailabilityMessage,
  reportRetryDelaySeconds,
} from "@/lib/reportAvailability";

/** A report/link refusal the UI shows instead of any report, link or password. */
export type ReportRefusalState = { message: string; retryAfterSeconds: number | null };

/** Read a refusal from a failed report/link request, or null when it is unrelated (a
 *  network failure, a private-source 409, a session rejection keep their own handling). */
export function reportRefusalOf(error: unknown, publicLink = false): ReportRefusalState | null {
  if (!(error instanceof ApiError)) return null;
  const code = errorDetailCode(error.detail);
  const message = reportAvailabilityMessage(error.status, code, publicLink);
  if (message === null) return null;
  return {
    message,
    retryAfterSeconds: reportRetryDelaySeconds(error.status, code, error.retryAfterSeconds ?? null),
  };
}

/** True once a refusal's wait has elapsed. Only enables an explicit retry: it never sends a
 *  request itself, and unmounting or a new refusal cancels the pending timer. */
export function useRetryReady(refusal: ReportRefusalState | null): boolean {
  const seconds = refusal?.retryAfterSeconds ?? null;
  const [ready, setReady] = useState(seconds === null);
  useEffect(() => {
    if (seconds === null) {
      setReady(true);
      return;
    }
    setReady(false);
    const id = setTimeout(() => setReady(true), seconds * 1000);
    return () => clearTimeout(id);
  }, [seconds, refusal]);
  return ready;
}

/** The one rendering of a report refusal: fixed copy, plus "Try again" only for a temporary
 *  (recovery/busy) refusal, disabled until the server's wait has passed. */
export function ReportRefusal({
  refusal,
  onRetry,
  className,
}: {
  refusal: ReportRefusalState;
  onRetry?: () => void;
  className?: string;
}) {
  const ready = useRetryReady(refusal);
  return (
    <div role="alert" className={className ?? "space-y-2 text-sm text-muted-foreground"}>
      <p>{refusal.message}</p>
      {refusal.retryAfterSeconds !== null && onRetry && (
        <Button variant="outline" size="sm" disabled={!ready} onClick={onRetry}>
          {REPORT_RETRY_LABEL}
        </Button>
      )}
    </div>
  );
}
