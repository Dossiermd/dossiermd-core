import { useEffect } from "react";
import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, fn, userEvent, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import { api, ApiError } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { VerifyEmailPage } from "./VerifyEmailPage";

const withPage = withApp(undefined, { user: null, route: "/verify-email#token=story-token" });

function withLinkResult(result: Schemas["EmailNonIssuingOut"] | ApiError): Decorator {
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
    await expect(canvas.getByText("Request a new code from the app.")).toBeVisible();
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
