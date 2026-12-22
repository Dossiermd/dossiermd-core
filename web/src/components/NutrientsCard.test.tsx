// The canonical Nutrients card keeps food, recorded doses and planned
// doses apart, and the upper-limit comparison is owned once (NutrientAssessment) for both the
// rows and "Where to find it". Real card, real helpers; only the existing api read methods are
// mocked. Twins: Android NutrientInterpretationUiTest, iOS NutrientInterpretationUiTests.
import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { NutrientsCard } from "@/components/NutrientsCard";
import { api } from "@/lib/api";
import { NUTRIENT_COPY } from "@/lib/nutrition";
import type { FoodEntry, Member, NutritionGoal, Supplement, SupplementIntake } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { historyPageOf } from "@/lib/historyPage";

const DAY = "2026-10-16";
const LONDON = "Europe/London";
const self = { ...demoMembers.find((m) => m.is_self)!, birth_date: "1980-01-02", birth_year: 1980 } as Member;

function food(d: number): FoodEntry {
  return {
    id: "food_1", member_id: self.id, logged_on: DAY, meal: "breakfast", name: "Fortified milk",
    nutrients: { vitamin_d_iu: d },
  } as unknown as FoodEntry;
}

function schedule(pattern: "weekdays" | "as_needed") {
  return {
    pattern, every: 1, weekdays: pattern === "weekdays" ? [4] : [], month_day: null, cycle_on: null,
    cycle_off: null, anchor_date: DAY, slots: pattern === "weekdays" ? [{ time: "08:00", label: null }] : [],
    remind: false, tz: LONDON,
  };
}

function supplement(id: string, pattern: "weekdays" | "as_needed", d: number, over: Partial<Supplement> = {}): Supplement {
  return {
    id, member_id: self.id, active: true, frequency: pattern === "weekdays" ? "weekly" : "as_needed",
    schedule: schedule(pattern), started_on: DAY, ended_on: null,
    spans: [{ started_on: DAY, ended_on: null }], name: "Vitamin D3", dose: 1, dose_unit: "tablet",
    nutrients: { vitamin_d_iu: d }, exclude_from_processing: false, reminder_times: [],
    ...over,
  } as unknown as Supplement;
}

function intake(supplementId: string): SupplementIntake {
  return {
    id: `in_${supplementId}`, supplement_id: supplementId, member_id: self.id, taken_on: DAY,
    taken_at: "2026-10-16T08:05:00Z", source: "manual", dose: null,
  };
}

function goal(d: number | null): NutritionGoal {
  return {
    member_id: self.id, water_target_ml: 2000, calorie_target: 2000, protein_g: 50, carbs_g: 275,
    fat_g: 78, nutrient_targets: d == null ? {} : { vitamin_d_iu: d }, dri_preset: "us",
  } as NutritionGoal;
}

function serve(data: {
  foods?: FoodEntry[];
  supplements?: Supplement[] | Error;
  intakes?: SupplementIntake[] | Error;
  goal?: NutritionGoal | null;
}) {
  const calls = {
    foods: vi.spyOn(api, "listFoodEntries").mockResolvedValue(historyPageOf(data.foods ?? [])),
    supplements: vi.spyOn(api, "listSupplements").mockImplementation(async () => {
      if (data.supplements instanceof Error) throw data.supplements;
      return data.supplements ?? [];
    }),
    intakes: vi.spyOn(api, "listSupplementIntakes").mockImplementation(async () => {
      if (data.intakes instanceof Error) throw data.intakes;
      return data.intakes ?? [];
    }),
    goal: vi.spyOn(api, "getNutritionGoal").mockResolvedValue((data.goal ?? null) as NutritionGoal),
    sources: vi.spyOn(api, "nutrientSources").mockResolvedValue([{ name: "Salmon", per_100g: 600 }] as never),
  };
  return calls;
}

function mount(member: Member = self, view: "cards" | "list" = "cards") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  const tree = (m: Member) => (
    <QueryClientProvider client={qc}>
      <AuthContext.Provider
        value={{
          user: demoMe, loading: false, sessionUnverified: false, login: async () => null,
          completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {},
          refreshUser: async () => {},
        }}
      >
        <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
          <NutrientsCard familyId="fam_demo" member={m} day={DAY} zone={LONDON} units="metric" view={view} />
        </UnitContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>
  );
  const utils = render(tree(member));
  return { qc, rerender: (m: Member) => utils.rerender(tree(m)) };
}

function chooseAdult() {
  fireEvent.click(screen.getByRole("button", { name: NUTRIENT_COPY.referenceTitle }));
  fireEvent.click(screen.getByRole("radio", { name: NUTRIENT_COPY.adultChoice }));
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("NutrientsCard — recorded vs planned", () => {
  it("keeps a planned weekly dose out of recorded intake and reads one account day", async () => {
    const calls = serve({ foods: [food(1000)], supplements: [supplement("s_weekly", "weekdays", 4000)] });
    mount();
    await waitFor(() => expect(screen.getByRole("heading", { name: "Recorded intake" })).toBeVisible());
    expect(screen.getByText("Upper limit not assessed for this person")).toBeVisible();
    expect(screen.getByText("Planned supplements — not recorded as taken")).toBeVisible();
    expect(screen.queryByText("Estimated from recorded doses and current label")).toBeNull();
    expect(screen.queryByText(/Above the reference upper limit —/)).toBeNull();
    expect(calls.supplements).toHaveBeenCalledWith("fam_demo", { member_id: "mem_self", include_inactive: true });
    expect(calls.intakes).toHaveBeenCalledWith("fam_demo", {
      member_id: "mem_self", start: "2026-10-16", end: "2026-10-16", day_timezone: "Europe/London",
    });

    chooseAdult();
    fireEvent.click(screen.getByRole("button", { name: NUTRIENT_COPY.planned }));
    // Only the hypothetical food + planned 5000 cautions; recorded food 1000 does not.
    expect(screen.getByText(NUTRIENT_COPY.plannedAbove)).toBeVisible();
    expect(screen.queryByText(NUTRIENT_COPY.above)).toBeNull();
  });

  it("cautions on a recorded dose, whatever the personal goal, and keeps micro goals neutral", async () => {
    serve({
      foods: [food(1000)],
      supplements: [supplement("s_weekly", "weekdays", 4000)],
      intakes: [intake("s_weekly")],
      goal: goal(10000),
    });
    mount();
    await screen.findByText(NUTRIENT_COPY.recordedEstimate);
    expect(screen.queryByText(NUTRIENT_COPY.above)).toBeNull(); // unknown population: no verdict
    chooseAdult();
    expect(screen.getByText(NUTRIENT_COPY.above)).toBeVisible();
    // A/folate need the label's form; B12 is neutral; nothing is a green success.
    expect(screen.queryByText("On target")).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: NUTRIENT_COPY.notAssessedChoice }));
    expect(screen.queryByText(NUTRIENT_COPY.above)).toBeNull();
  });

  it("states incomplete evidence instead of a complete zero when the intake read fails", async () => {
    serve({ foods: [food(1000)], supplements: [supplement("s_weekly", "weekdays", 4000)], intakes: new Error("offline") });
    mount();
    await screen.findByText(NUTRIENT_COPY.incompleteRead);
    chooseAdult();
    expect(screen.queryByText(/Recorded amount at or below/)).toBeNull();
  });

  it("drops another person's private item and its doses before summing", async () => {
    const other = { ...self, id: "mem_partner", is_self: false } as Member;
    serve({
      supplements: [supplement("s_private", "as_needed", 90000, { member_id: "mem_partner", exclude_from_processing: true })],
      intakes: [{ ...intake("s_private"), member_id: "mem_partner" }],
    });
    mount(other);
    await screen.findByText("Nothing logged for this day");
    expect(screen.queryByText(NUTRIENT_COPY.recordedEstimate)).toBeNull();
    expect(screen.queryByText(NUTRIENT_COPY.incompleteDoses)).toBeNull();
  });

  it("never reveals a private dose when the regimen read failed or does not know the item", async () => {
    const other = { ...self, id: "mem_partner", is_self: false } as Member;
    serve({
      foods: [{ ...food(1000), member_id: "mem_partner" }],
      supplements: new Error("offline"),
      intakes: [{ ...intake("s_private"), member_id: "mem_partner" }],
    });
    mount(other);
    await screen.findByText(NUTRIENT_COPY.incompleteRead);
    expect(screen.queryByText(NUTRIENT_COPY.incompleteDoses)).toBeNull();
    expect(screen.queryByText(NUTRIENT_COPY.recordedEstimate)).toBeNull();
  });

  it("treats an intake for an item the regimen read does not know as incomplete, not unquantified", async () => {
    serve({
      foods: [food(1000)],
      supplements: [supplement("s_weekly", "weekdays", 4000)],
      intakes: [intake("s_new_private")],
    });
    mount();
    await screen.findByRole("heading", { name: "Recorded intake" });
    expect(screen.queryByText(NUTRIENT_COPY.incompleteDoses)).toBeNull();
    chooseAdult();
    expect(screen.queryByText(/Recorded amount at or below/)).toBeNull();
  });

  it("refuses the adult comparison for a child or an unknown age", async () => {
    serve({ foods: [food(1000)] });
    mount({ ...self, birth_date: "2015-01-02", birth_year: 2015 } as Member);
    await screen.findByRole("heading", { name: "Recorded intake" });
    fireEvent.click(screen.getByRole("button", { name: NUTRIENT_COPY.referenceTitle }));
    expect(screen.getByRole("radio", { name: NUTRIENT_COPY.adultChoice })).toBeDisabled();
    expect(screen.getByText(NUTRIENT_COPY.adultUnavailable)).toBeVisible();
  });
});

describe("adultComparisonSuppressesSourceEncouragement", () => {
  for (const view of ["cards", "list"] as const) {
    it(`retires the D source chip and its foods together (${view})`, async () => {
      serve({ supplements: [supplement("s_prn", "as_needed", 5000)], intakes: [intake("s_prn")], goal: goal(10000) });
      const { qc, rerender } = mount(self, view);
      const source = await screen.findByRole("button", { name: /Vitamin D.*to go/ });
      fireEvent.click(source);
      await waitFor(() => expect(screen.getByText(/Foods commonly high in vitamin d/i)).toBeVisible());
      chooseAdult();
      await waitFor(() => expect(screen.getByText(/Above the reference upper limit —/)).toBeVisible());
      expect(screen.queryByRole("button", { name: /Vitamin D.*to go/ })).toBeNull();
      expect(screen.queryByText(/Foods commonly high in vitamin d/i)).toBeNull();
      expect(screen.queryByText(/You're low on/)).toBeNull();

      // Food scope still shows the combined recorded caution, and a higher goal cannot revive it.
      fireEvent.click(screen.getByRole("tab", { name: "Food" }));
      expect(screen.getByText(/Above the reference upper limit —/)).toBeVisible();
      qc.setQueryData(["nutrition-goal", "fam_demo", "mem_self"], goal(20000));
      fireEvent.click(screen.getByRole("tab", { name: "Combined" }));
      await waitFor(() => expect(screen.getByText(/Above the reference upper limit —/)).toBeVisible());
      expect(screen.queryByRole("button", { name: /Vitamin D.*to go/ })).toBeNull();

      // A person switch resets the comparison and retires the old map.
      rerender({ ...self, id: "mem_twin" } as Member);
      await waitFor(() => expect(screen.getByText(NUTRIENT_COPY.personUnknown)).toBeVisible());
      expect(screen.queryByText(/Above the reference upper limit —/)).toBeNull();
    });
  }
});

// Saving targets replaces the whole record, so the editor never opens on an unread goal.
// Twins: Android FailedReadSectionsTest ↔ iOS FailedReadEmptyStateTests.
it("keeps Targets shut after a failed goal read, then opens on the saved goal", async () => {
  const calls = serve({ foods: [food(400)] });
  calls.goal.mockRejectedValueOnce(new Error("offline"));
  mount();
  expect(await screen.findByText("Couldn't load your targets. The defaults are shown.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Targets" })).toBeDisabled();
  calls.goal.mockResolvedValue({ ...goal(5000)!, dri_preset: "eu" } as NutritionGoal);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Targets" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Targets" }));
  expect(await screen.findByLabelText("Vitamin D target")).toHaveValue("5000");
});
