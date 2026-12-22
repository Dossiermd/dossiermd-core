import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { Moon } from "lucide-react";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { AddSleepDialog } from "@/components/AddSleepDialog";
import { MeasurementChart } from "@/components/MeasurementChart";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import {
  fmtDuration, normalizeSleepEntry, sleepDurationMetric, sleepDurationText,
  sleepChartData,
  sleepWindow,
  sortSleepDesc,
  summarise,
} from "@/lib/sleep";
import type { Member } from "@/lib/types";
import { formatDate } from "@/lib/utils";

const WINDOW = 14; // last-14-nights summary for the profile card



/** Compact per-person sleep summary mirroring the other profile cards. Links to the
 *  full Sleep page (preselecting this member) and logs via the shared dialog. */
export function SleepCard({ familyId, member, compact = false }: { familyId: string; member: Member; compact?: boolean }) {
  const formatContext = useFormatPreferences();
  const sleep = useQuery({
    queryKey: ["sleep", familyId, member.id],
    queryFn: () => api.listSleep(familyId, member.id),
    enabled: !!familyId && !!member.id,
  });

  const entries = useMemo(() => sortSleepDesc((sleep.data ?? []).map(normalizeSleepEntry)), [sleep.data]);
  const window = useMemo(() => sleepWindow(entries, WINDOW), [entries]);
  const summary = useMemo(() => summarise(window), [window]);
  const metric = sleepDurationMetric(window);
  const chartData = useMemo(() => sleepChartData(window, metric), [window, metric, formatContext]);

  const sleepHref = `/sleep?member=${member.id}`;

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex items-center gap-2">
          <Moon className="size-4 text-muted-foreground" /> Sleep
        </CardTitle>
        <div className="flex flex-wrap items-center gap-3">
          <WriteGate>
            <AddSleepDialog
              familyId={familyId}
              memberId={member.id}
              memberName={member.display_name}
              trigger={
                <Button variant="outline" size="sm">
                  <Moon /> Log sleep
                </Button>
              }
            />
          </WriteGate>
          <Link to={sleepHref} className="text-sm text-primary hover:underline">
            Open
          </Link>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {sleep.isError ? (
          /* Queries don't retry, so without this branch a failed fetch claimed this person
             had never logged a night. */
          <p className="py-4 text-center text-sm text-muted-foreground">
            Couldn't load sleep just now.{" "}
            <button
              type="button"
              onClick={() => sleep.refetch()}
              className="font-medium text-primary underline-offset-2 hover:underline"
            >
              Try again
            </button>
          </p>
        ) : sleep.data === undefined ? (
          /* Pending: "No sleep logged yet." is a claim, and a read that has not landed makes none. */
          <p className="py-4 text-center text-sm text-muted-foreground">Checking this person's sleep…</p>
        ) : entries.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No sleep logged yet.<WriteGate> Use “Log sleep”.</WriteGate>
          </p>
        ) : (
          <>
            <div className="grid grid-cols-3 gap-3">
              <Stat label={summary.eligibleNights > 0 ? "Avg asleep time" : "Time in bed — asleep time not recorded"} value={fmtDuration(summary.eligibleNights > 0 ? summary.duration : summary.inBedDuration)} />
              <Stat
                label="Avg quality"
                value={summary.quality != null ? `${summary.quality.toFixed(1)} / 5` : "—"}
              />
              <Stat label="Nights" value={`${summary.nightsLogged} / ${WINDOW}`} />
            </div>

            <p className="text-xs text-muted-foreground">{summary.eligibleNights} eligible asleep nights · {summary.inBedNights} timed nights</p>
            {chartData.length >= 2 && (
              <div>
                <MeasurementChart
        spokenTrend
                  data={chartData}
                  showControls={false}
                  yLabel={metric.axisLabel}
                  formatValue={(h) => fmtDuration(Math.round(h * 60))}
                />
                {/* Days, not entries: the window is now a calendar span on every client, so
                    "N / 14" reads as "N of the last 14 days" instead of being circular. */}
                <p className="mt-1 text-center text-xs text-muted-foreground">
                  {metric.label} (last {WINDOW} days)
                </p>
              </div>
            )}

            {!compact && <div className="space-y-1.5">
              {entries.slice(0, 3).map((e) => (
                <div key={e.id} className="flex items-center justify-between gap-3 text-sm">
                  <span className="text-muted-foreground">
                    {formatDate(e.night_of, { weekday: "short", month: "short", day: "numeric" })}
                  </span>
                  <span className="tabular-nums">
                    {sleepDurationText(e)}
                    {e.quality != null && (
                      <span className="ml-2 text-xs text-muted-foreground">Q{e.quality}/5</span>
                    )}
                  </span>
                </div>
              ))}
            </div>}
          </>
        )}
      </CardContent>
    </Card>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border p-3">
      <p className="text-lg font-bold leading-none">{value}</p>
      <p className="mt-1 text-xs text-muted-foreground">{label}</p>
    </div>
  );
}
