import type { QueryClient } from "@tanstack/react-query";
import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { emptyNutrients } from "@/lib/nutrition";
import { measurementFetchBounds } from "@/lib/timeRange";
import type { FoodEntry, Measurement, NutritionGoal } from "@/lib/types";
import { addDaysIso, effectiveTimeZone, today } from "@/lib/utils";
import { NutritionTrendsPage } from "./NutritionTrendsPage";
import { completeHistoryOf } from "@/lib/historyPage";

// NutritionTrendsPage → useMemberRoute → useActiveMember(), which THROWS without an
// ActiveMemberProvider (not part of withApp). See NutritionPage.stories.tsx for the same setup.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

const trendsApp = (seed: (qc: QueryClient) => void): Decorator[] => [
  withActiveMember,
  withApp(seed),
];

// The page's default window is 7 days ending today (windowStart = today − 6). Key every
// fixture exactly as the page's useQuery calls do (its `addDays` from lib/workouts and
// `addDaysIso` here both shift the calendar date field directly, so they agree byte-for-byte).
const windowStart = () => addDaysIso(today(), -6);

/** One whole day of food as a single diary entry, `daysAgo` 0..6 landing inside the window. */
const dayOfFood = (
  daysAgo: number,
  n: Partial<FoodEntry["nutrients"]>,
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

const waterLog = (daysAgo: number, ml: number): Measurement => ({
  id: `water_d${daysAgo}`,
  member_id: "mem_self",
  metric_type: "other",
  custom_metric: "hydration",
  measured_at: `${addDaysIso(today(), -daysAgo)}T12:00:00Z`,
  value: ml,
  value2: null,
  unit: "ml",
  notes: null,
  source: "manual",
  // Hydration is a custom ml series: the API classifies it without a canonical numeric lane.
  canonical_value: null,
  canonical_value2: null,
  canonical_unit: null,
  canonical_status: "custom",
  canonical_version: 1,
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

const seedTrends = (
  qc: QueryClient,
  entries: FoodEntry[],
  readings: Measurement[],
  goal: NutritionGoal,
) => {
  const day = today();
  const waterWindow = measurementFetchBounds(
    { preset: "custom", start: windowStart(), end: day },
    effectiveTimeZone(),
  );
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["nutrition-goal", "fam_demo", "mem_self"], goal);
  qc.setQueryData(["nutrition", "fam_demo", "mem_self", windowStart(), day], completeHistoryOf(entries));
  qc.setQueryData(
    ["measurements", "fam_demo", "mem_self", "water", waterWindow.start, waterWindow.end, waterWindow.tz],
    readings,
  );
};

const meta = {
  title: "Pages/NutritionTrends",
  component: NutritionTrendsPage,
  parameters: pageParameters,
} satisfies Meta<typeof NutritionTrendsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

/**
 * Five of the seven days logged, each landing on the 2,000 kcal target, plus four days of
 * hydration: a row per nutrient with the calorie chart open, the two-figure consistency read,
 * and water per day.
 */
export const Default: Story = {
  decorators: trendsApp((qc) =>
    seedTrends(
      qc,
      [0, 1, 2, 3, 4].map((d) =>
        dayOfFood(d, { calories: 1980, protein_g: 118, carbs_g: 245, fat_g: 66, sodium_mg: 1500 }),
      ),
      [0, 1, 2, 3].map((d) => waterLog(d, 2100)),
      goalWithTargets,
    ),
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // Consistency is TWO figures, never collapsed into one ratio.
    await expect(await canvas.findByText("5 of 7")).toBeVisible();
    await expect(canvas.getByText("5 of 5")).toBeVisible();
    await expect(canvas.getByText("1,980 kcal")).toBeVisible();
    await expect(canvas.getByText("2.1 L on average")).toBeVisible();
    await expect(canvas.getByRole("img", { name: /^Calories over time.*1,980 kcal, on target/ })).toBeVisible();

    // One chart at a time: opening a row closes the last one.
    await userEvent.click(canvas.getByRole("button", { name: /^Protein/ }));
    await expect(canvas.getByRole("img", { name: /^Protein over time/ })).toBeVisible();
    await expect(canvas.queryByRole("img", { name: /^Calories over time/ })).not.toBeInTheDocument();

    // Another nutrient is searched for, and gets a row and a chart of its own.
    await userEvent.type(canvas.getByRole("combobox", { name: "Other nutrients" }), "sod");
    await userEvent.click(canvas.getByRole("option", { name: /Sodium/ }));
    await expect(canvas.getByRole("img", { name: /^Sodium over time/ })).toBeVisible();

    // A nutrient no logged food names is not one the person ate none of.
    await userEvent.type(canvas.getByRole("combobox", { name: "Other nutrients" }), "vitamin d");
    await userEvent.click(canvas.getByRole("option", { name: /Vitamin D/ }));
    await expect(canvas.getByText(/None of the food logged in this period/)).toBeVisible();
    await expect(canvas.queryByRole("img", { name: /^Vitamin D over time/ })).not.toBeInTheDocument();
    await userEvent.click(canvas.getByRole("button", { name: /^Calories/ }));
  },
};

/** No food in the period: one card with a way to start, and no nutrient rows or dashes. */
export const Empty: Story = {
  decorators: trendsApp((qc) => seedTrends(qc, [], [waterLog(0, 300)], goalWithTargets)),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("No food logged in these 7 days")).toBeVisible();
    await expect(canvas.getByRole("link", { name: "Log food" })).toBeVisible();
    await expect(canvas.queryByText("days logged")).not.toBeInTheDocument();
    await expect(canvas.getByText("300 ml on average")).toBeVisible();
  },
};
