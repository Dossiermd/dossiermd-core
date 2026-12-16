import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { Syringe } from "lucide-react";
import { Link } from "react-router-dom";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { cycleStatus, FINISHED_STATUSES, nextInfusion } from "@/lib/treatment";
import type { Member } from "@/lib/types";
import { formatDate, today } from "@/lib/utils";

/**
 * Compact treatment-cycle summary on the person page — active regimens with their current
 * cycle/day and next infusion date, plus the most recent finished course so a completed
 * treatment doesn't vanish from the profile entirely. TWIN: Android PersonScreen treatment
 * section. The regimen name comes from the decrypted record; nothing sensitive is derived here.
 */
export function TreatmentsCard({ familyId, member }: { familyId: string; member: Member }) {
  useFormatPreferences();
  const cycles = useQuery({
    queryKey: ["treatments", familyId, member.id],
    queryFn: () => api.listTreatmentCycles(familyId, { member_id: member.id }),
    enabled: !!familyId,
  });

  const rows = cycles.data ?? [];
  const active = rows.filter((c) => c.status === "active");
  // Finished courses used to be invisible here: the card returned null unless something was
  // active, so a person's whole treatment history disappeared from their profile.
  const lastFinished = rows.find((c) =>
    (FINISHED_STATUSES as readonly string[]).includes(c.status),
  );
  if (active.length === 0 && !lastFinished) return null;
  const now = today();

  return (
    <SectionCard
      label="Treatment cycles"
      action={
        <Link
          to={`/treatments/${member.id}`}
          className="text-xs text-muted-foreground hover:underline"
        >
          View all
        </Link>
      }
    >
      <ul className="divide-y divide-border">
        {active.map((c) => {
          const st = cycleStatus(c, now);
          const next = nextInfusion(c, now);
          return (
            <li key={c.id} className="py-2 text-sm">
              <div className="flex items-center gap-2">
                <Syringe className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
                <span className="font-semibold text-ink-1">{c.regimen}</span>
                {st.complete ? (
                  <span className="text-xs text-green-600 dark:text-green-400">
                    Course complete
                  </span>
                ) : st.notStarted ? (
                  <span className="text-xs text-muted-foreground">Starts soon</span>
                ) : (
                  <span className="rounded-full bg-primary/10 px-2 py-0.5 text-[11px] font-semibold text-primary">
                    {st.label}
                  </span>
                )}
              </div>
              {next && !st.complete && (
                <p className="mt-0.5 pl-5 text-xs text-muted-foreground">
                  Next treatment {formatDate(next.on)}
                </p>
              )}
            </li>
          );
        })}
        {active.length === 0 && lastFinished && (
          <li className="py-2 text-sm text-muted-foreground">
            <Syringe className="mr-2 inline size-3.5" aria-hidden />
            Last treatment: <span className="text-ink-2">{lastFinished.regimen}</span> ·{" "}
            {lastFinished.status === "completed" ? "completed" : "stopped"}
          </li>
        )}
      </ul>
    </SectionCard>
  );
}
