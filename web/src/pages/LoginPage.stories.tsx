import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import { LoginPage } from "./LoginPage";

// Pre-auth page: no signed-in user, no seeded data (the instance-info query is allowed to
// no-op). withApp supplies the router + a null-user auth context so the form renders.
const meta = {
  title: "Pages/Login",
  component: LoginPage,
  parameters: { layout: "fullscreen" },
  decorators: [withApp(undefined, { user: null, route: "/login" })],
} satisfies Meta<typeof LoginPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Safe multi-step interaction: fill the sign-in form's Email + Password fields and assert the
// controlled values updated. Typing never submits — no "Sign in" click, so the dead api is untouched.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const email = await canvas.findByLabelText(/email/i);
    await userEvent.type(email, "jane@example.com");
    await expect(email).toHaveValue("jane@example.com");

    // Exact match so it resolves only the field, not the "Show password" toggle's aria-label.
    const password = await canvas.findByLabelText("Password");
    await userEvent.type(password, "hunter2secret");
    await expect(password).toHaveValue("hunter2secret");
  },
};
