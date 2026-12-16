import type { Meta, StoryObj } from "@storybook/react";
import { LoadGauge } from "./LoadGauge";

const meta = {
  title: "Exercise/LoadGauge",
  component: LoadGauge,
  tags: ["autodocs"],
  args: { ratio: 0.9, building: false },
  decorators: [
    (Story) => (
      <div className="max-w-sm p-4">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof LoadGauge>;

export default meta;
type Story = StoryObj<typeof meta>;

/** In the optimal 0.8–1.3 band → "Productive". */
export const Productive: Story = {};

/** Below 0.8 → an easy week. */
export const Easy: Story = { args: { ratio: 0.65 } };

/** Above 1.5 → a load spike (clay-toned). */
export const Spike: Story = { args: { ratio: 1.7 } };

/** No 4-week baseline yet → the marker parks at the band and reads "Building baseline". */
export const BuildingBaseline: Story = { args: { ratio: null, building: true } };

/** The set of load states side by side. */
export const AllStates: Story = {
  render: () => (
    <div className="flex flex-col gap-6">
      <LoadGauge ratio={0.65} building={false} />
      <LoadGauge ratio={0.9} building={false} />
      <LoadGauge ratio={1.4} building={false} />
      <LoadGauge ratio={1.7} building={false} />
      <LoadGauge ratio={null} building={true} />
    </div>
  ),
};
