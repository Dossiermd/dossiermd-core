import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { DropletIcon } from "lucide-react";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { PollReadError } from "@/components/PollReadError";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { analyzeCycles, FLOW_LABEL, type Flow, PHASE_LABEL } from "@/lib/cycle";
import { readState, sectionReadError } from "@/lib/readState";
import type { Member } from "@/lib/types";
import { formatDate } from "@/lib/utils";

/**
 * Compact per-person cycle summary for the profile page. Renders **only when the person has
 * cycle data** (so it doesn't clutter every member's page), mirroring the other profile cards.
 * Links to the full Cycle page preselecting this member.
 */
export function CycleCard({ familyId, member }: { familyId: string; member: Member }) {
  useFormatPreferences();
  const logsQ = useQuery({
    queryKey: ["cycle", familyId, member.id],
    queryFn: () => api.listCycle(familyId, member.id),
    enabled: !!familyId && !!member.id,
  });
  // Keep this summary consistent with the full Cycle page: an active pregnancy suspends
  // predictions, and the expected lengths seed them before averages are measurable.
  const pregnanciesQ = useQuery({
    queryKey: ["pregnancies", familyId, member.id],
    queryFn: ({ signal }) => historyWindow((page) => api.listPregnancies(familyId, member.id, page), signal),
    select: (history) => history.items,
    enabled: !!familyId && !!member.id,
  });
  const prefQ = useQuery({
    queryKey: ["cycle-preference", familyId, member.id],
    queryFn: () => api.getCyclePreference(familyId, member.id),
    enabled: !!familyId && !!member.id,
  });
  // A FAILED pregnancy read is not "not pregnant": predicting a next period over an active
  // pregnancy is a false statement, so the day/phase line waits for a read that landed.
  const pregRead = readState(pregnanciesQ);
  const isPregnant = pregRead.state === "known" && pregRead.value.some((p) => p.active);
  const logs = useMemo(() => logsQ.data ?? [], [logsQ.data]);
  const stats = useMemo(
    () =>
      analyzeCycles(logs, undefined, {
        pregnant: isPregnant,
        expectedCycleLength: prefQ.data?.expected_cycle_length ?? null,
        expectedPeriodLength: prefQ.data?.expected_period_length ?? null,
      }),
    [logs, isPregnant, prefQ.data?.expected_cycle_length, prefQ.data?.expected_period_length],
  );

  const header = (
    <CardHeader className="flex flex-row flex-wrap items-center justify-between space-y-0">
      <CardTitle className="flex items-center gap-2">
        <DropletIcon className="size-4 text-rose-500" /> Cycle
      </CardTitle>
      <Link to={`/cycle?member=${member.id}`} className="text-sm text-primary hover:underline">
        Open
      </Link>
    </CardHeader>
  );

  // A failed history read can't tell a tracker from a non-tracker — say so rather than hide the
  // card (which reads as "no cycle data"). TWIN: Android CycleScreen's status-card read error.
  if (logsQ.data === undefined && logsQ.isError) {
    return (
      <Card>
        {header}
        <CardContent>
          <PollReadError
            message={sectionReadError("this person's cycle")}
            onRetry={() => void logsQ.refetch()}
            checking={logsQ.isFetching}
          />
        </CardContent>
      </Card>
    );
  }
  if (logs.length === 0) return null; // not a tracker (or still loading) → don't show

  const last = logs[0];
  return (
    <Card>
      {header}
      <CardContent className="space-y-3">
        {pregRead.state === "unavailable" ? (
          <PollReadError
            message={sectionReadError("this person's current cycle day and next period")}
            onRetry={() => void pregnanciesQ.refetch()}
            checking={pregnanciesQ.isFetching}
          />
        ) : pregRead.state === "pending" ? (
          <p className="text-sm text-muted-foreground">Checking…</p>
        ) : stats.phase === "pregnancy" ? (
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline">{PHASE_LABEL.pregnancy}</Badge>
            <span className="text-sm text-muted-foreground">predictions paused</span>
          </div>
        ) : stats.lastPeriodStart ? (
          <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
            <span className="text-2xl font-bold leading-none">Day {stats.currentCycleDay}</span>
            <Badge variant="outline">{PHASE_LABEL[stats.phase]}</Badge>
            {stats.daysUntilNextPeriod != null && (
              <span className="text-sm text-muted-foreground">
                {stats.daysUntilNextPeriod < 0
                  ? `Period estimate ${-stats.daysUntilNextPeriod} day${stats.daysUntilNextPeriod === -1 ? "" : "s"} ago`
                  : stats.daysUntilNextPeriod === 0
                    ? "Period estimated today"
                    : `Next period estimated in ${stats.daysUntilNextPeriod} day${stats.daysUntilNextPeriod === 1 ? "" : "s"}`}
              </span>
            )}
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">No period logged yet.</p>
        )}
        <p className="text-xs text-muted-foreground">
          Last entry {formatDate(last.logged_on, { month: "short", day: "numeric" })}
          {last.flow ? ` · ${FLOW_LABEL[last.flow as Flow]}` : ""}
          {stats.avgCycleLength ? ` · avg cycle ${stats.avgCycleLength}d` : ""}
        </p>
      </CardContent>
    </Card>
  );
}
