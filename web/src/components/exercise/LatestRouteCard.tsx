import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMemo } from "react";
import { RouteCard } from "@/components/RouteMap";
import { SectionLabel } from "@/components/ui/section";
import type { WorkoutSession } from "@/lib/types";
import { activityLabel } from "@/lib/workouts";
import { formatDate } from "@/lib/utils";

/**
 * Cardio-view lead: the most recent session with a GPS track, front-and-centre (the design's
 * "route map leads Cardio" rule). Header links back to that session's day; the map itself is
 * the shared `RouteCard` (Tier-0 summary stats + lazily decrypted track on the OSM basemap).
 */
export function LatestRouteCard({
  familyId,
  sessions,
  onPick,
}: {
  familyId: string;
  sessions: WorkoutSession[];
  onPick: (day: string) => void;
}) {
  useFormatPreferences();
  const latest = useMemo(
    () =>
      sessions
        .filter((s) => s.has_route)
        .sort((a, b) => b.performed_on.localeCompare(a.performed_on))[0],
    [sessions],
  );
  if (!latest) return null;
  return (
    <section aria-label="Latest route">
      <div className="flex items-baseline justify-between gap-3">
        <SectionLabel>Latest route</SectionLabel>
        <button
          type="button"
          onClick={() => onPick(latest.performed_on)}
          className="truncate text-xs text-muted-foreground transition-colors hover:text-foreground"
        >
          {latest.title || activityLabel(latest.activity_type)} · {formatDate(latest.performed_on)}
        </button>
      </div>
      <RouteCard familyId={familyId} session={latest} />
    </section>
  );
}
