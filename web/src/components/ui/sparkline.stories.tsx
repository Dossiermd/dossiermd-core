import type { Meta, StoryObj } from "@storybook/react";
import { Sparkline } from "./sparkline";

// Fixed series — never randomised, so the shape is identical on every render (snapshots,
// storybook, and the design-system preview all have to agree).
const WEIGHT = [82.4, 82.1, 82.3, 81.8, 81.9, 81.4, 81.2, 80.9, 81.0, 80.6, 80.3, 80.1];
const GLUCOSE = [5.2, 5.8, 7.4, 6.1, 5.4, 4.6, 5.1, 6.8, 7.9, 6.3, 5.5, 5.0];

const meta = {
  title: "UI/Sparkline",
  component: Sparkline,
  tags: ["autodocs"],
  args: { values: WEIGHT },
  decorators: [
    (Story) => (
      <div className="w-[320px] bg-background p-4">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof Sparkline>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The bare trend shape — no axes, no labels. It fills its container's width. */
export const Default: Story = {};

/** `tone` matches the signal's severity, so a concerning trend never draws in brand teal. */
export const Tones: Story = {
  render: () => (
    <div className="space-y-3">
      {(["primary", "sage", "steel", "ochre", "destructive"] as const).map((tone) => (
        <div key={tone} className="flex items-center gap-3">
          <span className="w-20 shrink-0 text-[11px] uppercase tracking-wide text-muted-foreground">
            {tone}
          </span>
          <Sparkline values={GLUCOSE} tone={tone} />
        </div>
      ))}
    </div>
  ),
};

/** `band` shades a reference range behind the line — but only when BOTH `low` and `high`
 * are given, so "out of range" is visible rather than merely stated. */
export const WithReferenceBand: Story = {
  args: { values: GLUCOSE, tone: "ochre", band: { low: 4.0, high: 7.0 } },
};

/** How it's meant to be used: beside the number it describes. The svg is `aria-hidden` by
 * contract, so the text — never the shape — carries the fact. */
export const InContext: Story = {
  render: () => (
    <div className="flex items-baseline justify-between gap-4">
      <div>
        <p className="text-sm text-muted-foreground">Weight</p>
        <p className="text-2xl font-semibold tabular-nums">80.1 kg</p>
        <p className="text-xs text-muted-foreground">down 2.3 kg over 12 weeks</p>
      </div>
      <div className="w-28 shrink-0">
        <Sparkline values={WEIGHT} tone="sage" />
      </div>
    </div>
  ),
};
