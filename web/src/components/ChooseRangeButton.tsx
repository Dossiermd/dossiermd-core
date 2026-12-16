import { EditRangeDialog } from "@/components/EditRangeDialog";
import { Button } from "@/components/ui/button";
import { WriteGate } from "@/components/WriteGate";
import { RangeCopy, suggestedUpsert } from "@/lib/ranges";
import type { ResolvedBand } from "@/lib/schedule";
import type { Member, MetricRange, MetricType } from "@/lib/types";

/**
 * The one "Choose a range" entry point, shown beside every "no range" caption for a metric the
 * product has a suggestion for. It opens the canonical `EditRangeDialog` (pre-filled from the
 * suggestion, with its "Use suggested range" shortcut). A write action: writers only. Renders
 * nothing when there is nothing to suggest (a range of your own is still set via "Edit range").
 * TWIN: Android/iOS "Choose a range" entry (`RangeCopy.CHOOSE_RANGE`).
 */
export function ChooseRangeButton({
  familyId,
  member,
  metric,
  customMetric,
  unit,
  override,
  suggested,
  className,
}: {
  familyId: string;
  member: Member;
  metric: MetricType;
  customMetric?: string | null;
  unit?: string | null;
  override?: MetricRange;
  suggested: ResolvedBand | null | undefined;
  className?: string;
}) {
  if (!suggestedUpsert(suggested, override, metric)) return null;
  return (
    <WriteGate>
      <EditRangeDialog
        familyId={familyId}
        member={member}
        metric={metric}
        customMetric={customMetric}
        unit={unit}
        override={override}
        suggested={suggested}
        trigger={
          <Button variant="outline" size="sm" className={className}>
            {RangeCopy.CHOOSE_RANGE}
          </Button>
        }
      />
    </WriteGate>
  );
}
