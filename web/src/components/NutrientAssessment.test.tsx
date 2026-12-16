// One owner, one map. The real NutrientGrid and NutrientSources read the
// map NutrientAssessment derives, so the caution and the source suppression change together.
import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NutrientAssessment } from "@/components/NutrientAssessment";
import { NutrientGrid } from "@/components/NutrientGrid";
import { NutrientSources } from "@/components/NutrientSources";
import { api } from "@/lib/api";
import { emptyNutrients, type IntakeEvidence, NUTRIENT_COPY, type ReferenceContext } from "@/lib/nutrition";
import type { Nutrients } from "@/lib/types";

const evidence: IntakeEvidence = {
  food: {}, recorded_supplements: { vitamin_d_iu: 5000, vitamin_a_ug: 900, vitamin_b12_ug: 960 },
  planned_supplements: {}, unquantified_doses: 0, complete: true, planned_complete: true,
};
const adultAge: ReferenceContext = { as_of: "2026-10-16", birth_date: "1980-01-02", birth_year: null, population: "unknown" };

function mount(context: ReferenceContext = adultAge) {
  vi.spyOn(api, "nutrientSources").mockResolvedValue([]);
  const values = { ...emptyNutrients(), vitamin_d_iu: 5000, vitamin_a_ug: 900, vitamin_b12_ug: 960 };
  const declared = (k: keyof Nutrients) => values[k] > 0;
  const targets = { vitamin_d_iu: 10000, vitamin_a_ug: 900, vitamin_b12_ug: 2.4 };
  render(
    <QueryClientProvider client={new QueryClient()}>
      <NutrientAssessment identityKey="u:f:m" evidence={evidence} context={context} scope="recorded">
        {(upperLimits) => (
          <>
            <NutrientGrid view="list" values={values} targets={targets} declared={declared} upperLimits={upperLimits} />
            <NutrientSources familyId="f" values={values} targets={targets} declared={declared} upperLimits={upperLimits} />
          </>
        )}
      </NutrientAssessment>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("NutrientAssessment", () => {
  it("defaults to not assessed, then cautions and suppresses from the same map", () => {
    mount();
    expect(screen.getByText(NUTRIENT_COPY.personUnknown)).toBeVisible();
    expect(screen.getByRole("button", { name: /Vitamin D.*to go/ })).toBeVisible();
    expect(screen.queryByText(NUTRIENT_COPY.formRequired)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: NUTRIENT_COPY.referenceTitle }));
    expect(screen.getByText(/nih-fnb-adult-ul-2026-10-16-v1/)).toBeVisible();
    expect(screen.getByText(NUTRIENT_COPY.unlinked)).toBeVisible();
    fireEvent.click(screen.getByRole("radio", { name: NUTRIENT_COPY.adultChoice }));

    expect(screen.getByText(NUTRIENT_COPY.adultCompared)).toBeVisible();
    expect(screen.getByText(NUTRIENT_COPY.above)).toBeVisible();
    expect(screen.queryByRole("button", { name: /Vitamin D.*to go/ })).toBeNull();
    expect(screen.getAllByText(NUTRIENT_COPY.formRequired)).toHaveLength(2); // vitamin A + folate
    expect(screen.getByText(NUTRIENT_COPY.b12)).toBeVisible();
    // Micro goal achievement is neutral, never "On target".
    expect(screen.getAllByText(NUTRIENT_COPY.microMet).length).toBeGreaterThan(0);
    expect(screen.queryByText("On target")).toBeNull();
  });

  it("keeps an ambiguous year-only age unassessed", () => {
    mount({ as_of: "2026-10-16", birth_date: null, birth_year: 1975, population: "unknown" });
    fireEvent.click(screen.getByRole("button", { name: NUTRIENT_COPY.referenceTitle }));
    // 1975 → 50 or 51: no band, so no adult comparison.
    expect(screen.getByRole("radio", { name: NUTRIENT_COPY.adultChoice })).toBeDisabled();
  });
});
