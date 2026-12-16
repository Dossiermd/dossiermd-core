import type { Meta, StoryObj } from "@storybook/react";
import { WeeklyGoalCard } from "./WeeklyGoalCard";

const meta = {
  title: "Exercise/WeeklyGoalCard",
  component: WeeklyGoalCard,
  tags: ["autodocs"],
  decorators: [
    (Story) => (
      <div className="max-w-[340px] bg-background p-4">
        <Story />
      </div>
    ),
  ],
  args: {
    minutes: 108,
    minutesTarget: 150,
    sessions: 2,
    sessionsTarget: 4,
    sets: 14,
    setsTarget: 20,
  },
} satisfies Meta<typeof WeeklyGoalCard>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

/** No sets target → the working-sets row is omitted. */
export const NoSetsTarget: Story = {
  args: { sets: 0, setsTarget: null, minutes: 150, sessions: 4 },
};
