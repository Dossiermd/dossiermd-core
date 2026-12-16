import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { carbDaysFrom, CarbsTrendChart } from "@/components/CarbsTrendChart";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { rangeFetchBounds, windowPhrase, type TimeRangeSel } from "@/lib/timeRange";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import type { Member } from "@/lib/types";
import { localDaysAgo, today as todayIso } from "@/lib/utils";

/**
 * Daily carbohydrate trend over the last two weeks, from the food diary. `framed=false` is
 * the hub tile (the frame is HubTileFrame's). TWIN: Android `CarbsPanel`.
 */
export function CarbsTrendCard({ familyId, member, framed = true, range }: { familyId: string; member: Member; framed?: boolean; range?: TimeRangeSel }) {
  const { start, end } = range ? rangeFetchBounds(range) : { start: localDaysAgo(13), end: todayIso() };
  const entries = useQuery({
    queryKey: ["food-entries", familyId, member.id, "hub-carbs", start, end ?? ""],
    queryFn: ({ signal }) => historyWindow((page) => api.listFoodEntries(familyId, member.id, start, end, page), signal),
    enabled: !!familyId && !!member.id,
  });
  const days = useMemo(() => carbDaysFrom(entries.data?.items ?? []), [entries.data]);
  if (!framed && entries.isLoading) return <div className="flex justify-center py-6"><Spinner className="size-5" /></div>;
  if (!framed && entries.isError) return <LoadError variant="inline" title="Couldn't load this tile" onRetry={() => void entries.refetch()} />;
  if (entries.data && !entries.data.complete) return framed ? null : <HistoryTotalsUnavailable />;
  if (days.length < 2) {
    return framed ? null : <p className="py-4 text-sm text-muted-foreground">Not enough days of carbs logged yet.</p>;
  }
  const chart = <CarbsTrendChart days={days} memberId={member.id} showControls={framed && !range} caption={range ? `Daily carbs (g) · ${windowPhrase(range)}` : "Daily carbs (g) · last 14 days"} />;
  return framed ? <SectionCard label="Carbohydrates">{chart}</SectionCard> : chart;
}
