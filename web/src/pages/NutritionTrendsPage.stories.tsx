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
 * hydration — populates every section: the labelled trend chart, the window averages, the
 * two-figure consistency read, and the hydration history.
 */
export const Default: Story = {
  decorators: trendsApp((qc) =>
    seedTrends(
      qc,
      [0, 1, 2, 3, 4].map((d) =>
        dayOfFood(d, { calories: 1980, protein_g: 118, carbs_g: 245, fat_g: 66 }),
      ),
      [0, 1, 2, 3].map((d) => waterLog(d, 2100)),
      goalWithTargets,
    ),
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // Consistency is TWO figures, never collapsed into one ratio.
    await expect(
      await canvas.findByText("Logged 5 of 7 days · 5 within calorie target"),
    ).toBeVisible();
    // Window average.
    await expect(canvas.getByText("1,980 kcal")).toBeVisible();
    // The trend chart's text alternative (MeasurementChart's role="img" aria-label) — the
    // labelled chart this page exists to replace the hand-rolled NutrientTrend with.
    await expect(canvas.getByRole("img", { name: /calories/i })).toBeVisible();
    // Hydration history over the same window.
    await expect(canvas.getByText(/last 7 days/i)).toBeVisible();

    // Switching to a secondary nutrient via the "Other nutrient" Select (not the 4-macro
    // Segmented) must move the chart AND clear the Segmented's stale "Calories" selection —
    // the two controls share one `metric` state and must never both look active at once.
    await userEvent.selectOptions(
      canvas.getByRole("combobox", { name: /other nutrient/i }),
      "Sodium",
    );
    await expect(await canvas.findByText("Sodium per day")).toBeVisible();
    await expect(canvas.getByRole("img", { name: /sodium/i })).toBeVisible();
    await expect(canvas.getByRole("tab", { name: "Calories" })).toHaveAttribute(
      "aria-selected",
      "false",
    );
  },
};

/**
 * Nothing logged in the window at all — the chart falls back to a blurred preview, the
 * averages read "—", consistency reads 0 of 7, and the hydration section stays hidden
 * (nothing to plot).
 */
export const Empty: Story = {
  decorators: trendsApp((qc) => seedTrends(qc, [], [], goalWithTargets)),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/nothing logged yet/i)).toBeVisible();
    await expect(canvas.getByText("Logged 0 of 7 days · 0 within calorie target")).toBeVisible();
    await expect(canvas.queryByText(/last 7 days/i)).not.toBeInTheDocument();
  },
};
