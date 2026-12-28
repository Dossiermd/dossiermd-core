import type { Meta, StoryObj, Decorator } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import type { Measurement } from "@/lib/types";
import { GrowthPage } from "./GrowthPage";

// GrowthPage resolves the globally-selected person via useMemberRoute → useActiveMember, which
// throws unless an ActiveMemberProvider is present (it is NOT part of withApp). The provider
// depends on the Auth/Unit/Query contexts, so it must render INSIDE them: innermost (first)
// decorator, withApp outermost (last). Growth charts are by AGE, so the page only plots for a
// person with a birth_date in the WHO/CDC range — mem_self is an adult, so we route to the CHILD
// "mem_child" (birth_date 2018-05-10) via routePath. We seed the members list + that child's
// growth measurements: a weight + height pair on each of two clinic days, from which the page
// DERIVES BMI-for-age (the one CDC chart, 24–240mo, in range for an ~8-year-old — the 0–60mo
// weight/height/head charts stay empty). So the BMI-for-age card plots a line and shows its
// "kg/m²" value + axis, which only render when there's data.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

// mem_child's growth readings: weight (kg) + height (cm) on the same day → derived BMI. Fixed
// dates so the ages/percentiles are deterministic regardless of "today": 2025-11-10 → 90mo
// (BMI 16.0), 2026-05-10 → 96mo (BMI 16.2). Both land in the BMI-for-age 24–240mo window.
// Fetched known metrics carry the API's ready canonical lane, even when units already match.
const childGrowth: Measurement[] = [
  { id: "g_w1", member_id: "mem_child", metric_type: "weight", custom_metric: null, measured_at: "2025-11-10T09:00:00Z", value: 25, value2: null, unit: "kg", notes: null, source: "manual", canonical_value: 25, canonical_value2: null, canonical_unit: "kg", canonical_status: "ready", canonical_version: 1 },
  { id: "g_h1", member_id: "mem_child", metric_type: "height", custom_metric: null, measured_at: "2025-11-10T09:00:00Z", value: 125, value2: null, unit: "cm", notes: null, source: "manual", canonical_value: 125, canonical_value2: null, canonical_unit: "cm", canonical_status: "ready", canonical_version: 1 },
  { id: "g_w2", member_id: "mem_child", metric_type: "weight", custom_metric: null, measured_at: "2026-05-10T09:00:00Z", value: 26.5, value2: null, unit: "kg", notes: null, source: "manual", canonical_value: 26.5, canonical_value2: null, canonical_unit: "kg", canonical_status: "ready", canonical_version: 1 },
  { id: "g_h2", member_id: "mem_child", metric_type: "height", custom_metric: null, measured_at: "2026-05-10T09:00:00Z", value: 128, value2: null, unit: "cm", notes: null, source: "manual", canonical_value: 128, canonical_value2: null, canonical_unit: "cm", canonical_status: "ready", canonical_version: 1 },
];

const growthApp = (memberId: string, measurements: Measurement[]) => [
  withActiveMember,
  withApp(
    (qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["measurements", "fam_demo", memberId, "growth"], measurements);
    },
    { route: `/growth/${memberId}`, routePath: "/growth/:memberId" },
  ),
];

const meta = {
  title: "Pages/Growth",
  component: GrowthPage,
  parameters: pageParameters,
} satisfies Meta<typeof GrowthPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  decorators: growthApp("mem_child", childGrowth),
  // The derived BMI-for-age chart plots, so its "kg/m²" value + y-axis label render — text that
  // only appears when the seeded measurements produced an in-range point.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const bmi = await canvas.findAllByText(/kg\/m²/i);
    await expect(bmi.length).toBeGreaterThan(0);
  },
};

/** An adult with no reading from before 20 gets an explanation, not empty charts. */
export const Adult: Story = {
  decorators: growthApp("mem_self", []),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByText(/Growth curves stop at age 20/);
    await expect(canvas.queryByText(/readings in range/i)).toBeNull();
  },
};

export const Interactive: Story = {
  decorators: growthApp("mem_child", childGrowth),
  // Multi-step FILTER interaction (the page has no add-dialog/tabs — just the header controls).
  // The child's default reference sex is female, so the BMI-for-age chart's SVG text alternative
  // reads "…for female…". Switch the "Reference sex" <select> to Boys (male) and the chart
  // re-plots against the male reference bands, flipping its aria-label to "…for male…" — an
  // observable, network-free change (no mutation, no submit).
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The seeded (female) reference is plotted first.
    await canvas.findByRole("img", { name: /for female/i });
    await userEvent.selectOptions(canvas.getByRole("combobox", { name: /reference sex/i }), "male");
    await expect(await canvas.findByRole("img", { name: /for male/i })).toBeVisible();
  },
};
