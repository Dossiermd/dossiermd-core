import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { useState } from "react";
import { Switch } from "./switch";

const meta = {
  title: "UI/Switch",
  component: Switch,
  tags: ["autodocs"],
  // A switch needs an accessible name (there's no visible label in these bare states) —
  // in the app it's always paired with a <Field>/label; here we give it aria-label.
  args: { "aria-label": "Setting" },
} satisfies Meta<typeof Switch>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Off: Story = { args: { checked: false } };
export const On: Story = { args: { checked: true } };
export const Disabled: Story = { args: { checked: true, disabled: true } };

/** Controlled toggle with a label, plus an interaction test that flips it. */
export const Toggles: Story = {
  render: () => {
    const [on, setOn] = useState(false);
    return (
      <label className="flex items-center gap-3 text-sm">
        <Switch checked={on} onCheckedChange={setOn} aria-label="Hide past reminders" />
        Hide past reminders
      </label>
    );
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const toggle = canvas.getByRole("switch", { name: /hide past reminders/i });
    await expect(toggle).toHaveAttribute("data-state", "unchecked");
    await userEvent.click(toggle);
    await expect(toggle).toHaveAttribute("data-state", "checked");
  },
};
