import { LoadError } from "@/components/ui/feedback";
import type { ReadFailure } from "@/lib/readFailure";
import { retainedReadMessage } from "@/lib/readState";

/** Compatibility adapter; LoadError owns notice markup and announcement policy.
 * Twins: Android design/SectionReadError ↔ iOS PollReadError. */
export function PollReadError({ message, onRetry, checking, failure, stale, subject }: {
  message: string;
  onRetry: () => void;
  checking: boolean;
  failure?: ReadFailure;
  stale?: boolean;
  subject?: string;
}) {
  return <LoadError variant="inline" title={stale && subject ? retainedReadMessage(subject) : message}
    onRetry={onRetry} retrying={checking} checkingLabel="Checking…" failure={failure} includeReason={!!(stale && subject)} />;
}
