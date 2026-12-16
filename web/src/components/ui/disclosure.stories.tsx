import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { Disclosure } from "./disclosure";

const meta = {
  title: "UI/Disclosure",
  component: Disclosure,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
  args: {
    label: "Advanced options",
    children: (
      <p className="text-sm text-muted-foreground">
        Recovery-code entropy, KMS backend, and other homelab knobs live here.
      </p>
    ),
  },
  decorators: [
    (Story) => (
      <div className="w-80">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof Disclosure>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The progressive-disclosure building block:
 * newcomers see a simple form; power-user options stay one click away. */
export const Collapsed: Story = {};

export const Expanded: Story = { args: { defaultOpen: true } };

export const OpensOnClick: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: /advanced options/i }));
    await expect(canvas.getByText(/homelab knobs/i)).toBeVisible();
  },
};
