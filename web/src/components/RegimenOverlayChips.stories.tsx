import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { useState } from "react";
import { RegimenOverlayChips } from "@/components/RegimenOverlayChips";
import type { RegimenLane } from "@/lib/regimenOverlay";

const LANES: RegimenLane[] = [
  {
    id: "sup:1",
    label: "Lisinopril 10 mg",
    kind: "medication",
    spans: [],
    marks: [],
    days: null,
    isPrivate: false,
    approximate: false,
  },
  {
    id: "sup:2",
    label: "Vitamin D 1000 IU",
    kind: "supplement",
    spans: [],
    marks: [],
    days: null,
    isPrivate: false,
    approximate: false,
  },
];

const meta = {
  title: "Components/RegimenOverlayChips",
  component: RegimenOverlayChips,
} satisfies Meta<typeof RegimenOverlayChips>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Off by default. The toggle alone is shown so the feature is discoverable without the
 *  page having fetched (and decrypted, and audited) anything. */
export const Off: Story = {
  args: { lanes: [], selected: null, onChange: () => {} },
  render: (args) => {
    const [sel, setSel] = useState<string[] | null>(null);
    return <RegimenOverlayChips {...args} lanes={LANES} selected={sel} onChange={setSel} />;
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const toggle = canvas.getByRole("button", { name: /regimen/i });
    await expect(toggle).toHaveAttribute("aria-pressed", "false");
    // Turning it on reveals one chip per lane, all selected.
    await userEvent.click(toggle);
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
    const chip = canvas.getByRole("button", { name: /Lisinopril/ });
    await expect(chip).toHaveAttribute("aria-pressed", "true");
    // Chips are individually deselectable.
    await userEvent.click(chip);
    await expect(chip).toHaveAttribute("aria-pressed", "false");
  },
};

/** On, with every lane selected — the state an empty array represents. */
export const On: Story = {
  args: { lanes: LANES, selected: [], onChange: () => {} },
};

/** On with one lane explicitly deselected. */
export const PartiallySelected: Story = {
  args: { lanes: LANES, selected: ["sup:1"], onChange: () => {} },
};
