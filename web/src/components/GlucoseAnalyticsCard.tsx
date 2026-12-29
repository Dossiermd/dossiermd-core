import { useQuery } from "@tanstack/react-query";
import { DropletIcon } from "lucide-react";
import { useMemo, useState } from "react";
import { GLUCOSE_AGP_SLOTS, GlucoseAnalyticsBody } from "@/components/GlucoseAnalyticsView";
import { TimeRangeChips } from "@/components/TimeRangeChips";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { LoadError } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { accountDisplayUnit } from "@/lib/schedule";
import { measurementFetchBounds, validMeasurementRange, type MeasurementWindow, type TimeRangeSel } from "@/lib/timeRange";
import { summaryScope, useMeasurementSummary } from "@/lib/useMeasurementSummary";
import type { Member } from "@/lib/types";
import { effectiveTimeZone, today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { GLUCOSE_DISPLAY_UNIT } from "@/components/glucoseSummary";

/**
 * The glucose card's complete server summary for the EXACT selected window (no 90-day
 * cap standing in for it), canonical mmol/L with AGP 48 — one scope shared with the metric
 * panel on the same page. The server owns every figure, share and target.
 */
export function useGlucoseSummary(familyId: string, memberId: string, range: TimeRangeSel, resolvedWindow?: MeasurementWindow | null) {
  // Cheap probe: does this person track glucose at all? (limit 1, mounted on every person page.)
  const probe = useQuery({
    queryKey: ["measurements", familyId, memberId, "blood_glucose", "probe"],
    queryFn: () =>
      api.listMeasurements(familyId, { member_id: memberId, metric_type: "blood_glucose", limit: 1 }),
    enabled: !!familyId && !!memberId,
  });
  const hasGlucose = (probe.data?.length ?? 0) > 0;
  const zone = effectiveTimeZone();
  const accountDate = today();
  const selected = useMemo(
    () => resolvedWindow !== undefined ? resolvedWindow : validMeasurementRange(range) ? measurementFetchBounds(range, zone) : null,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [resolvedWindow, range, zone, accountDate],
  );
  const scope = useMemo(
    () => hasGlucose && selected ? summaryScope(memberId, "blood_glucose", null, null, selected, { agpSlots: GLUCOSE_AGP_SLOTS }) : null,
    [hasGlucose, selected, memberId],
  );
  const summary = useMeasurementSummary(familyId, scope);
  return {
    hasGlucose,
    state: summary.state,
    isLoading: probe.isLoading || summary.isLoading,
    // Only when there is nothing to show: a failed refresh keeps the figures it has.
    isError: (probe.isError && !probe.data) || (summary.isError && summary.state.status !== "ready"),
    refetch: () => (probe.isError ? void probe.refetch() : summary.refetch()),
  };
}

export function GlucoseAnalyticsCard({
  familyId,
  member,
  range: controlledRange,
  onRangeChange,
  measurementWindow,
}: {
  familyId: string;
  member: Member;
  /** The page's window, when a page owns one. */
  range?: TimeRangeSel;
  measurementWindow?: MeasurementWindow | null;
  onRangeChange?: (r: TimeRangeSel) => void;
}) {
  const { user } = useAuth();
  // Measurement-specific default: fourteen account days, an explicit choice is kept.
  const [ownRange, setOwnRange] = useState<TimeRangeSel>({ preset: "14d" });
  const controlled = controlledRange !== undefined;
  const range = controlled ? controlledRange : ownRange;
  const setRange = controlled ? (onRangeChange ?? (() => {})) : setOwnRange;
  const g = useGlucoseSummary(familyId, member.id, range, measurementWindow);

  // Not a glucose-tracking person — render nothing so the card doesn't clutter profiles.
  if (!g.hasGlucose && !g.isError) return null;
  return (
    <Card>
      <CardHeader className="flex-col items-start gap-2 space-y-0">
        <CardTitle className="flex items-center gap-2">
          <DropletIcon className="size-4 text-muted-foreground" /> Glucose analytics
        </CardTitle>
        {!controlled && <TimeRangeChips value={range} onChange={setRange} />}
      </CardHeader>
      <CardContent>
        {g.isError ? (
          <LoadError title="Could not load glucose analytics" onRetry={g.refetch} />
        ) : (
          <GlucoseAnalyticsBody
            summaryState={g.state}
            displayUnit={accountDisplayUnit("blood_glucose", user) ?? GLUCOSE_DISPLAY_UNIT}
            loading={g.isLoading}
          />
        )}
      </CardContent>
    </Card>
  );
}
