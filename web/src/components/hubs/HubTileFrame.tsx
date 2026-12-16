import { useId, type ReactNode } from "react";
import { Card } from "@/components/ui/card";
import { Spinner } from "@/components/ui/feedback";
import { HubCopy, tileStatusMessage, type HubTilePresentation } from "@/lib/hubs";
import type { TileResult } from "@/lib/hubTypes";
import { cn } from "@/lib/utils";

/**
 * The ONE hub tile chrome: a real heading, the "Own window" badge, the status
 * states (`tileStatusMessage` — a tile is never silently blank), and an actions slot (the
 * editor's toolbar). PURE: the share page, the print route and the offline viewer render it.
 * A `role="group"` (not a region) so a dashboard of 24 tiles doesn't flood the landmark list.
 * Twin concept: Android/iOS `HubTileFrame`.
 */
export function HubTileFrame({
  title,
  presentation,
  result,
  loading = false,
  ownWindow = false,
  actions,
  children,
  className,
}: {
  title: string;
  presentation: HubTilePresentation;
  result?: TileResult | null;
  loading?: boolean;
  ownWindow?: boolean;
  actions?: ReactNode;
  children?: ReactNode;
  className?: string;
}) {
  const headingId = useId();
  const message = result ? tileStatusMessage(result.status, result.reason ?? null, result.detail ?? null) : null;
  return (
    <Card
      role="group"
      aria-labelledby={headingId}
      aria-busy={presentation === "loading"}
      className={cn("min-h-[inherit] min-w-0 p-[18px] print:break-inside-avoid", className)}
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h3
          id={headingId}
          className="flex min-w-0 items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-3"
        >
          <span className="break-words">{title}</span>
          {ownWindow && (
            <span className="shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-medium normal-case tracking-normal text-muted-foreground">
              {HubCopy.ownWindow}
            </span>
          )}
        </h3>
        {actions}
      </div>
      <div className="min-h-0 min-w-0">
        {loading ? (
          <div className="flex items-center gap-2 py-4">
            <Spinner className="size-5" />
            <p className="text-sm text-muted-foreground">{HubCopy.loadingTile}</p>
          </div>
        ) : message ? (
          <p className="py-4 text-sm text-muted-foreground">{message}</p>
        ) : (
          children
        )}
      </div>
    </Card>
  );
}
