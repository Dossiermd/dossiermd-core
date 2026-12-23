import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMe, withApp } from "../../.storybook/withApp";
import { GettingStartedWizard } from "./GettingStartedWizard";

const meta = {
  title: "Components/GettingStartedWizard",
  component: GettingStartedWizard,
  parameters: { layout: "fullscreen" },
  args: { open: true, onOpenChange: () => {} },
} satisfies Meta<typeof GettingStartedWizard>;

export default meta;
type Story = StoryObj<typeof meta>;

/** A new account: units have to be chosen before anything else. */
export const UnitsNotChosen: Story = {
  decorators: [withApp(undefined, { user: demoMe })],
  play: async ({ canvasElement }) => {
    const page = within(canvasElement);
    const start = await page.findByRole("button", { name: "Get started" });
    await expect(start).toBeDisabled();
    await userEvent.click(page.getByRole("radio", { name: /^Imperial/ }));
    await expect(start).toBeEnabled();
  },
};

/** Replayed from Settings: every step can be left or skipped. */
export const FirstStep: Story = {
  decorators: [withApp(undefined, { user: { ...demoMe, unit_system: "metric" } })],
  play: async ({ canvasElement }) => {
    const page = within(canvasElement);
    await userEvent.click(await page.findByRole("button", { name: "Get started" }));
    await expect(await page.findByRole("button", { name: "Finish later" })).toBeVisible();
  },
};
