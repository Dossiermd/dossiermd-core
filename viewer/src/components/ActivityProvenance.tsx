import { SOURCE_LABEL } from "@/lib/labs";
import { sleepSourceLabel } from "@/lib/sleep";
import type { SleepEntry, WorkoutSession } from "@/lib/types";

/** A workout's provenance by the ONE rule a night's uses (`sleepSourceLabel`, web lib/sleep.ts):
 *  nothing for a typed-in workout, whatever its source_app; otherwise the observation-source
 *  vocabulary with the provider — "Device · Oura". A cloud workout's `source` is the provider
 *  key ("oura"), which reads as a device source. */
export function ActivityProvenance({
  session,
}: {
  session: Pick<WorkoutSession, "source" | "source_app">;
}) {
  const source = session.source in SOURCE_LABEL ? session.source : "device";
  const label = sleepSourceLabel({
    source,
    source_app: session.source_app ?? null,
  } as Pick<SleepEntry, "source" | "source_app">);
  if (!label) return null;
  return <span className="ml-2 text-xs text-muted-foreground">{label}</span>;
}
