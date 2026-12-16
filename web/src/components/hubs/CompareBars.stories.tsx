import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import type { CompareData } from "@/lib/hubTypes";
import { CompareBars } from "./CompareBars";

const meta = {
  title: "Hubs/CompareBars",
  component: CompareBars,
  parameters: { layout: "padded" },
  decorators: [
    (Story) => (
      <div style={{ width: 480 }}>
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof CompareBars>;
export default meta;
type Story = StoryObj<typeof meta>;

const data = {
  stat: "mean",
  window_a: { start: "2026-06-01T00:00:00Z", end: "2026-06-30T23:59:59Z", preset: null },
  window_b: { start: "2026-07-01T00:00:00Z", end: "2026-07-30T23:59:59Z", preset: null },
  rows: [
    {
      ref: { domain: "measurement", key: "weight", field: "value" },
      label: "Weight",
      unit: "kg",
      a: 68.2,
      a_n: 28,
      b: 66.9,
      b_n: 30,
      delta: -1.3,
      withheld: false,
    },
    {
      ref: { domain: "measurement", key: "blood_glucose", field: "value" },
      label: "Glucose",
      unit: "mmol/L",
      a: 6.4,
      a_n: 3,
      b: 5.9,
      b_n: 40,
      delta: null,
      withheld: true,
    },
  ],
  omitted: [{ label: "Birth control", reason: "private_item" }],
} as unknown as CompareData;

export const BeforeAndAfter: Story = {
  args: { data, description: "Before and after: 2 series compared." },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(c.getByRole("group", { name: "Before and after: 2 series compared." })).toBeTruthy();
    await expect(c.getByRole("img", { name: /Weight: before 68\.2 kg \(28 readings\), after 66\.9 kg \(30 readings\)/ })).toBeTruthy();
    await expect(c.getAllByText("Average (kg)").length).toBeGreaterThan(0);
    await expect(c.getByText("Change: −1.3 kg")).toBeTruthy();
    await expect(c.getByText("Too few readings in one period to compare.")).toBeTruthy();
    // an omitted series is stated, in the status copy of its reason.
    await expect(c.getByText("Birth control: Hidden because it's marked private.")).toBeTruthy();
  },
};
