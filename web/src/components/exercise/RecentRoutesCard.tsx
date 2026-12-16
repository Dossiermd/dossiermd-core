import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMemo } from "react";
import { SectionCard } from "@/components/ui/section";
import type { WorkoutSession } from "@/lib/types";
import {
  activityLabel,
  formatDistance,
  formatDuration,
  formatPace,
  sessionDurationSeconds,
} from "@/lib/workouts";
import { cn, formatDate } from "@/lib/utils";

/**
 * Cardio-view rail: the last few sessions that carry a GPS track — "saved routes" from the
 * design. Reads only Tier-0 route summaries (distance / moving time / elevation); tapping a
 * row jumps the day navigator so the full map renders in the session card.
 */
export function RecentRoutesCard({
  sessions,
  activeDay,
  onPick,
  limit = 5,
}: {
  sessions: WorkoutSession[];
  activeDay: string;
  onPick: (day: string) => void;
  limit?: number;
}) {
  useFormatPreferences();
  const rows = useMemo(
    () =>
      sessions
        .filter((s) => s.has_route)
        .sort((a, b) => b.performed_on.localeCompare(a.performed_on))
        .slice(0, limit),
    [sessions, limit],
  );
  if (rows.length === 0) return null;
  return (
    <SectionCard label="Recent routes">
      <div className="divide-y divide-border">
        {rows.map((s) => {
          const dist = s.total_distance_m ?? 0;
          const moving = sessionDurationSeconds(s);
          const meta = [
            dist > 0 ? formatDistance(dist) : null,
            moving > 0 ? formatDuration(moving) : s.moving_seconds === 0 || (s.source === "strava" && s.duration_min === 0) ? "0s" : null,
            dist > 0 && moving > 0 ? formatPace(dist, moving) : null,
            s.elevation_gain_m != null && s.elevation_gain_m > 0
              ? `↑${Math.round(s.elevation_gain_m)} m`
              : null,
          ]
            .filter(Boolean)
            .join(" · ");
          return (
            <button
              type="button"
              key={s.id}
              onClick={() => onPick(s.performed_on)}
              aria-label={`Show ${s.title || activityLabel(s.activity_type)} route · ${formatDate(s.performed_on)}`}
              className={cn(
                "block w-full rounded-lg px-2 py-2.5 text-left transition-colors",
                s.performed_on === activeDay ? "bg-accent" : "hover:bg-muted/60",
              )}
            >
              <span className="block text-[10.5px] font-semibold uppercase tracking-[0.12em] text-ink-3">
                {formatDate(s.performed_on, { weekday: "short", month: "short", day: "numeric" })}
              </span>
              <span className="mt-0.5 block truncate text-[13px] font-medium">
                {s.title || activityLabel(s.activity_type)}
              </span>
              {meta && (
                <span className="mt-px block truncate text-xs tabular-nums text-muted-foreground">
                  {meta}
                </span>
              )}
            </button>
          );
        })}
      </div>
    </SectionCard>
  );
}
