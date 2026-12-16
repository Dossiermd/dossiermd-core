import { useEffect } from "react";
import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, fn, userEvent, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import { api, ApiError } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { VerifyEmailPage } from "./VerifyEmailPage";

const withPage = withApp(undefined, { user: null, route: "/verify-email#token=story-token" });

function withLinkResult(result: Schemas["BrowserSignupLinkOut"] | Schemas["EmailNonIssuingOut"] | ApiError): Decorator {
  return (Story) => {
    useEffect(() => {
      const original = Object.getOwnPropertyDescriptor(api, "verifyEmailLink")!;
      const verify = fn<typeof api.verifyEmailLink>();
      if (result instanceof ApiError) verify.mockRejectedValue(result);
      else verify.mockResolvedValue(result);
      api.verifyEmailLink = verify;
      return () => { Object.defineProperty(api, "verifyEmailLink", original); };
    }, []);
    return <Story />;
  };
}

/** A server that is not in the new mode: the only one where this page may ask for the sign-up
 *  password. The page reads the mode (`GET /auth/vault-epoch`) before it offers the field. */
const passwordEraServer: Decorator = (Story) => {
  useEffect(() => {
    const original = Object.getOwnPropertyDescriptor(api, "vaultEpoch")!;
    api.vaultEpoch = fn<typeof api.vaultEpoch>().mockResolvedValue({ epoch: {}, tno_mode: "compat", recovery_escrow_enabled: false });
    return () => { Object.defineProperty(api, "vaultEpoch", original); };
  }, []);
  return <Story />;
};

const meta = {
  title: "Pages/VerifyEmail",
  component: VerifyEmailPage,
  parameters: { layout: "fullscreen" },
} satisfies Meta<typeof VerifyEmailPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const AwaitingConfirmation: Story = {
  decorators: [withPage],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("heading", { name: "Confirm your email address" })).toBeVisible();
    await expect(await canvas.findByRole("button", { name: "Confirm" })).toBeEnabled();
  },
};

export const IncompleteLink: Story = {
  decorators: [withApp(undefined, { user: null, route: "/verify-email" })],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("Reopen the original email link, or enter the email code in DossierMD.")).toBeVisible();
    await expect(canvas.queryByRole("button", { name: "Confirm" })).toBeNull();
  },
};

export const SignupRecovery: Story = {
  decorators: [withPage, withLinkResult({
    purpose: "signup",
    email: "jane@example.com",
    access_token: "story-access",
    transport: "browser", session_id: "22222222-2222-4222-8222-222222222222", refresh_generation: 1,
    session_expires_at: "2099-10-18T00:00:00Z", idle_expires_at: "2099-10-17T00:00:00Z",
    token_type: "bearer",
    recovery_code: "zebra anchor puzzle harbour velvet cinder ladder mosaic",
    recovery_message: "Write these words down — we can't recover them for you.",
  })],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: "Confirm" }));
    await expect(await canvas.findByText("Save your recovery phrase")).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Continue to DossierMD" })).toBeDisabled();
  },
};

export const EmailChanged: Story = {
  decorators: [withPage, withLinkResult({ purpose: "change", email: "new@example.com" })],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: "Confirm" }));
    await expect(await canvas.findByText("Your sign-in email is now new@example.com. Sign in again with it.")).toBeVisible();
    await expect(canvas.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login");
  },
};

export const EmailVerified: Story = {
  decorators: [withPage, withLinkResult({ purpose: "verify", email: "jane@example.com" })],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: "Confirm" }));
    await expect(await canvas.findByText("Email verified.")).toBeVisible();
    await expect(canvas.getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/settings");
  },
};

export const InvalidCode: Story = {
  decorators: [withPage, withLinkResult(new ApiError(400, "invalid", { code: "code_invalid" }))],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: "Confirm" }));
    await expect(await canvas.findByRole("alert")).toHaveTextContent("That code is wrong or has expired.");
    await expect(canvas.getByText("Request a new code from the app or sign-up page.")).toBeVisible();
  },
};

export const SignupPasswordRequired: Story = {
  decorators: [withPage, passwordEraServer, withLinkResult(new ApiError(400, "password_required", {
    code: "password_required", message: "Enter the password you chose when you signed up.",
  }))],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: "Confirm" }));
    await expect(await canvas.findByLabelText("The password you chose when you signed up")).toBeVisible();
    await expect(canvas.getByRole("alert")).toHaveTextContent("Enter the password you chose when you signed up.");
    await expect(canvas.queryByText("Request a new code from the app or sign-up page.")).toBeNull();
    await expect(canvas.getByRole("button", { name: "Confirm" })).toBeEnabled();
  },
};

export const SignupUnavailable: Story = {
  decorators: [withPage, withLinkResult(new ApiError(400, "unavailable", {
    code: "signup_unavailable", message: "This signup can no longer be completed.",
  }))],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: "Confirm" }));
    await expect(await canvas.findByRole("alert")).toHaveTextContent("This signup can no longer be completed.");
  },
};

export const VerificationDisabled: Story = {
  decorators: [withPage, withLinkResult(new ApiError(404, "disabled", { code: "verification_disabled" }))],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: "Confirm" }));
    await expect(await canvas.findByRole("alert")).toHaveTextContent("Email verification is turned off on this server.");
  },
};
