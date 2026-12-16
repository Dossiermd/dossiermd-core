import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { FormError } from "./form-error";

const meta = {
  title: "UI/FormError",
  component: FormError,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
  args: { message: "That email is already registered. Try signing in instead." },
} satisfies Meta<typeof FormError>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The default: an inline, screen-reader-announced (`role="alert"`) error under a form field. */
export const Default: Story = {};

export const RecoveryCode: Story = {
  args: { message: "Recovery code not recognised — check for a mistyped word." },
};

/** A falsy message renders nothing (the component returns null) — no empty alert node. */
export const Empty: Story = {
  args: { message: null },
};

/** The message is exposed as an alert so assistive tech announces it on appearance. */
export const AnnouncesAsAlert: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const alert = canvas.getByRole("alert");
    await expect(alert).toHaveTextContent(/already registered/i);
  },
};
