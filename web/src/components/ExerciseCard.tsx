import { useQuery } from "@tanstack/react-query";
import { Dumbbell } from "lucide-react";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { PollReadError } from "@/components/PollReadError";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import { readState, sectionReadError } from "@/lib/readState";
import { useFormatPreferences } from "@/lib/formatPreferences";
import type { Member } from "@/lib/types";
import { cn, formatDate, today as todayIso } from "@/lib/utils";
import {
  activityLabel,
  addDays,
  countedSetCount,
  formatDistance,
  formatDuration,
  sessionDistanceM,
  sessionDurationMinutes,
  sessionDurationSeconds,
  sessionVolume,
  startOfWeek,
} from "@/lib/workouts";

const WINDOW = 28;

/** Compact per-person exercise summary mirroring the other profile cards: this week's
 *  active minutes vs goal + recent sessions, linking to the Exercise page. */
export function ExerciseCard({ familyId, member }: { familyId: string; member: Member }) {
  useFormatPreferences();
  const today = todayIso();
  const windowStart = addDays(today, -(WINDOW - 1));

  const workouts = useQuery({
    queryKey: ["workouts", familyId, member.id, windowStart, today],
    queryFn: ({ signal }) => historyWindow((page) => api.listWorkouts(familyId, member.id, windowStart, today, page), signal),
    enabled: !!familyId && !!member.id,
  });
  const goal = useQuery({
    queryKey: ["workout-goal", familyId, member.id],
    queryFn: () => api.getWorkoutGoal(familyId, member.id),
    enabled: !!familyId && !!member.id,
  });

  // "No workouts logged." only from a read that landed; the week's numbers below render
  // only in the known branch, so a failed read never reads as "0 / 3 workouts".
  const read = readState(workouts);
  const subject = "this person's workouts";
  const all = workouts.data?.items ?? [];
  const weekStart = startOfWeek(today);
  const week = useMemo(() => all.filter((s) => s.performed_on >= weekStart), [all, weekStart]);
  const weekMinutes = week.reduce((t, s) => t + sessionDurationMinutes(s), 0);
  const weekSets = week.reduce((t, s) => t + countedSetCount(s), 0);
  const minTarget = goal.data?.weekly_active_minutes_target ?? 150;
  const sessTarget = goal.data?.weekly_sessions_target ?? 3;
  const pct = minTarget > 0 ? Math.min(1, weekMinutes / minTarget) : 0;

  const recent = all.slice(0, 3);

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex items-center gap-2">
          <Dumbbell className="size-4 text-muted-foreground" /> Exercise
        </CardTitle>
        <Link to={`/exercise?member=${member.id}`} className="text-sm text-primary hover:underline">
          Open
        </Link>
      </CardHeader>
      <CardContent className="space-y-4">
        {read.state === "pending" ? (
          <p className="py-4 text-center text-sm text-muted-foreground">Checking {subject}…</p>
        ) : read.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError(subject)}
            onRetry={() => void workouts.refetch()}
            checking={false}
          />
        ) : !read.value.complete ? (
          <HistoryTotalsUnavailable className="py-4 text-center text-sm text-muted-foreground" />
        ) : read.value.items.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No workouts logged. Open to start tracking training.
          </p>
        ) : (
          <>
            <div>
              <div className="flex items-baseline justify-between text-sm">
                <span className="text-muted-foreground">This week</span>
                <span className="font-semibold tabular-nums">
                  {week.length} / {sessTarget} workouts
                </span>
              </div>
              <div className="mt-2 h-2 overflow-hidden rounded-full bg-muted">
                <div className={cn("h-full rounded-full bg-primary")} style={{ width: `${pct * 100}%` }} />
              </div>
              <div className="mt-1 flex justify-between text-xs text-muted-foreground">
                <span>
                  {Math.round(weekMinutes)} / {minTarget} active min
                </span>
                {weekSets > 0 && <span>{weekSets} working sets</span>}
              </div>
            </div>

            <div className="space-y-1">
              {recent.map((s) => {
                const dist = sessionDistanceM(s);
                const vol = sessionVolume(s);
                return (
                  <div key={s.id} className="flex items-center justify-between gap-2 text-sm">
                    <span className="truncate">{s.title || activityLabel(s.activity_type)}</span>
                    <span className="shrink-0 text-xs text-muted-foreground">
                      {formatDate(s.performed_on, { month: "short", day: "numeric" })}
                      {dist > 0 ? ` · ${formatDistance(dist)}` : ""}
                      {vol > 0 ? ` · ${Math.round(vol).toLocaleString()}kg` : ""}
                      {dist === 0 && vol === 0 ? ` · ${formatDuration(sessionDurationSeconds(s))}` : ""}
                    </span>
                  </div>
                );
              })}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
