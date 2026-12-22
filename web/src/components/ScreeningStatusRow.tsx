import { useFormatPreferences } from "@/lib/formatPreferences";
import type { ReactNode } from "react";
import { ListRow, StatusPill } from "@/components/ui/section";
import type { ScreeningStatus } from "@/lib/screening";
import { formatDate } from "@/lib/utils";

export const SCREENING_STATE_PILL: Record<string, { label: string; cls: string }> = {
  overdue: { label: "Overdue", cls: "bg-clay-tint text-clay" },
  due: { label: "Due", cls: "bg-ochre-tint text-ochre" },
  scheduled: { label: "Scheduled", cls: "bg-accent text-primary" },
  // Nothing completed and nothing booked carries no urgency — never clay or ochre.
  no_record: { label: "Nothing recorded", cls: "bg-muted text-muted-foreground" },
  done: { label: "Up to date", cls: "bg-muted text-muted-foreground" },
  past: { label: "Done", cls: "bg-muted text-muted-foreground" },
};

/** One screening's state — PURE (the hub screening tile renders it on the share page and in
 *  the viewer). `action` is the app's write-gated "Schedule" button. */
export function ScreeningStatusRow({ p, action }: { p: ScreeningStatus; action?: ReactNode }) {
  useFormatPreferences();
  const pill = SCREENING_STATE_PILL[p.state];
  return (
    <ListRow
      title={p.def.label}
      subtitle={[
        p.def.description,
        p.lastDone ? `last done ${formatDate(p.lastDone)}` : null,
        p.nextDue ? `next suggested ${formatDate(p.nextDue)}` : null,
        p.scheduledFor ? `booked for ${formatDate(p.scheduledFor)}` : null,
        p.hereditaryNote,
      ]
        .filter(Boolean)
        .join(" · ")}
      trailing={
        <div className="flex items-center gap-2">
          {pill && <StatusPill className={pill.cls}>{pill.label}</StatusPill>}
          {action}
        </div>
      }
    />
  );
}
