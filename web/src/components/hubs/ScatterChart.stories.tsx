import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import type { CorrelationData } from "@/lib/hubTypes";
import { ScatterChart } from "./ScatterChart";

/** Paired days, fitted line, r / CI / n, the day basis, and the fixed caption on every render. */
const meta = {
  title: "Hubs/ScatterChart",
  component: ScatterChart,
  parameters: { layout: "padded" },
  decorators: [
    (Story) => (
      <div style={{ width: 520 }}>
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof ScatterChart>;
export default meta;
type Story = StoryObj<typeof meta>;

const points = Array.from({ length: 38 }, (_, i) => ({
  day: new Date(Date.UTC(2026, 7, 1 + i)).toISOString().slice(0, 10),
  x: 5.5 + (i % 7) * 0.4,
  y: 2 + ((i * 3) % 4) * 0.8,
}));

export const ModeratePositive: Story = {
  args: {
    description: "Sleep vs mood: Moderate positive link, r = 0.42, 38 days.",
    data: {
      x_label: "Sleep",
      y_label: "Mood",
      x_unit: "h",
      y_unit: null,
      points,
      n: 38,
      r: 0.4234,
      ci_low: 0.12,
      ci_high: 0.66,
      likely_chance: false,
      strength: "moderate",
      direction: "positive",
      slope: 0.35,
      intercept: 1.1,
      day_basis: "local",
      lag_days: 1,
    } as CorrelationData,
  },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(c.getByRole("img", { name: /Moderate positive link, r = 0\.42/ })).toBeTruthy();
    await expect(c.getByText("Sleep (h)")).toBeTruthy();
    await expect(c.getByText("Next day's Mood")).toBeTruthy();
    await expect(c.getByText(/95% CI 0\.12 to 0\.66/)).toBeTruthy();
    await expect(c.getByText(/Days are counted in your time zone\./)).toBeTruthy();
    await expect(c.getByText(/Each day is paired with the next day's mood\./)).toBeTruthy();
    await expect(c.getByText("An association, not a cause.")).toBeTruthy();
  },
};

export const LikelyChance: Story = {
  args: {
    description: "Weight vs steps: No clear link, r = 0.08, 20 days.",
    data: {
      x_label: "Steps",
      y_label: "Weight",
      x_unit: null,
      y_unit: "kg",
      points: points.slice(0, 20),
      n: 20,
      r: 0.08,
      ci_low: -0.37,
      ci_high: 0.5,
      likely_chance: true,
      strength: "none",
      direction: "positive",
      slope: null,
      intercept: null,
      day_basis: "utc",
      lag_days: 0,
    } as CorrelationData,
  },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(c.getByText("No clear link")).toBeTruthy();
    await expect(c.getByText("Days are counted in UTC.")).toBeTruthy();
    await expect(canvasElement.querySelector("[data-fit]")).toBeNull();
  },
};
