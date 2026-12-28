import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import { ResetPasswordPage } from "./ResetPasswordPage";

// Pre-auth page: no signed-in user, no seeded data. withApp captures the `#token=` link (a
// captured link renders the "choose a new password" form; the network call only fires on
// submit). withApp supplies the router + a null-user auth context.
const meta = {
  title: "Pages/ResetPassword",
  component: ResetPasswordPage,
  parameters: { layout: "fullscreen" },
  decorators: [withApp(undefined, { user: null, route: "/reset#token=tok_1" })],
} satisfies Meta<typeof ResetPasswordPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Safe multi-step interaction: type a new password into the field and assert the
// controlled value updated. Never submits (submit would hit the dead api).
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const password = await canvas.findByLabelText(/new password/i);
    await userEvent.type(password, "correcthorsebattery");
    await expect(password).toHaveValue("correcthorsebattery");
  },
};

// The reset starts with the email and the new password, both used in the browser, and then asks
// for the recovery phrase.
export const EnterEmailFirst: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByLabelText("Email")).toBeVisible();
    await expect(canvas.getByLabelText(/new password/i)).toBeVisible();
  },
};
