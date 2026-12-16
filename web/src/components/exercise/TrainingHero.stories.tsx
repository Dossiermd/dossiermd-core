import type { Meta, StoryObj } from "@storybook/react";
import { TrainingHero } from "./TrainingHero";

const meta = {
  title: "Exercise/TrainingHero",
  component: TrainingHero,
  tags: ["autodocs"],
  parameters: { layout: "fullscreen" },
  decorators: [
    (Story) => (
      <div className="bg-background p-6">
        <div className="mx-auto max-w-[1040px]">
          <Story />
        </div>
      </div>
    ),
  ],
  args: {
    eyebrow: "This week",
    headline: "Load's balanced — a good week to push.",
    ringValue: 132,
    ringMax: 150,
    ringUnit: "min",
    load: { ratio: 0.9, building: false },
    note: "Productive zone — load matches what you're adapted to",
    stats: [
      { label: "Workouts", value: "3 / 4" },
      { label: "Working sets", value: "18" },
      { label: "Volume", value: "12,400 kg" },
    ],
  },
} satisfies Meta<typeof TrainingHero>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The Overview hero: active-minutes ring, load headline, gauge + note, stat index. */
export const Overview: Story = {};

/** Cardio leads on distance, so the ring + stats swap to distance/pace figures. */
export const Cardio: Story = {
  args: {
    ringValue: 32,
    ringMax: 40,
    ringUnit: "km",
    headline: "Base is building — mostly easy Zone 2.",
    stats: [
      { label: "Runs", value: "4" },
      { label: "Distance", value: "32 km" },
      { label: "Avg pace", value: "5:22 /km" },
    ],
  },
};

/** Before a 4-week baseline exists the gauge shows "Building baseline". */
export const BuildingBaseline: Story = {
  args: {
    headline: "Keep logging — building your baseline.",
    load: { ratio: null, building: true },
    note: undefined,
  },
};
