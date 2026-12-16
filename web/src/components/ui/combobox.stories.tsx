import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { useState } from "react";
import { Combobox, type ComboboxItem } from "./combobox";

// Coded conditions, like the AddRecordDialog condition picker: a free-text label the
// user can type, plus the ICD-10 code it would be stored under (shown as a muted hint).
const CONDITIONS: ComboboxItem[] = [
  { label: "Type 2 diabetes", hint: "ICD-10 E11" },
  { label: "Type 1 diabetes", hint: "ICD-10 E10" },
  { label: "Essential hypertension", hint: "ICD-10 I10" },
  { label: "Asthma", hint: "ICD-10 J45" },
  { label: "Hypothyroidism", hint: "ICD-10 E03.9" },
  { label: "Migraine", hint: "ICD-10 G43" },
  { label: "Iron deficiency anaemia", hint: "ICD-10 D50.9" },
];

// The Combobox is controlled (required value/onChange), so every story drives it from
// useState. A <label htmlFor> paired with the forwarded id gives the field an
// accessible name (the axe test needs it; in the app <Field> supplies the label).
function ConditionPicker({ initial = "", placeholder }: { initial?: string; placeholder?: string }) {
  const [value, setValue] = useState(initial);
  return (
    <div className="w-80 space-y-1.5">
      <label htmlFor="condition" className="text-sm font-medium">
        Condition
      </label>
      <Combobox
        id="condition"
        value={value}
        onChange={setValue}
        items={CONDITIONS}
        placeholder={placeholder}
      />
    </div>
  );
}

const meta = {
  title: "UI/Combobox",
  component: Combobox,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
  // Combobox has required value/onChange/items; every story overrides them via its own
  // stateful render, but CSF still wants them present on meta to satisfy the prop types.
  args: { value: "", onChange: () => {}, items: CONDITIONS },
} satisfies Meta<typeof Combobox>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Empty field — suggestions surface only once you start typing. */
export const Default: Story = {
  render: () => <ConditionPicker placeholder="Search conditions…" />,
};

/** Field already equal to a catalog term: it's an exact match, so nothing is left to
 * suggest and the dropdown stays closed. */
export const Prefilled: Story = {
  render: () => <ConditionPicker initial="Type 2 diabetes" />,
};

/** Interaction test: typing "dia" surfaces a role="option" list (rendered inline, not
 * portaled — so query within canvasElement), and clicking a suggestion writes its
 * label into the field. */
export const PicksASuggestion: Story = {
  render: () => <ConditionPicker placeholder="Search conditions…" />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const input = canvas.getByRole("combobox", { name: /condition/i });
    await userEvent.type(input, "dia");
    const option = await canvas.findByRole("option", { name: /type 2 diabetes/i });
    await expect(option).toBeInTheDocument();
    await userEvent.click(option);
    await expect(input).toHaveValue("Type 2 diabetes");
  },
};
