import type { QueryClient } from "@tanstack/react-query";
import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoFoodEntries, demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { emptyNutrients } from "@/lib/nutrition";
import type { FoodEntry, NutritionGoal } from "@/lib/types";
import { addDaysIso, today } from "@/lib/utils";
import { NutritionPage } from "./NutritionPage";
import { completeHistoryOf } from "@/lib/historyPage";

// NutritionPage → useMemberRoute → useActiveMember(), which THROWS without an
// ActiveMemberProvider (not part of withApp). Wrap the story in one, nested so it renders
// INSIDE withApp's Auth/Unit/QueryClient contexts (which the provider itself consumes).
// Decorator order: index 0 is innermost, so this sits between withApp's providers and the
// page. Populated: seeding members makes the active person resolve to mem_self, and seeding
// that person's food diary renders the meal cards.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

// Decorators are PER-STORY, not meta-level: the verdict-band stories need different diaries
// and targets, and nesting a second withApp inside a meta-level one would mount a router
// inside a router (React Router throws). This pairs each seed with the ActiveMemberProvider.
const nutritionApp = (seed: (qc: QueryClient) => void): Decorator[] => [
  withActiveMember,
  withApp(seed),
];

// The page-level diary query window is fixed at 8 days (today − 7 … today) — the verdict
// band's 7-day pattern window (ending on the last COMPLETE day) plus the viewed day itself.
// Multi-day analysis beyond that window now lives at /nutrition/trends (seeded in its own
// stories). Key every fixture exactly as the page's useQuery does (the page's local addDays
// == addDaysIso), so it's a cache hit, not a fetch.
const seedDiary = (qc: QueryClient, entries: FoodEntry[]) => {
  const day = today();
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["nutrition", "fam_demo", "mem_self", addDaysIso(day, -7), day], completeHistoryOf(entries));
  // NutrientsCard reads its own single-day key that nothing else seeds — without
  // this the page's Nutrients section renders from a live mock fetch instead of fixtures.
  qc.setQueryData(
    ["nutrition", "fam_demo", "mem_self", "day", day],
    completeHistoryOf(entries.filter((e) => e.logged_on === day)),
  );
};

/** One whole day of food as a single diary entry — the verdict band reads per-day totals, not
 *  individual foods, so a day is one row. `daysAgo` 1..7 lands inside its window. */
const dayOfFood = (
  daysAgo: number,
  n: { calories: number; protein_g: number; carbs_g: number; fat_g: number },
): FoodEntry => ({
  id: `food_d${daysAgo}`,
  member_id: "mem_self",
  logged_on: addDaysIso(today(), -daysAgo),
  meal: "dinner",
  name: "Dinner",
  brand: null,
  quantity: 1,
  serving_unit: "serving",
  nutrients: { ...emptyNutrients(), ...n },
});

const goalWithTargets: NutritionGoal = {
  member_id: "mem_self",
  calorie_target: 2000,
  protein_g: 120,
  carbs_g: 250,
  fat_g: 67,
  water_target_ml: 2000,
  dri_preset: "",
  nutrient_targets: {},
  meals: null,
};
// A lazily-created goal nobody has filled in — the honest "no targets set" state. Seeded (not
// omitted) so the query resolves instead of racing a failing fetch.
const goalWithoutTargets: NutritionGoal = {
  ...goalWithTargets,
  calorie_target: 0,
  protein_g: 0,
  carbs_g: 0,
  fat_g: 0,
};
const seedGoal = (qc: QueryClient, goal: NutritionGoal) =>
  qc.setQueryData(["nutrition-goal", "fam_demo", "mem_self"], goal);

const meta = {
  title: "Pages/Nutrition",
  component: NutritionPage,
  parameters: pageParameters,
} satisfies Meta<typeof NutritionPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  decorators: nutritionApp((qc) => seedDiary(qc, demoFoodEntries)),
  // The seeded breakfast entry surfaces in its meal card.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const oatmeal = await canvas.findAllByText(/oatmeal/i);
    await expect(oatmeal.length).toBeGreaterThan(0);
  },
};

export const Interactive: Story = {
  decorators: nutritionApp((qc) => seedDiary(qc, demoFoodEntries)),
  // Open the header "Add food" dialog — the page's primary log-food flow. The demo
  // unit role is "owner", so the WriteGate'd button renders. The Radix dialog mounts in a
  // PORTAL on document.body (not inside canvasElement), so assert it there. Only OPEN the
  // dialog — never submit it.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // /add food/i uniquely matches the header trigger (per-meal buttons are "Add to …").
    await userEvent.click(await canvas.findByRole("button", { name: /add food/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    // The dialog's own title (accessible name), not the still-present trigger button.
    await expect(within(dialog).getByText(/add food/i)).toBeVisible();
  },
};

/**
 * The verdict band with a real week behind it: five of the seven complete days logged, calories
 * landing on target but protein consistently ~65% of the 120 g goal — so the band leads with the
 * protein finding rather than the (unremarkable) calorie one. Also the common no-tracker state,
 * where the balance footer shows intake alone plus the pointer at where "expended" comes from.
 */
export const WeeklyPattern: Story = {
  decorators: nutritionApp((qc) => {
    seedDiary(qc, [
      ...demoFoodEntries,
      ...[1, 2, 3, 4, 5].map((d) =>
        dayOfFood(d, { calories: 1980, protein_g: 78, carbs_g: 250, fat_g: 70 }),
      ),
    ]);
    seedGoal(qc, goalWithTargets);
  }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The finding is a SENTENCE in the band's h2 — colour never carries it.
    const verdict = await canvas.findByRole("heading", { level: 2, name: /protein's running short/i });
    await expect(verdict).toBeVisible();
    await expect(verdict).toHaveTextContent("78 g");
    await expect(verdict).toHaveTextContent("120 g");
    // …scoped INSIDE the band to the window it's true over, so nobody reads it as a verdict
    // on today. (Scoped to the region: "Last 7 days" is also the water history's label.)
    const band = canvas.getByRole("region", { name: /protein's running short/i });
    await expect(within(band).getByText(/last 7 days/i)).toBeVisible();
    // No calories_burned synced → a pointer, not two em-dashes.
    await expect(canvas.getByRole("link", { name: /connect a tracker/i })).toBeVisible();
  },
};

/**
 * Sparse diary: two logged days in the window, none on the day being viewed. Under the
 * three-day floor there is no pattern to state, so the band stays neutral and says exactly
 * that instead of calling two dinners a trend.
 */
export const SparseDiary: Story = {
  decorators: nutritionApp((qc) => {
    seedDiary(qc, [2, 3].map((d) => dayOfFood(d, { calories: 1900, protein_g: 110, carbs_g: 240, fat_g: 65 })));
    seedGoal(qc, goalWithTargets);
  }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("heading", { level: 2, name: /not enough for a pattern yet/i }),
    ).toBeVisible();
    await expect(canvas.getByText(/gives a daily average worth reading/i)).toBeVisible();
  },
};

/**
 * Enough days logged, but no targets have been set — there is nothing to compare against, so
 * the band reports the average and stays neutral rather than inventing a judgement against a
 * default nobody chose.
 */
export const NoTargets: Story = {
  decorators: nutritionApp((qc) => {
    seedDiary(
      qc,
      [1, 2, 3, 4].map((d) =>
        dayOfFood(d, { calories: 1900, protein_g: 95, carbs_g: 230, fat_g: 68 }),
      ),
    );
    seedGoal(qc, goalWithoutTargets);
  }),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("heading", { level: 2, name: /no calorie target set/i }),
    ).toBeVisible();
  },
};
