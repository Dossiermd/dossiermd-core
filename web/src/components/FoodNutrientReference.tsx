import { NutrientAssessment, type AssessedDay } from "@/components/NutrientAssessment";
import {
  formatNutrientValue,
  type IntakeEvidence,
  NUTRIENT_COPY,
  NUTRIENT_LABELS,
  NUTRIENT_UNITS,
  type NutrientUpperLimitReference,
  type ReferenceContext,
  upperLimitMessage,
} from "@/lib/nutrition";
import type { Schemas } from "@/lib/schema";
import type { Nutrients } from "@/lib/types";
import { formatDate } from "@/lib/utils";

export type FoodNutrientInterpretation = Schemas["FoodNutrientInterpretationOut"];

/**
 * The food-only scope of report and hub nutrition: these outputs show
 * recorded FOOD only, never supplement intake, and say so. When the payload carries the
 * server's food metadata, the canonical `NutrientAssessment` owner lets the reader make the
 * explicitly labelled local general-adult comparison of each ORIGINAL day total (never a window
 * mean), using the payload's own reference rows. An old payload without metadata shows only the
 * scope sentences — no limit verdict is invented. Twins: Android/iOS report + hub renderers.
 */
export function FoodNutrientReference({
  identityKey,
  meta,
  subject,
}: {
  identityKey: string;
  meta?: FoodNutrientInterpretation | null;
  /** Age only: a report's profile birth_year, a hub tile's subject. Absent = unknown. */
  subject?: { birth_date?: string | null; birth_year?: number | null } | null;
}) {
  const scope = (
    <div className="space-y-0.5 text-xs text-muted-foreground">
      <p className="font-semibold">{NUTRIENT_COPY.foodOnlyScope}</p>
      <p>{NUTRIENT_COPY.supplementsExcluded}</p>
    </div>
  );
  const metaDays = meta?.days ?? [];
  if (!meta || metaDays.length === 0) return scope;
  const evidenceOf = (nutrients: Record<string, number>): IntakeEvidence => ({
    food: nutrients as Partial<Record<keyof Nutrients, number>>,
    recorded_supplements: {},
    planned_supplements: {},
    unquantified_doses: 0,
    complete: meta.complete !== false,
    planned_complete: meta.complete !== false,
  });
  const days: AssessedDay[] = metaDays.map((d) => ({ day: d.day, evidence: evidenceOf(d.nutrients ?? {}) }));
  const newest = days[days.length - 1];
  const context: ReferenceContext = {
    as_of: newest.day,
    birth_date: subject?.birth_date ?? null,
    birth_year: subject?.birth_year ?? null,
    population: "unknown",
  };
  const references = (meta.references ?? []) as unknown as NutrientUpperLimitReference[];
  return (
    <div className="space-y-2">
      {scope}
      <NutrientAssessment key={identityKey} identityKey={identityKey} evidence={newest.evidence}
        context={context} scope="food_only" referenceDataset={references} days={days}>
        {(_latest, _planned, dayLimits) => {
          const exceptions = dayLimits.flatMap(({ day, limits }) =>
            (Object.entries(limits) as [keyof Nutrients, (typeof limits)[keyof Nutrients]][])
              .filter(([, a]) => a?.status === "above")
              .map(([key, a]) => ({ day, key, amount: a!.amount, message: upperLimitMessage(a) })));
          // Form / no-reference / supplement-scope notes are per nutrient, not per day: once each.
          const notes = new Map<keyof Nutrients, string>();
          for (const { limits } of dayLimits) {
            for (const [key, a] of Object.entries(limits) as [keyof Nutrients, (typeof limits)[keyof Nutrients]][]) {
              const text = a && a.status !== "above" && a.status !== "within" ? upperLimitMessage(a) : null;
              if (text && !notes.has(key) && metaDays.some((d) => (d.nutrients?.[key] ?? 0) > 0)) notes.set(key, text);
            }
          }
          return (
            <div className="space-y-1 text-xs">
              {exceptions.map((e) => (
                <p key={`${e.day}-${e.key}`} className="font-semibold text-amber-800 dark:text-amber-300">
                  {formatDate(e.day)} · {NUTRIENT_LABELS[e.key]} {formatNutrientValue(e.amount ?? 0)}{" "}
                  {NUTRIENT_UNITS[e.key]} — {e.message}
                </p>
              ))}
              {[...notes].map(([key, text]) => (
                <p key={key} className="text-muted-foreground">{NUTRIENT_LABELS[key]}: {text}</p>
              ))}
            </div>
          );
        }}
      </NutrientAssessment>
    </div>
  );
}
