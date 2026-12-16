import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import { ConfirmSenderPage } from "./ConfirmSenderPage";

// Pre-auth page opened from `/confirm-sender#token=…`: landing confirms nothing, so the
// story renders the explicit Confirm button and never clicks it — a deterministic render.
const meta = {
  title: "Pages/ConfirmSender",
  component: ConfirmSenderPage,
  parameters: { layout: "fullscreen" },
  decorators: [withApp(undefined, { user: null, route: "/confirm-sender#token=tok_abcdefghijklmnop" })],
} satisfies Meta<typeof ConfirmSenderPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const ExplicitConfirm: Story = {
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByRole("button", { name: "Confirm address" }),
    ).toBeInTheDocument();
  },
};
