import type { Meta, StoryObj } from "@storybook/react";
import { Field, Label } from "./label";
import { Input } from "./input";

const meta = {
  title: "UI/Field",
  component: Field,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
  // Field wires the <label htmlFor> to the control's id, so the wrapped input has an
  // accessible name and axe passes without a bare aria-label.
  args: {
    label: "Weight",
    htmlFor: "weight",
    children: <Input id="weight" type="number" placeholder="e.g. 72.5" />,
  },
  decorators: [
    (Story) => (
      <div className="w-72">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof Field>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The canonical form field: a label wrapping an input, associated by id. */
export const Default: Story = {};

export const WithHint: Story = {
  args: { hint: "Enter your most recent reading in kilograms." },
};

export const WithError: Story = {
  args: {
    children: <Input id="weight" type="number" value="-4" readOnly />,
    error: "Weight must be a positive number.",
  },
};

/** The bare <Label> primitive, associated with its control via htmlFor/id. */
export const PlainLabel: Story = {
  render: () => (
    <div className="space-y-1.5">
      <Label htmlFor="dose">Dose (mg)</Label>
      <Input id="dose" type="number" placeholder="e.g. 500" />
    </div>
  ),
};
