/**
 * The archive's frozen nutrient upper-limit reference and the food-only
 * metadata the viewer derives from it.
 *
 * Every archive's manifest (mirrored in boot) carries `nutrient_reference`: the PUBLIC NIH/FNB
 * rows it was written with. The viewer compares only with THOSE rows — an archive with no
 * reference, an unknown version or a malformed row is "unavailable", never silently upgraded to
 * the rows bundled in this build. All arithmetic is the app's own (`nutrientIntake` sums the
 * food unrounded; `upperLimitAssessments` assesses) — there is no viewer copy of either.
 */
import type { FoodNutrientInterpretation } from "@/components/FoodNutrientReference";
import {
  type FoodEvidence,
  MICRONUTRIENT_KEYS,
  type NutrientUpperLimitReference,
  nutrientIntake,
  UPPER_LIMIT_VERSION,
  upperLimitAssessments,
} from "@/lib/nutrition";
import type { BootPayload } from "./contract";

export interface ArchivedReference {
  version: string;
  references: NutrientUpperLimitReference[];
}

const SCOPES = new Set(["all_sources", "supplements", "preformed", "synthetic"]);
const AVAILABILITY = new Set(["established", "not_established", "form_required"]);
const nullableNumber = (v: unknown) => v === null || (typeof v === "number" && Number.isFinite(v));

function validRow(row: unknown, version: string): row is NutrientUpperLimitReference {
  if (!row || typeof row !== "object") return false;
  const r = row as Record<string, unknown>;
  return typeof r.key === "string" && (MICRONUTRIENT_KEYS as string[]).includes(r.key)
    && nullableNumber(r.amount) && typeof r.unit === "string"
    && typeof r.min_age === "number" && Number.isInteger(r.min_age) && nullableNumber(r.max_age)
    && r.population === "general_adult" && r.source === "NIH/FNB" && typeof r.source_url === "string"
    && typeof r.scope === "string" && SCOPES.has(r.scope)
    && (r.form === null || typeof r.form === "string")
    && typeof r.availability === "string" && AVAILABILITY.has(r.availability)
    && r.version === version;
}

/** The archive's reference, or null when it is absent, of a version this viewer cannot read,
 *  or malformed. Null is shown as "unavailable", never replaced by bundled rows. */
export function archivedReference(boot: Pick<BootPayload, "manifest" | "nutrient_reference"> | null | undefined): ArchivedReference | null {
  const raw = (boot?.nutrient_reference ?? boot?.manifest?.nutrient_reference) as
    { version?: unknown; references?: unknown } | undefined | null;
  if (!raw || typeof raw !== "object" || raw.version !== UPPER_LIMIT_VERSION) return null;
  const rows = raw.references;
  if (!Array.isArray(rows) || rows.length === 0 || !rows.every((r) => validRow(r, UPPER_LIMIT_VERSION))) return null;
  return { version: UPPER_LIMIT_VERSION, references: rows as NutrientUpperLimitReference[] };
}

/** One person's food-only metadata, in the server's `FoodNutrientInterpretationOut` shape: each
 *  logged day's unrounded micronutrient food totals, assessed against the archived rows with an
 *  UNKNOWN population (the reader opts into an adult comparison in the UI). Callers pass ONE
 *  person's foods; `complete` is false for a loading, failed or truncated shard. */
export function foodInterpretationFor(
  foods: FoodEvidence[],
  reference: ArchivedReference,
  complete: boolean,
): FoodNutrientInterpretation {
  const dayKeys = [...new Set(foods.map((f) => f.logged_on))].sort();
  // Build each day's evidence first: a row the reducer rejects (a negative or non-finite amount)
  // makes that day — and so the whole view — incomplete, exactly as the live report and the hub
  // guard do. Never a complete total with the bad row silently dropped.
  const evidence = dayKeys.map((day) => ({ day, evidence: nutrientIntake(day, "UTC", foods, [], [], complete) }));
  return {
    basis: "food_only",
    reference_version: reference.version,
    references: reference.references as unknown as FoodNutrientInterpretation["references"],
    complete: complete && evidence.every((d) => d.evidence.complete),
    days: evidence.map(({ day, evidence: dayEvidence }) => {
      const nutrients = Object.fromEntries(
        Object.entries(dayEvidence.food).filter(([key]) => (MICRONUTRIENT_KEYS as string[]).includes(key)),
      ) as Record<string, number>;
      const assessments = upperLimitAssessments(
        { as_of: day, birth_date: null, birth_year: null, population: "unknown" },
        dayEvidence, "food_only", reference.references,
      );
      return { day, nutrients, assessments: assessments as NonNullable<FoodNutrientInterpretation["days"]>[number]["assessments"] };
    }),
  };
}
