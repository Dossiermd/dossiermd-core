import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMe, demoMembers, withApp } from "../../.storybook/withApp";
import { WelcomeSetup } from "./WelcomeSetup";

const meta = {
  title: "Components/WelcomeSetup",
  component: WelcomeSetup,
  parameters: { layout: "fullscreen" },
  args: { user: demoMe, onClose: () => {} },
  decorators: [withApp((qc) => qc.setQueryData(["members", "fam_demo"], demoMembers))],
} satisfies Meta<typeof WelcomeSetup>;

export default meta;
type Story = StoryObj<typeof meta>;

/** A new account: units have to be chosen before anything else. */
export const Units: Story = {
  play: async ({ canvasElement }) => {
    const page = within(canvasElement);
    const next = await page.findByRole("button", { name: "Continue" });
    await expect(next).toBeDisabled();
    await userEvent.click(page.getByLabelText(/^Imperial/));
    await expect(next).toBeEnabled();
  },
};
