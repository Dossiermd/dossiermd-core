import { type ReactNode, useId, useMemo, useState } from "react";
import {
  ageBand,
  type IntakeEvidence,
  NUTRIENT_COPY,
  NUTRIENT_LABELS,
  NUTRIENT_UPPER_LIMITS,
  type NutrientUpperLimitReference,
  type ReferenceContext,
  type UpperLimitAssessment,
  upperLimitAssessments,
  UPPER_LIMIT_VERSION,
} from "@/lib/nutrition";
import type { Nutrients } from "@/lib/types";

export type UpperLimitMap = Partial<Record<keyof Nutrients, UpperLimitAssessment>>;
/** One civil day's food evidence, assessed as of that day (food-only report/hub/viewer days). */
export type AssessedDay = { day: string; evidence: IntakeEvidence };
export type DayLimits = { day: string; limits: UpperLimitMap };

/**
 * The one owner of the reference upper-limit comparison. It holds the transient
 * population choice — "Not assessed for this person" by default, or an explicit general-adult
 * comparison when the age is unambiguously adult — and hands the resulting assessment maps to
 * its children, so nutrient rows and "Where to find it" read the SAME map. Mount it with
 * `key={identityKey}` so an account, family or person change resets the choice. The choice is
 * never stored, cached or sent. Twins: Android `NutrientAssessment` (ui/NutrientsCard.kt), iOS
 * `NutrientAssessment` (Screens/NutrientsCard.swift).
 */
export function NutrientAssessment({
  identityKey,
  evidence,
  context,
  scope,
  referenceDataset = NUTRIENT_UPPER_LIMITS,
  days = [],
  children,
}: {
  identityKey: string;
  evidence: IntakeEvidence;
  context: ReferenceContext;
  scope: "recorded" | "food_only";
  referenceDataset?: readonly NutrientUpperLimitReference[];
  /** Food-only outputs: each original day total, assessed as of its own day with the SAME
   *  population choice — never a window mean. */
  days?: readonly AssessedDay[];
  children: (upperLimits: UpperLimitMap, planned: UpperLimitMap, dayLimits: DayLimits[]) => ReactNode;
}) {
  const [adult, setAdult] = useState(false);
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const adultAllowed = ageBand(context) != null;
  const compared = adult && adultAllowed;
  const effective = useMemo<ReferenceContext>(
    () => ({ ...context, population: compared ? "general_adult" : context.population }),
    [context, compared],
  );
  const upperLimits = useMemo(
    () => upperLimitAssessments(effective, evidence, scope === "recorded" ? "recorded" : "food_only",
      referenceDataset),
    [effective, evidence, scope, referenceDataset],
  );
  const planned = useMemo(
    () => (scope === "recorded"
      ? upperLimitAssessments(effective, evidence, "planned", referenceDataset)
      : {}),
    [effective, evidence, scope, referenceDataset],
  );
  const dayLimits = useMemo(
    () => days.map(({ day, evidence: dayEvidence }) => ({
      day,
      limits: upperLimitAssessments({ ...effective, as_of: day }, dayEvidence,
        scope === "recorded" ? "recorded" : "food_only", referenceDataset),
    })),
    [days, effective, scope, referenceDataset],
  );

  return (
    <div className="space-y-4" data-identity={identityKey}>
      <div className="rounded-lg border border-border p-3 text-xs">
        <button
          type="button"
          className="font-semibold underline-offset-2 hover:underline"
          aria-expanded={open}
          aria-controls={panelId}
          onClick={() => setOpen((v) => !v)}
        >
          {NUTRIENT_COPY.referenceTitle}
        </button>
        <p className="mt-1 text-muted-foreground">
          {compared ? NUTRIENT_COPY.adultCompared : NUTRIENT_COPY.personUnknown}
        </p>
        {open && (
          <div id={panelId} className="mt-2 space-y-2">
            <fieldset className="space-y-1">
              <legend className="sr-only">{NUTRIENT_COPY.referenceTitle}</legend>
              <label className="flex items-center gap-2">
                <input
                  type="radio"
                  name={`${panelId}-population`}
                  checked={!compared}
                  onChange={() => setAdult(false)}
                />
                {NUTRIENT_COPY.notAssessedChoice}
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="radio"
                  name={`${panelId}-population`}
                  checked={compared}
                  disabled={!adultAllowed}
                  onChange={() => setAdult(true)}
                />
                {NUTRIENT_COPY.adultChoice}
              </label>
              {!adultAllowed && (
                <p className="text-muted-foreground">{NUTRIENT_COPY.adultUnavailable}</p>
              )}
            </fieldset>
            <p className="text-muted-foreground">
              NIH/FNB · {referenceDataset[0]?.version ?? UPPER_LIMIT_VERSION}
            </p>
            <ul className="space-y-0.5 text-muted-foreground">
              {referenceDataset.map((r) => (
                <li key={`${r.key}-${r.min_age}`}>
                  {NUTRIENT_LABELS[r.key]}:{" "}
                  {r.amount != null ? `${r.amount} ${r.unit}` : "no number"}, ages{" "}
                  {r.max_age == null ? `${r.min_age}+` : `${r.min_age}–${r.max_age}`},{" "}
                  {r.form ?? (r.scope === "supplements" ? "supplements only" : "all sources")} —{" "}
                  <a className="underline" href={r.source_url} target="_blank" rel="noreferrer">
                    {r.source_url}
                  </a>
                </li>
              ))}
            </ul>
            <p className="text-muted-foreground">{NUTRIENT_COPY.unlinked}</p>
          </div>
        )}
      </div>
      {children(upperLimits, planned, dayLimits)}
    </div>
  );
}
