import { useRef, type ReactNode } from "react";
import { LoadError } from "@/components/ui/feedback";
import { readPresentation, retainedReadMessage, sectionReadError, type ReadPresentationInput } from "@/lib/readState";
import type { ReadFailure } from "@/lib/readFailure";
import { formatDateTime } from "@/lib/utils";

/** Mount under the read owner's session/resource/query key. No medical data is stored here.
 * Twins: Android RetainedRead/SectionReadError ↔ iOS RetainedRead/PollReadError. */
export function ReadSection<T>({ subject, query, onRetry, pending, children }: {
  subject: string;
  query: ReadPresentationInput<T>;
  onRetry: () => void;
  pending: ReactNode;
  children: (value: T) => ReactNode;
}) {
  const shown = readPresentation(query);
  const previousFailure = useRef<ReadFailure | undefined>(undefined);
  const revoked = useRef(false);
  // Initial refetch goes back to pending in TanStack; its settled failure remains visible.
  if (shown.failure) previousFailure.current = shown.failure;
  else if (!shown.refreshing && query.data !== undefined) {
    previousFailure.current = undefined;
    revoked.current = false;
  }
  const failure = shown.failure ?? previousFailure.current;
  // Twins: Android/iOS RetainedRead. Only a live success releases revoked display data.
  if (failure?.kind === "denied" || failure?.kind === "removed") revoked.current = true;
  const known = shown.fact.state === "known" && !revoked.current;
  return <>
    {failure && <LoadError variant="inline" title={known ? retainedReadMessage(subject) : sectionReadError(subject)}
      failure={failure} includeReason onRetry={onRetry} retrying={shown.refreshing} />}
    {known && shown.succeededAt && failure && <p className="text-xs text-muted-foreground">Last loaded {formatDateTime(new Date(shown.succeededAt).toISOString())}</p>}
    {shown.fact.state === "known" && !revoked.current ? children(shown.fact.value) : !failure && pending}
  </>;
}
