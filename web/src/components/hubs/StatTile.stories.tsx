import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import type { StatData } from "@/lib/hubTypes";
import { StatTile } from "./StatTile";

const meta = {
  title: "Hubs/StatTile",
  component: StatTile,
  parameters: { layout: "padded" },
} satisfies Meta<typeof StatTile>;
export default meta;
type Story = StoryObj<typeof meta>;

const stat = (over: Record<string, unknown>): StatData =>
  ({ stat: "latest", value: null, value2: null, unit: null, n: 0, previous: null, previous_value2: null, previous_n: null, delta: null, in_range: null, band: null, latest_at: null, ...over }) as StatData;

export const LatestWeight: Story = {
  args: { data: stat({ value: 82, unit: "kg", n: 1, latest_at: "2026-09-27T07:10:00Z", in_range: "normal" }) },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(c.getByText("82 kg")).toBeTruthy();
    await expect(c.getByText("Within your range")).toBeTruthy();
  },
};

export const AverageWithPreviousPeriod: Story = {
  args: { data: stat({ stat: "mean", value: 66.9, unit: "kg", n: 30, previous: 68.2, previous_n: 28, delta: -1.3 }) },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(c.getByText("66.9 kg")).toBeTruthy();
    await expect(c.getByText(/−1\.3 kg/)).toBeTruthy();
    await expect(c.getByText(/Previous period: 68\.2 kg from 28 readings/)).toBeTruthy();
  },
};

export const BloodPressure: Story = {
  args: { data: stat({ value: 128, value2: 84, unit: "mmHg", n: 1, in_range: "high" }) },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByText("128/84 mmHg")).toBeTruthy();
  },
};

export const DeltaWithheld: Story = {
  args: { data: stat({ stat: "mean", value: 5.9, unit: "mmol/L", n: 3, previous: 6.4, previous_n: 2, delta: null }) },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("Too few readings to compare with the previous period."),
    ).toBeTruthy();
  },
};
