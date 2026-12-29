import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { AuthContext, useAuth } from "@/providers/AuthProvider";
import { demoMe, demoUnit, withApp, pageParameters } from "../../.storybook/withApp";
import { sessionIdentity } from "@/lib/api";
import { SecurityPage } from "./SecurityPage";

// SecurityPage renders the four account-security cards (password / two-factor / passkeys /
// encryption-key explainer) and device history. No route param or active-member context.
// Seed status, passkeys and the session-scoped device list so their queryFns don't fire
// rejecting network calls and the page renders its "2FA off / no passkeys / no devices" state.
const meta = {
  title: "Pages/Security",
  component: SecurityPage,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["2fa-status"], { enabled: false });
      qc.setQueryData(["passkeys"], []);
      qc.setQueryData(["security-activity", demoMe.id, sessionIdentity()], { pages: [[]], pageParams: [undefined] });
      qc.setQueryData(
        ["devices", JSON.stringify([sessionIdentity(), demoMe.id, demoUnit.id, demoUnit.role]), 0],
        [],
      );
    }),
  ],
} satisfies Meta<typeof SecurityPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

function withEmailUser(user: typeof demoMe): Decorator {
  return (Story) => {
    const auth = useAuth();
    return <AuthContext.Provider value={{ ...auth, user }}><Story /></AuthContext.Provider>;
  };
}

export const ResetHold: Story = {
  decorators: [withEmailUser({ ...demoMe, reset_hold_release_at: "2026-11-09T12:00:00Z" })],
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByRole("button", { name: "Cancel reset" })).toBeEnabled();
  },
};

export const KeysReleased: Story = {
  decorators: [withEmailUser({ ...demoMe, keys_released: [{ family_id: demoUnit.id, released_at: "2026-11-09T12:00:00Z", can_change: true }] })],
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByText(/a 72-hour recovery gave a device a copy of/)).toBeInTheDocument();
  },
};

export const UnverifiedEmail: Story = {
  decorators: [withEmailUser({ ...demoMe, email_status: "unverified" })],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Unverified")).toBeInTheDocument();
    await expect(canvas.getByRole("button", { name: "Verify" })).toBeEnabled();
  },
};

// The shared demo login can't change its sign-in: the forms show, switched off.
export const Demo: Story = {
  decorators: [withEmailUser({ ...demoMe, is_demo: true })],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const gated = "[aria-disabled='true']";
    for (const name of ["Add a passkey", "Sign out everywhere"]) {
      await expect(canvas.getByRole("button", { name }).closest(gated)).not.toBeNull();
    }
    await expect(canvas.getByLabelText("New password").closest(gated)).not.toBeNull();
    await expect(canvas.getByRole("link", { name: "How your encryption works" }).closest(gated)).toBeNull();
  },
};

export const PendingEmail: Story = {
  decorators: [withEmailUser({ ...demoMe, pending_email: "new@example.com" })],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Waiting for confirmation: new@example.com")).toBeInTheDocument();
    await userEvent.click(canvas.getByRole("button", { name: "Enter code" }));
    await expect(canvas.getByRole("textbox", { name: "6-digit code" })).toBeInTheDocument();
    await expect(
      canvas.getByText("If this address can be used, we sent a 6-digit code to new@example.com."),
    ).toBeInTheDocument();
  },
};

// Drive the Password card's client-side validation: with the form empty the submit is disabled;
// typing a new password plus a *mismatching* confirmation surfaces the "don't match" field alert
// and keeps the submit disabled. Pure UI validation — no mutation call is made (so nothing
// depends on the network / api mock), just the form's own guard reacting to input.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    // Empty form → the "Change password" button starts disabled.
    const changeBtn = canvas.getByRole("button", { name: /change password/i });
    await expect(changeBtn).toBeDisabled();

    // Enter a new password, then a non-matching confirmation.
    await userEvent.type(canvas.getByLabelText("New password"), "CorrectHorse12");
    await userEvent.type(canvas.getByLabelText("Confirm new password"), "Mismatch34");

    // The confirm field surfaces a validation alert and the submit stays disabled.
    const alert = await canvas.findByRole("alert");
    await expect(alert).toHaveTextContent(/don.t match/i);
    await expect(changeBtn).toBeDisabled();
  },
};
