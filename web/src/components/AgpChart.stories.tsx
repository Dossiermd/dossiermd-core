import type { Meta, StoryObj } from "@storybook/react";
import { AgpChart } from "./AgpChart";
import type { AgpSlot } from "@/lib/types";

/**
 * The ambulatory-glucose-profile day overlay.
 *
 * A CGM's chronological line is unreadable at any real width — 988 points over a fortnight is
 * spaghetti, and far worse on a phone. The daily *pattern* is what matters clinically ("my
 * mornings run high"), and a time-ordered line is exactly the view that hides it. So every day
 * in the window is collapsed onto ONE 24-hour axis and drawn as a percentile envelope: the
 * median inside a 25–75 band inside a 5–95 band (Battelino 2019).
 *
 * The two stories exist to pin the two honesty rules, not to show two skins: a gap must render
 * as a gap, and one slot is a reading rather than a pattern.
 */
const meta = {
  title: "Shared/AgpChart",
  component: AgpChart,
  parameters: { layout: "padded" },
  decorators: [
    (Story) => (
      <div style={{ width: 640 }}>
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof AgpChart>;

export default meta;
type Story = StoryObj<typeof meta>;

/** A meal-shaped day: flat overnight, excursions after breakfast, lunch and dinner. */
function mealShapedDay(): AgpSlot[] {
  return Array.from({ length: 48 }, (_, i) => {
    const minute = i * 30;
    let v = 5.2;
    for (const [at, height] of [
      [8 * 60, 3.4],
      [13 * 60, 2.8],
      [19 * 60 + 30, 3.0],
    ] as const) {
      v += height * Math.exp(-(((minute - at) / 55) ** 2));
    }
    // The spread widens around the excursions — meals are where days differ most.
    const spread = 0.35 + 0.5 * (v - 5.2);
    return {
      slot: i,
      from_minute: minute,
      to_minute: minute + 30,
      n: 14,
      days_observed: 14,
      p5: Math.round((v - spread * 2) * 100) / 100,
      p25: Math.round((v - spread) * 100) / 100,
      p50: Math.round(v * 100) / 100,
      p75: Math.round((v + spread) * 100) / 100,
      p95: Math.round((v + spread * 2) * 100) / 100,
    };
  });
}

/** A fortnight of CGM, overlaid — the daily rhythm a chronological line cannot show. */
export const FullDay: Story = {
  args: { profile: mealShapedDay(), unit: "mmol/L", low: 3.9, high: 10.0 },
};

/**
 * The sensor was off between 03:00 and 11:00. The envelope BREAKS rather than spanning it: a
 * smooth band across hours nobody recorded would assert a glucose range that was never
 * measured, which is the one thing a chart like this must never do.
 */
export const SensorGap: Story = {
  args: {
    profile: mealShapedDay().filter((s) => s.slot < 6 || s.slot >= 22),
    unit: "mmol/L",
    low: 3.9,
    high: 10.0,
  },
};

/** Finger-sticks at two times of day are readings, not a pattern — so the chart says so instead. */
export const TooLittleToOverlay: Story = {
  args: { profile: mealShapedDay().filter((s) => s.slot === 13 || s.slot === 41), unit: "mmol/L" },
};
