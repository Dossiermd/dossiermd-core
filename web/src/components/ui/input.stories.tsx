import type { Meta, StoryObj } from "@storybook/react";
import { useState } from "react";
import { Input, Select, Textarea } from "./input";

const meta = {
  title: "UI/Input",
  component: Input,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
  // In the app every input is wrapped by <Field> (which renders a <label>); in these bare
  // stories we give an aria-label so the control has an accessible name.
  args: { placeholder: "e.g. Jane Doe", "aria-label": "Full name" },
} satisfies Meta<typeof Input>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Text: Story = {};
export const Disabled: Story = { args: { disabled: true, value: "Read only" } };

/** The shared date field: a formatted, app-locale display overlaid on a transparent
 * native picker (see input.tsx). Controlled so the overlay path renders. The
 * click-to-open behaviour is regression-tested in input.test.tsx. */
export const DatePicker: Story = {
  render: () => {
    const [date, setDate] = useState("2026-07-04");
    return (
      <div className="w-64">
        <Input
          type="date"
          aria-label="Date of reading"
          value={date}
          onChange={(e) => setDate(e.target.value)}
        />
      </div>
    );
  },
};

export const Multiline: Story = {
  render: () => (
    <div className="w-80">
      <Textarea aria-label="Notes" placeholder="Notes about this reading…" />
    </div>
  ),
};

export const Dropdown: Story = {
  render: () => (
    <div className="w-64">
      <Select aria-label="Timing" defaultValue="morning">
        <option value="morning">Morning</option>
        <option value="noon">Noon</option>
        <option value="evening">Evening</option>
        <option value="bedtime">Bedtime</option>
      </Select>
    </div>
  ),
};
