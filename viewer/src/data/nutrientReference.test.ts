// The viewer compares food only with the reference FROZEN in the
// archive; a missing, unknown-version or malformed reference is unavailable, never upgraded to
// this build's bundled rows. Day totals are the original, unrounded food sums.
import { describe, expect, it } from "vitest";
import vectors from "../../../tests/fixtures/nutrient_interpretation.json";
import { nutrientUpperLimit, type ReferenceContext, UPPER_LIMIT_VERSION } from "@/lib/nutrition";
import { archivedReference, foodInterpretationFor } from "./nutrientReference";

const frozen = { version: vectors.version, references: vectors.references };
const boot = (nutrient_reference: unknown) => ({ manifest: { nutrient_reference } } as never);
const food = (day: string, nutrients: Record<string, number>) => ({ member_id: "m", logged_on: day, nutrients });

describe("archivedReference", () => {
  it("reads the frozen rows from the manifest or the boot mirror", () => {
    expect(archivedReference(boot(frozen))?.references).toEqual(vectors.references);
    expect(archivedReference({ nutrient_reference: frozen } as never)?.version).toBe(UPPER_LIMIT_VERSION);
  });

  it.each([
    ["missing", undefined],
    ["unknown version", { ...frozen, version: "nih-fnb-adult-ul-2099-01-01-v9" }],
    ["no rows", { ...frozen, references: [] }],
    ["a row of another version", { ...frozen, references: [{ ...vectors.references[0], version: "other" }] }],
    ["a malformed row", { ...frozen, references: [{ ...vectors.references[0], amount: "4000" }] }],
  ])("is unavailable for %s, never the bundled rows", (_name, raw) => {
    expect(archivedReference(boot(raw))).toBeNull();
  });
});

describe("foodInterpretationFor", () => {
  const ref = archivedReference(boot(frozen))!;

  it("keeps each original day total unrounded and unknown-population", () => {
    const meta = foodInterpretationFor(
      [food("2026-10-15", { vitamin_d_iu: 4000 }), food("2026-10-16", { vitamin_d_iu: 2500.05, iron_mg: 0.1 }),
        food("2026-10-16", { vitamin_d_iu: 2500.05, iron_mg: 0.2, calories: 900 })],
      ref, true,
    );
    expect(meta.days!.map((d) => d.day)).toEqual(["2026-10-15", "2026-10-16"]);
    expect(meta.days![1].nutrients).toEqual({ vitamin_d_iu: 5000.1, iron_mg: 0.30000000000000004 });
    expect(meta.days![1].assessments!.vitamin_d_iu!.reason).toBe("person_unknown");
    // An explicit adult comparison of the day vector: 5000.1 above, the exact 4000 not.
    const adult = (day: string): ReferenceContext =>
      ({ as_of: day, birth_date: "1980-01-02", birth_year: null, population: "general_adult" });
    const assess = (i: number) => nutrientUpperLimit("vitamin_d_iu", adult(meta.days![i].day), {
      food: meta.days![i].nutrients!, recorded_supplements: {}, planned_supplements: {},
      unquantified_doses: 0, complete: true, planned_complete: true }, "food_only", ref.references);
    expect(assess(1).status).toBe("above");
    expect(assess(0).status).toBe("within");
  });

  it("keeps a negative row out of the total and marks the view incomplete, like the live report and hub", () => {
    const meta = foodInterpretationFor(
      [food("2026-10-16", { vitamin_c_mg: 2100 }), food("2026-10-16", { vitamin_c_mg: -200 })], ref, true,
    );
    expect(meta.complete).toBe(false);
    expect(meta.days![0].nutrients).toEqual({ vitamin_c_mg: 2100 });
  });

  it("gives B12, vitamin A/folate and food-only magnesium their non-verdict states under an adult comparison", () => {
    const meta = foodInterpretationFor(
      [food("2026-10-16", { vitamin_b12_ug: 960, vitamin_a_ug: 9000, folate_ug: 9000, magnesium_mg: 1000 })], ref, true,
    );
    const day = meta.days![0];
    const adult: ReferenceContext = { as_of: day.day, birth_date: "1980-01-02", birth_year: null, population: "general_adult" };
    const evidence = { food: day.nutrients!, recorded_supplements: {}, planned_supplements: {},
      unquantified_doses: 0, complete: true, planned_complete: true };
    const assess = (key: "vitamin_b12_ug" | "vitamin_a_ug" | "folate_ug" | "magnesium_mg") =>
      nutrientUpperLimit(key, adult, evidence, "food_only", ref.references);
    expect(assess("vitamin_b12_ug")).toMatchObject({ status: "not_established", reason: "no_reference" });
    expect(assess("vitamin_a_ug")).toMatchObject({ status: "not_assessable", reason: "form_unknown" });
    expect(assess("folate_ug")).toMatchObject({ status: "not_assessable", reason: "form_unknown" });
    expect(assess("magnesium_mg")).toMatchObject({ status: "not_assessable", reason: "source_scope_missing" });
  });

  it("marks a partial or failed diary incomplete, never a complete zero", () => {
    const meta = foodInterpretationFor([food("2026-10-16", { vitamin_d_iu: 1000 })], ref, false);
    expect(meta.complete).toBe(false);
  });
});
