import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { BetaBadge } from "./BetaBadge";

const meta = {
  title: "Components/BetaBadge",
  component: BetaBadge,
  tags: ["autodocs"],
} satisfies Meta<typeof BetaBadge>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    expect(canvas.getAllByRole("note", { name: "Beta" })).toHaveLength(1);
    expect(canvas.queryByRole("button")).toBeNull();
  },
};
