import { useFormatPreferences } from "@/lib/formatPreferences";
import type { ReactNode } from "react";
import { Dot, type Tone } from "@/components/ui/section";
import { humanAuditAction } from "@/lib/auditLabels";
import type { AuditEntry } from "@/lib/types";
import { formatDateTime, titleCase } from "@/lib/utils";

/** One audit / activity-log row — shared by the Dashboard activity feed and the
 *  Admin global log.
 *
 *  Two presentations from one component:
 *   - `icon` mode (default): a leading glyph beside title + meta (the divided list).
 *   - `tone` mode: a colored timeline node dot, for the Dashboard "Recent activity"
 *     rail (a vertical spine drawn by the parent; each row hangs a node off it).
 *
 *  `humanize` renders the action with `humanAuditAction` (patient-friendly labels
 *  for the dashboard feed). The Activity log page keeps raw enum names — leave
 *  it off there. */
export function AuditEventRow({
  entry,
  icon,
  tone,
  humanize = false,
}: {
  entry: AuditEntry;
  icon?: ReactNode;
  tone?: Tone;
  humanize?: boolean;
}) {
  useFormatPreferences();
  const label = humanize ? humanAuditAction(entry.action) : titleCase(entry.action);

  if (tone) {
    return (
      <div className="relative pb-3.5 last:pb-0">
        <Dot
          tone={tone}
          className="absolute -left-[18px] top-[3px] ring-[3px] ring-card"
        />
        {/* A reason can be one unbroken token ("[profile,records,…]"), so let it break
            anywhere rather than widen the page. */}
        <p className="text-[13px] font-semibold [overflow-wrap:anywhere]">
          {label}
          {entry.reason ? <span className="text-muted-foreground"> — {entry.reason}</span> : ""}
        </p>
        <p className="mt-px text-[11.5px] font-medium text-muted-foreground">
          {entry.actor_label} · {formatDateTime(entry.created_at)}
        </p>
      </div>
    );
  }

  return (
    <div className="flex items-start gap-3 px-4 py-2.5">
      {icon}
      <div className="min-w-0 flex-1">
        <p className="text-sm [overflow-wrap:anywhere]">
          {label}
          {entry.reason ? <span className="text-muted-foreground"> — {entry.reason}</span> : ""}
        </p>
        <p className="text-xs text-muted-foreground">
          {entry.actor_label} · {formatDateTime(entry.created_at)}
        </p>
      </div>
    </div>
  );
}
