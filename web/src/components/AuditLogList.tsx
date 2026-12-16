import { useFormatPreferences } from "@/lib/formatPreferences";
import { Cpu, User } from "lucide-react";
import type { AuditEntry } from "@/lib/types";
import { formatDateTime, titleCase } from "@/lib/utils";

/**
 * The audit-entry row list — one shared component for the Settings "Activity log" card
 * (compact, recent) and the dedicated Activity log page (filtered + paged). One concept,
 * one component so the row layout never diverges.
 */
export function AuditLogList({ entries }: { entries: AuditEntry[] }) {
  useFormatPreferences();
  return (
    <ul className="divide-y">
      {entries.map((e) => (
        <li key={e.id} className="flex items-start gap-3 py-2.5">
          <span
            className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-accent text-accent-foreground [&_svg]:size-3.5"
            title={e.actor_type}
          >
            {e.actor_type === "user" ? <User /> : <Cpu />}
          </span>
          <div className="min-w-0 flex-1">
            {/* A reason can be one unbroken token ("[profile,records,…]"), so let it break
                anywhere rather than widen the page. */}
            <p className="text-sm [overflow-wrap:anywhere]">
              <span className="font-medium">{titleCase(e.action)}</span>
              {e.reason ? <span className="text-muted-foreground"> — {e.reason}</span> : ""}
            </p>
            <p className="text-xs text-muted-foreground">
              {e.actor_label} · {formatDateTime(e.created_at)}
            </p>
          </div>
        </li>
      ))}
    </ul>
  );
}
