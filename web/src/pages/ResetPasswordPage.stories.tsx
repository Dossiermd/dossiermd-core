import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import { primeServerPasswordMode } from "@/lib/useServerPasswordMode";
import { ResetPasswordPage } from "./ResetPasswordPage";

// Pre-auth page: no signed-in user, no seeded data. withApp captures the `#token=` link (a
// captured link renders the "choose a new password" form; the network call only fires on
// submit). withApp supplies the router + a null-user auth context.
const meta = {
  title: "Pages/ResetPassword",
  component: ResetPasswordPage,
  parameters: { layout: "fullscreen" },
  // The page reads the server's password mode before it offers a form; this is a server whose
  // accounts still send theirs (the form below). The other mode is `EnterEmailFirst`.
  decorators: [
    (Story) => { primeServerPasswordMode(false); return <Story />; },
    withApp(undefined, { user: null, route: "/reset#token=tok_1" }),
  ],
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

// A server whose logins never send their password: the reset starts with the email and the new
// password, both used in the browser, and then asks for the recovery phrase.
export const EnterEmailFirst: Story = {
  decorators: [(Story) => { primeServerPasswordMode(true); return <Story />; }],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByLabelText("Email")).toBeVisible();
    await expect(canvas.getByLabelText(/new password/i)).toBeVisible();
  },
};
