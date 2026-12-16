import { useEffect } from "react";
import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, fn, userEvent, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import { api } from "@/lib/api";
import { codeSentCopy } from "@/lib/emailVerification";
import { RegisterPage } from "./RegisterPage";
import { accountPolicy } from "@/components/AccountAcceptanceFields.fixtures";

const withVerificationApi: Decorator = (Story) => {
  useEffect(() => {
    // The page signs up through `api.opaqueRegister`; with verification on it hands back the
    // ceremony waiting for its mailed code (this story pinned the long-unused `api.register`).
    const register = Object.getOwnPropertyDescriptor(api, "opaqueRegister")!;
    const availability = api.countryAvailability;
    api.opaqueRegister = fn<typeof api.opaqueRegister>().mockResolvedValue({
      status: "verification_sent", finish: fn(), discard: fn(),
    });
    api.countryAvailability = fn<typeof api.countryAvailability>().mockResolvedValue({
      country: "GB", available: true, message: null,
    });
    return () => {
      Object.defineProperty(api, "opaqueRegister", register);
      api.countryAvailability = availability;
    };
  }, []);
  return <Story />;
};

const meta = {
  title: "Pages/Register",
  component: RegisterPage,
  parameters: { layout: "fullscreen" },
  decorators: [withApp((qc) => qc.setQueryData(["account-policy"], accountPolicy), { user: null, route: "/register" })],
} satisfies Meta<typeof RegisterPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const name = await canvas.findByLabelText(/your name/i);
    await userEvent.type(name, "Jane Marshall");
    await expect(name).toHaveValue("Jane Marshall");

    const email = await canvas.findByLabelText(/^email$/i);
    await userEvent.type(email, "jane@example.com");
    await expect(email).toHaveValue("jane@example.com");

    // Country is required at signup. The picker commits an ISO code, never free text —
    // typing a country name and choosing the match is the whole interaction.
    const country = await canvas.findByLabelText("Country");
    await userEvent.clear(country);
    await userEvent.type(country, "Germ");
    await userEvent.click(await canvas.findByText("Germany"));
    await expect(country).toHaveValue("Germany");
    const confirmations = canvas.getAllByRole("checkbox");
    await expect(confirmations).toHaveLength(3);
    for (const checkbox of confirmations) await expect(checkbox).not.toBeChecked();
    await expect(canvas.getByRole("link", { name: "Terms of Service" })).toHaveAttribute("href", accountPolicy.terms_url);
    await expect(canvas.getByRole("link", { name: "Privacy Policy" })).toHaveAttribute("href", accountPolicy.privacy_url);
  },
};

export const VerificationStep: Story = {
  decorators: [withVerificationApi],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.type(await canvas.findByLabelText(/your name/i), "Jane Marshall");
    await userEvent.type(canvas.getByLabelText(/call your space/i), "The Marshalls");
    await userEvent.type(canvas.getByLabelText(/^email$/i), "jane@example.com");
    await userEvent.type(canvas.getByLabelText(/^password$/i), "correct horse battery");
    const country = canvas.getByLabelText("Country");
    await userEvent.clear(country);
    await userEvent.type(country, "United King");
    await userEvent.click(await canvas.findByText("United Kingdom"));
    for (const checkbox of canvas.getAllByRole("checkbox")) await userEvent.click(checkbox);
    await userEvent.click(canvas.getByRole("button", { name: "Create account" }));

    await expect(await canvas.findByText(codeSentCopy("jane@example.com"))).toBeVisible();
    const submit = canvas.getByRole("button", { name: "Continue" });
    await expect(submit).toBeDisabled();
    await userEvent.type(canvas.getByRole("textbox", { name: "6-digit code" }), "012 345");
    await expect(submit).toBeEnabled();
  },
};
