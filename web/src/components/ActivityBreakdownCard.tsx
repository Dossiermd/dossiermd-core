import { useQuery } from "@tanstack/react-query";
import { Dumbbell } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import { localDaysAgo, titleCase, today } from "@/lib/utils";

/**
 * Breakdown of a person's workouts by activity type over the last 90 days — count + share
 * bar. Pure frontend over the (Tier-0) session list; complements the per-metric analytics on
 * the Measurements page with an exercise-mix view. Twin: Android ActivityBreakdownCard.
 */
export function ActivityBreakdownCard({
  familyId,
  memberId,
}: {
  familyId: string;
  memberId: string;
}) {
  const end = today(); // TZ-safe device-local dates (UTC toISOString rolled over near midnight)
  const start = localDaysAgo(90);
  const sessions = useQuery({
    queryKey: ["workouts", familyId, memberId, start, end],
    queryFn: ({ signal }) => historyWindow((page) => api.listWorkouts(familyId, memberId, start, end, page), signal),
    enabled: !!familyId && !!memberId,
  });

  const rows = sessions.data?.items ?? [];
  if (rows.length === 0) return null;
  // Session counts need the whole 90 days.
  if (!sessions.data!.complete) return <HistoryTotalsUnavailable />;
  const byType = new Map<string, number>();
  for (const s of rows) byType.set(s.activity_type, (byType.get(s.activity_type) ?? 0) + 1);
  const items = [...byType.entries()].sort((a, b) => b[1] - a[1]);
  const max = Math.max(...items.map(([, n]) => n));

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-base">
          <Dumbbell className="size-4 text-muted-foreground" /> Workout types (90 days)
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2">
        {items.map(([type, n]) => (
          <div key={type} className="space-y-1">
            <div className="flex items-center justify-between text-sm">
              <span>{titleCase(type)}</span>
              <span className="tabular-nums text-muted-foreground">
                {n} session{n === 1 ? "" : "s"}
              </span>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
              <div className="h-full rounded-full bg-primary/70" style={{ width: `${(n / max) * 100}%` }} />
            </div>
          </div>
        ))}
        <p className="pt-1 text-xs text-muted-foreground">{rows.length} workouts total.</p>
      </CardContent>
    </Card>
  );
}
