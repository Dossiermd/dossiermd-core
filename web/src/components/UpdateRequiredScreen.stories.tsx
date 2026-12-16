import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { UpdateRequiredScreen } from "./UpdateRequiredScreen";

const meta = {
  title: "Components/UpdateRequiredScreen",
  component: UpdateRequiredScreen,
  args: { reload: () => {} },
  parameters: { layout: "fullscreen" },
} satisfies Meta<typeof UpdateRequiredScreen>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    expect(canvas.getByRole("heading", { level: 1, name: "Update required" })).toBeTruthy();
    expect(canvas.getByRole("button", { name: "Reload" })).toBeTruthy();
    expect(canvas.getByRole("button", { name: "Check again" })).toBeTruthy();
  },
};
