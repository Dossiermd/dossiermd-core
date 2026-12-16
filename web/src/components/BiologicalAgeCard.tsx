import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useState } from "react";
import { api } from "@/lib/api";
import { readBudgetErrorMessage } from "@/lib/readBudgetMessages";
import { ActionLink, SectionCard } from "@/components/ui/section";
import { cn } from "@/lib/utils";
import { tidyNumber } from "@/lib/units";

/**
 * Biological age from bloodwork (Levine 2018 PhenoAge).
 *
 * This is the one feature here that could most easily become health-anxiety bait, so the copy
 * is deliberately careful: it is presented as a **population mortality-risk model**, the nine
 * inputs and their individual effects are always one click away, the paper is cited, and the
 * card says in plain words that it is not a diagnosis. A number this evocative has to show its
 * working — see `app/services/phenoage.py` for the formula.
 *
 * Renders nothing when the endpoint 404s, which it does whenever any of the nine markers is
 * missing or stale. Absence is the correct output of an honest model, not an error state.
 */

/** Under this many years, the gap is noise rather than a finding worth colouring. */
const MEANINGFUL_DELTA_YEARS = 1;

function deltaTone(delta: number): string {
  if (Math.abs(delta) < MEANINGFUL_DELTA_YEARS) return "text-steel";
  return delta < 0 ? "text-sage" : "text-ochre";
}

function deltaPhrase(delta: number): string {
  const years = Math.abs(delta);
  const rounded = years >= 10 ? Math.round(years) : Math.round(years * 10) / 10;
  if (years < MEANINGFUL_DELTA_YEARS) return "about the same as your actual age";
  return `${rounded} ${rounded === 1 ? "year" : "years"} ${delta < 0 ? "younger" : "older"} than your actual age`;
}

export function BiologicalAgeCard({
  familyId,
  memberId,
}: {
  familyId: string;
  memberId: string;
}) {
  const [open, setOpen] = useState(false);
  const q = useFeatureQuery(["labs"], {
    queryKey: ["biological-age", familyId, memberId],
    queryFn: ({ signal }) => api.getBiologicalAge(familyId, memberId, signal),
    enabled: !!familyId && !!memberId,
    // A 404 means "not computable from this person's bloodwork" — a normal answer, not a
    // transient failure, so don't retry it.
    retry: false,
  });

  // Too much lab history to estimate from is an answer, not "not enough bloodwork".
  const budget = q.isError ? readBudgetErrorMessage(q.error) : null;
  if (budget) {
    return (
      <SectionCard label="Biological age">
        <p className="text-sm text-muted-foreground">{budget}</p>
      </SectionCard>
    );
  }
  if (q.isLoading || q.isError || !q.data) return null;
  const d = q.data;

  return (
    <SectionCard
      label="Biological age"
      // A real <button>: ActionLink renders a <span>, so hanging onClick on it directly would
      // give a control that a keyboard user cannot reach.
      action={
        <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
          <ActionLink>{open ? "Hide" : "How?"}</ActionLink>
        </button>
      }
    >
      <div className="flex items-baseline gap-2">
        <span className="font-serif text-[30px] font-semibold leading-none tabular-nums">
          {Math.round(d.phenotypic_age)}
        </span>
        <span className="text-[13px] text-muted-foreground">
          vs {Math.round(d.chronological_age)} actual
        </span>
      </div>
      <p className={cn("mt-1.5 text-[13.5px] font-medium", deltaTone(d.age_delta))}>
        {deltaPhrase(d.age_delta)}
      </p>

      {open && (
        <div className="mt-3 border-t pt-3">
          <p className="text-[12.5px] leading-relaxed text-muted-foreground">
            Estimated from nine routine blood markers plus your age, using the PhenoAge model
            (Levine et al., <em>Aging</em>, 2018, derived on NHANES III). It summarises
            population-level mortality risk associated with these markers — it is{" "}
            <strong className="font-semibold text-foreground">not a diagnosis</strong> and not a
            measure of how long you will live. Discuss anything that concerns you with a
            clinician.
          </p>
          <p className="mt-3 text-[11px] font-semibold uppercase tracking-[0.1em] text-muted-foreground">
            What moved it
          </p>
          <ul className="mt-1.5 flex flex-col gap-1.5">
            {d.contributors
              .slice()
              .sort((a, b) => Math.abs(b.effect_years) - Math.abs(a.effect_years))
              .map((c) => (
                <li key={c.key} className="flex items-baseline justify-between gap-3 text-[12.5px]">
                  <span className="min-w-0 truncate">
                    <span className="font-medium">{c.label}</span>{" "}
                    <span className="text-muted-foreground">
                      {tidyNumber(c.value)} {c.unit}
                    </span>
                  </span>
                  <span
                    className={cn(
                      "shrink-0 tabular-nums",
                      c.direction === "older"
                        ? "text-ochre"
                        : c.direction === "younger"
                          ? "text-sage"
                          : "text-muted-foreground",
                    )}
                  >
                    {c.effect_years > 0 ? "+" : ""}
                    {Math.round(c.effect_years * 10) / 10}y
                  </span>
                </li>
              ))}
          </ul>
          <p className="mt-2.5 text-[11.5px] leading-relaxed text-muted-foreground">
            Each figure is that marker's own effect, measured by swapping it alone for a healthy
            reference value. The model is non-linear, so they don't add up to the total.
          </p>
        </div>
      )}
    </SectionCard>
  );
}
