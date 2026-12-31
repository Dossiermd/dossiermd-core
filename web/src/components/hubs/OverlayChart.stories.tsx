import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import type { SeriesData } from "@/lib/hubTypes";
import { OverlayChart } from "./OverlayChart";

/**
 * Up to four series on one time axis, each on its own titled left/right axis. Two rules are
 * pinned: a bucket band BREAKS where days are missing (never bridged), and a series whose rollup
 * fell back says so under the chart.
 */
const meta = {
  title: "Hubs/OverlayChart",
  component: OverlayChart,
  parameters: { layout: "padded" },
  decorators: [
    (Story) => (
      <div style={{ width: 640 }}>
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof OverlayChart>;
export default meta;
type Story = StoryObj<typeof meta>;

const START = Date.parse("2026-09-01T00:00:00Z");
const DAY = 86_400_000;
const day = (i: number) => new Date(START + i * DAY + DAY / 2).toISOString();

const data = {
  band: null,
  markers: [{ kind: "episode", at: day(4), label: "Migraine" }],
  // a journal this viewer can't read is listed, not silently dropped.
  omitted: [{ label: "Mood", reason: "journal_private" }],
  series: [
    {
      ref: { domain: "measurement", key: "blood_glucose", field: "value" },
      label: "Glucose",
      unit: "mmol/L",
      axis: "left",
      grain: "day",
      cumulative: false,
      total_count: 420,
      excluded: 0,
      fallback_reason: null,
      // days 0–3, a two-day hole, then 6–9
      points: [0, 1, 2, 3, 6, 7, 8, 9].map((i) => ({ t: day(i), v: 6 + (i % 3) * 0.4, lo: 4.8, hi: 8.9, n: 50 })),
    },
    {
      ref: { domain: "sleep", key: "night", field: "duration" },
      label: "Sleep",
      unit: "h",
      axis: "right",
      grain: "day",
      cumulative: false,
      total_count: 10,
      excluded: 0,
      fallback_reason: "rebuilding",
      points: Array.from({ length: 10 }, (_, i) => ({ t: day(i), v: 6.5 + (i % 4) * 0.3 })),
    },
  ],
} as unknown as SeriesData;

export const GlucoseAndSleep: Story = {
  args: {
    data,
    windowStartMs: START,
    windowEndMs: START + 10 * DAY,
    description: "Glucose and sleep: Glucose, Sleep, daily values over 10 days.",
  },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(c.getByRole("img", { name: /Glucose, Sleep, daily values/ })).toBeTruthy();
    // Both axes titled, and the X axis too.
    await expect(c.getByText("Glucose (mmol/L)")).toBeTruthy();
    await expect(c.getByText("Sleep (h)")).toBeTruthy();
    await expect(c.getByText("Date")).toBeTruthy();
    // The glucose band is split at the missing days: two polygons, not one.
    await expect(canvasElement.querySelectorAll('[data-band="0"]').length).toBe(2);
    // The rollup fallback is stated, not hidden.
    await expect(c.getByText(/Preparing your full history/)).toBeTruthy();
    await expect(c.getByText("Episode")).toBeTruthy();
    await expect(c.getByText("Mood: This journal is private.")).toBeTruthy();
  },
};

export const WithoutMarkers: Story = {
  args: {
    data: { series: data.series, omitted: [] },
    windowStartMs: START,
    windowEndMs: START + 10 * DAY,
    description: "Glucose and sleep without markers",
  },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByRole("img", { name: "Glucose and sleep without markers" })).toBeTruthy();
  },
};
