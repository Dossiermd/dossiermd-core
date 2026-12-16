import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { scopeFor, summaryCase } from "@/test/measurementSummaryFixtures";
import { summaryForScope, SUMMARY_SPARSE, SUMMARY_UNAVAILABLE } from "@/lib/measurementSummary";
import type { SeriesSummary } from "@/lib/types";
import { MetricAnalyticsPanel } from "./MetricAnalyticsPanel";

/**
 * The panel renders ONLY the complete server summary for the window on screen. The
 * response's `analytics_tier` gates it (hidden at 0–1 readings, sparse at 2–4, full from 5);
 * every figure, share, distribution and trend is the server's, and a missing or mismatched
 * summary shows the unavailable copy instead of a local reduction of drawing points.
 */
const ready = (s: SeriesSummary) => summaryForScope(s, scopeFor(s));

const meta = {
  title: "Shared/MetricAnalyticsPanel",
  component: MetricAnalyticsPanel,
  parameters: { layout: "padded" },
  decorators: [
    (Story) => (
      <div style={{ width: 520 }}>
        <Story />
      </div>
    ),
  ],
  args: {
    summaryState: ready(summaryCase("reading_policy_day")),
    displayUnit: null,
    metric: "blood_glucose",
    unit: "mmol/L",
    cumulative: false,
  },
} satisfies Meta<typeof MetricAnalyticsPanel>;

export default meta;
type Story = StoryObj<typeof meta>;

export const FullTier: Story = {
  args: { windowLabel: "last 14 days" },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(c.getByText("5 readings")).toBeTruthy();
    await expect(c.getByText("Within your range (3.9–10)")).toBeTruthy();
  },
};

export const DisplayUnit: Story = {
  args: { displayUnit: "mg/dL", unit: "mg/dL" },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByText("Within your range (70.3–180.2)")).toBeTruthy();
  },
};

export const SparseTier: Story = {
  args: { summaryState: ready({ ...summaryCase("reading_policy_day"), analytics_tier: "sparse" } as SeriesSummary) },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(c.getByText(SUMMARY_SPARSE)).toBeTruthy();
    await expect(c.queryByText(/Within your range/)).toBeNull();
  },
};

export const HiddenWithUrgentLatest: Story = {
  args: { summaryState: ready(summaryCase("sparse_urgent")) },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(c.queryByText("Analytics")).toBeNull();
    await expect(c.getByText(/Latest reading/)).toBeTruthy();
  },
};

export const Unavailable: Story = {
  args: { summaryState: { status: "unavailable", message: SUMMARY_UNAVAILABLE } },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByText(SUMMARY_UNAVAILABLE)).toBeTruthy();
  },
};

export const BloodPressure: Story = {
  args: { summaryState: ready(summaryCase("bp_components")), metric: "blood_pressure", unit: "mmHg" },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByText("110/— mmHg")).toBeTruthy();
  },
};

export const CumulativeSteps: Story = {
  args: { summaryState: ready(summaryCase("cumulative_steps")), metric: "steps", unit: "steps", cumulative: true },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByText("5 days")).toBeTruthy();
  },
};
