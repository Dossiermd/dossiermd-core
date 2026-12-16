import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { FileScanBadge } from "./FileScanBadge";

const meta = {
  title: "Components/FileScanBadge",
  component: FileScanBadge,
  tags: ["autodocs"],
} satisfies Meta<typeof FileScanBadge>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Still being virus-checked. */
export const Pending: Story = {
  args: { status: "pending" },
  play: async ({ canvasElement }) => {
    expect(within(canvasElement).getByText("Checking file…")).toBeTruthy();
  },
};

/** Failed the check and was removed. */
export const Blocked: Story = {
  args: { status: "blocked" },
  play: async ({ canvasElement }) => {
    expect(within(canvasElement).getByText("Removed")).toBeTruthy();
  },
};
