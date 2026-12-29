import { Activity } from "lucide-react";
import { DividedList, ListRow } from "@/components/ui/section";
import { associationPhrase, isNotable, TIER_LABEL, tierBadgeClass, tooManyReadings, type TriggerAnalysis } from "@/lib/triggers";
import { cn } from "@/lib/utils";

/** Shown where the pack catalog (and so the pack's own disclaimer) isn't reachable — a shared
 *  link or an archive. Same posture: association, never cause. */
export const TRIGGER_FALLBACK_DISCLAIMER =
  "These are associations found in this person's own records — not causes, and not a diagnosis.";

export function UnlockProgress({ logged, needed }: { logged: number; needed: number }) {
  const pct = Math.min(100, Math.round((logged / needed) * 100));
  return (
    <div className="rounded-xl border border-border bg-muted/40 p-4">
      <p className="text-sm font-medium">Pattern-finding unlocks at {needed} attacks</p>
      <p className="mt-1 text-sm text-muted-foreground">
        You've logged {logged}. We hold results until there are enough attacks to tell a real pattern from a
        coincidence.
      </p>
      <div
        className="mt-3 h-2 w-full overflow-hidden rounded-full bg-border"
        role="progressbar"
        aria-valuenow={logged}
        aria-valuemin={0}
        aria-valuemax={needed}
        aria-label="Attacks logged toward unlocking pattern analysis"
      >
        <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

/** The trigger finder's RESULT: unlock progress, or the FDR-tiered associations.
 *  PURE — TriggersPanel fetches; the share/print/viewer paths pass `trigger_analysis`. */
export function TriggerFindings({
  analysis: a,
  disclaimer,
}: {
  analysis: TriggerAnalysis | null | undefined;
  disclaimer: string | null;
}) {
  const notable = (a?.findings ?? []).filter((f) => isNotable(f.tier));
  const insufficient = (a?.findings ?? []).filter((f) => f.tier === "insufficient");
  const leftOut = tooManyReadings(a?.features_unavailable);
  return (
    <div className="space-y-4">
      {a?.status === "locked" ? (
        <UnlockProgress logged={a.attacks_logged} needed={a.attacks_needed} />
      ) : a?.status === "ready" ? (
        <>
          {notable.length ? (
            <DividedList>
              {notable.map((f) => (
                <ListRow
                  key={f.feature}
                  title={f.label}
                  subtitle={associationPhrase(f)}
                  trailing={
                    <div className="flex flex-col items-end gap-1">
                      <span className={cn("rounded-full px-2 py-0.5 text-xs font-medium", tierBadgeClass(f.tier))}>
                        {TIER_LABEL[f.tier as keyof typeof TIER_LABEL] ?? f.tier}
                      </span>
                      {f.odds_ratio != null && (
                        <span className="text-xs text-muted-foreground" title="odds ratio (95% CI)">
                          {f.odds_ratio.toFixed(1)}× ({f.ci_low?.toFixed(1)}–{f.ci_high?.toFixed(1)})
                        </span>
                      )}
                    </div>
                  }
                />
              ))}
            </DividedList>
          ) : (
            <p className="rounded-xl border border-border bg-muted/40 p-3 text-sm text-muted-foreground">
              No clear patterns yet across {a.window_days} days — keep logging attacks and your daily check-in and
              the analysis will sharpen.
            </p>
          )}
          {insufficient.length > 0 && (
            <p className="text-xs text-muted-foreground">
              Not enough data yet to assess: {insufficient.map((f) => f.label).join(", ")}.
            </p>
          )}
          {leftOut && <p className="text-xs text-muted-foreground">{leftOut}</p>}
        </>
      ) : null}
      {disclaimer && (
        <p className="flex items-start gap-2 border-t border-border pt-3 text-xs text-muted-foreground">
          <Activity className="mt-0.5 size-3.5 shrink-0" />
          {disclaimer}
        </p>
      )}
    </div>
  );
}
