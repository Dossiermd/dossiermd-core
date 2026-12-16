import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { withApp, pageParameters } from "../../.storybook/withApp";
import { ForgotPasswordPage } from "./ForgotPasswordPage";

// Pre-auth page: no signed-in user and no seeded data — the request-reset call only fires on
// submit, so a bare mount renders the email form. withApp supplies the router + null-user auth.
const meta = {
  title: "Pages/ForgotPassword",
  component: ForgotPasswordPage,
  parameters: pageParameters,
  decorators: [withApp(undefined, { user: null, route: "/forgot-password" })],
} satisfies Meta<typeof ForgotPasswordPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Safe multi-step play: type into the email field and assert the value updated. Never submits
// (the reset request only fires on submit; the harness has a dead api), so this stays read-only.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const email = await canvas.findByLabelText(/email/i);
    await userEvent.type(email, "jane@example.com");
    await expect(email).toHaveValue("jane@example.com");
  },
};
