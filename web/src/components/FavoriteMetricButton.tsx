import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Star } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { awaitOwnRefresh, ownWrite } from "@/lib/realtime";
import type { MetricType } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * A star toggle that pins/unpins a metric series into the person's measurement sparklines
 * (so a rarely-updated but important metric always shows). One shared component reused by the
 * sparkline tiles, the Measurements page chart header, and the person-page card.
 */
export function FavoriteMetricButton({
  familyId,
  memberId,
  metricType,
  customMetric,
  favorite,
  className,
}: {
  familyId: string;
  memberId: string;
  metricType: MetricType;
  customMetric?: string | null;
  favorite: boolean;
  className?: string;
}) {
  const qc = useQueryClient();
  const label = favorite ? "Unpin from sparklines" : "Pin to sparklines";
  const toggle = useMutation({
    mutationFn: () =>
      ownWrite(qc, familyId, "metric-ranges", () =>
        api.favoriteMetric(familyId, {
          member_id: memberId,
          metric_type: metricType,
          custom_metric: customMetric ?? null,
          favorite: !favorite,
        }),
      ),
    onSuccess: () => awaitOwnRefresh(qc, ["metric-ranges", familyId]),
    onError: () => toast.error("Could not update favourite."),
  });
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      aria-pressed={favorite}
      disabled={toggle.isPending}
      onClick={(e) => {
        e.preventDefault();
        e.stopPropagation();
        toggle.mutate();
      }}
      className={cn(
        "grid size-11 place-items-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground",
        favorite && "text-ochre hover:text-ochre",
        className,
      )}
    >
      <Star className={cn("size-4", favorite && "fill-current")} />
    </button>
  );
}
