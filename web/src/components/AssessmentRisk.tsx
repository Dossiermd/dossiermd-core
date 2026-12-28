import { useQuery } from "@tanstack/react-query";
import { safeAuthorizeUrl } from "@/lib/integrations";
import { LifeBuoy, TriangleAlert } from "lucide-react";
import { api } from "@/lib/api";
import { needsCrisisResources } from "@/lib/questionnaires";
import type { CrisisResources as CrisisResourcesData } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * The risk surface for a completed (or in-progress) assessment.
 *
 * Two things live here because they only ever appear together:
 *
 * - `AssessmentFlagCallout` — the item-level rules this take tripped. Bands answer "how bad
 *   is the total"; some items matter on their own. PHQ-9 item 9 and EPDS item 10 (self-harm)
 *   are the standard examples, and before this existed answering PHQ-9 q9 "Nearly every day"
 *   and nothing else showed a green "Minimal depression" badge with no advice at all.
 * - `CrisisResources` — where to actually get help. The band text used to say "contact a
 *   crisis line" while the product provided no number, link or component anywhere. We never
 *   ship that instruction without the means again.
 *
 *
 * TWIN: Android `ui/AssessmentsScreen.kt` (FlagCallout/CrisisLines) ↔ iOS
 * `Screens/AssessmentsScreen.swift`. The trigger rule (`needsCrisisResources`) is shared.
 */

/** The catalog carries the resources for the account's country — served, not baked in, so
 *  the table stays correctable without a client release. Same query key + `staleTime` as
 *  every other catalog reader, so this never costs an extra request. */
export function useCrisisResources(familyId: string | undefined): CrisisResourcesData | undefined {
  const catalog = useQuery({
    queryKey: ["questionnaire-catalog", familyId],
    queryFn: () => api.getQuestionnaireCatalog(familyId!),
    enabled: !!familyId,
    staleTime: Infinity,
  });
  return catalog.data?.crisis_resources;
}

/** `tel:` needs the bare digits/symbols — "116 123" must dial, not 404. */
function telHref(number: string): string {
  return `tel:${number.replace(/[^\d+*#]/g, "")}`;
}

export function CrisisResources({ resources }: { resources: CrisisResourcesData | undefined }) {
  if (!resources) return null;
  return (
    <section
      aria-label="Where to get help"
      className="rounded-md border border-destructive/30 bg-destructive/5 p-3"
    >
      <p className="flex items-center gap-1.5 text-sm font-semibold">
        <LifeBuoy className="size-4 shrink-0 text-destructive" aria-hidden />
        Where to get help
      </p>
      {resources.lines.length > 0 && (
        <ul className="mt-2 space-y-2">
          {resources.lines.map((line) => (
            <li key={`${line.name}-${line.number}`} className="text-sm">
              <a href={telHref(line.number)} className="font-semibold text-primary hover:underline">
                {line.number}
              </a>{" "}
              <span>{line.name}</span>
              {line.hours && <span className="text-muted-foreground"> · {line.hours}</span>}
              {line.sms && <p className="text-sm text-muted-foreground">{line.sms}</p>}
            </li>
          ))}
        </ul>
      )}
      {safeAuthorizeUrl(resources.fallback_url) && (
        <p className="mt-2 text-sm">
          <a
            href={safeAuthorizeUrl(resources.fallback_url)!}
            target="_blank"
            rel="noreferrer"
            className="text-primary hover:underline"
          >
            Find a helpline near you
          </a>
        </p>
      )}
      <p className="mt-1 text-sm text-muted-foreground">{resources.emergency_hint}</p>
    </section>
  );
}

export function AssessmentFlagCallout({
  flags,
  bandSeverity,
  category,
  advice,
  resources,
  className,
}: {
  flags: { question_id: string; label: string; advice: string; crisis?: boolean }[];
  bandSeverity?: string | null;
  /** The questionnaire's category: decides whether crisis lines fit a severe total. */
  category: string | undefined;
  /** The severe band's own advice (`severeAdvice`). A form shows it separately. */
  advice?: string | null;
  resources: CrisisResourcesData | undefined;
  className?: string;
}) {
  const showCrisis = needsCrisisResources(flags, bandSeverity, category);
  if (flags.length === 0 && !advice && !showCrisis) return null;
  return (
    // Not a live region itself: one that mounts with its content is not reliably announced. A
    // form where this appears mid-answer wraps it in one (`TakeAssessmentDialog`).
    <div
      className={cn(
        "space-y-3 rounded-md border border-destructive/40 bg-destructive/5 p-3",
        className,
      )}
    >
      {flags.length > 0 && (
        <ul className="space-y-3" aria-label="What stood out in your answers">
          {flags.map((f) => (
            <li key={f.question_id}>
              <p className="flex items-start gap-1.5 text-sm font-semibold">
                <TriangleAlert className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
                {f.label}
              </p>
              {/* Body size, full contrast. This is the most important text on the screen. */}
              <p className="mt-1 text-sm">{f.advice}</p>
            </li>
          ))}
        </ul>
      )}
      {advice && <p className="text-sm">{advice}</p>}
      {showCrisis && <CrisisResources resources={resources} />}
    </div>
  );
}
