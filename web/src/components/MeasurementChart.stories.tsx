import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { MeasurementChart } from "./MeasurementChart";
import { bucketToPoint, type BucketPoint } from "@/lib/rollup";

function numericBucketPoint(...args: Parameters<typeof bucketToPoint>): BucketPoint {
  const point = bucketToPoint(...args);
  if (point === null) throw new Error("Numeric bucket fixture must be drawable");
  return point;
}
import type { MeasurementDaily } from "@/lib/types";

/**
 * The shared metric chart. It plots either RAW readings or BUCKETS (per-day / per-hour
 * aggregates from the rollup endpoint) — and a bucketed series must show the bucket's exact
 * min–max band behind the mean line and say so, in the legend and in the aria-label. A bare
 * mean line at a wide window hides every excursion; mean + exact range does not.
 */
const meta = {
  title: "Shared/MeasurementChart",
  component: MeasurementChart,
  parameters: { layout: "padded" },
  decorators: [
    (Story) => (
      <div style={{ width: 640 }}>
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof MeasurementChart>;

export default meta;
type Story = StoryObj<typeof meta>;

const DAY = 86_400_000;
const END = Date.parse("2026-08-10T12:00:00Z");
/** Deterministic "noise" so the stories (and their story tests) never flake. */
const wobble = (i: number, amp: number) => Math.sin(i * 1.7) * amp + Math.cos(i * 0.4) * amp * 0.5;

/** Raw glucose readings — six a day for a fortnight. */
const rawReadings: BucketPoint[] = Array.from({ length: 14 * 6 }, (_, i) => ({
  id: `r${i}`,
  member_id: "m1",
  metric_type: "blood_glucose",
  custom_metric: null,
  unit: "mmol/L",
  measured_at: new Date(END - (14 * 6 - i) * (DAY / 6)).toISOString(),
  value: Math.round((6.4 + wobble(i, 1.6)) * 10) / 10,
  value2: null,
  notes: null,
  source: "device",
}));

/** One bucket per day for a year — mean plus the day's EXACT extremes. */
function dayBucket(i: number): MeasurementDaily {
  const day = new Date(END - (365 - i) * DAY).toISOString().slice(0, 10);
  const mean = Math.round((6.4 + wobble(i, 0.8)) * 10) / 10;
  return {
    member_id: "m1",
    metric_type: "blood_glucose",
    custom_metric: null,
    day,
    grain: "day",
    hour: -1,
    count: 96,
    mean,
    min: Math.round((mean - 2.4 - Math.abs(wobble(i, 0.7))) * 10) / 10,
    max: Math.round((mean + 3.6 + Math.abs(wobble(i, 1.4))) * 10) / 10,
    first: mean,
    last: mean,
    total: mean * 96,
    unit: "mmol/L",
    mixed_units: false,
    sources: ["device"],
  };
}

/** One bucket per hour across 30 days (the ≤90-day routing). */
function hourBucket(i: number): MeasurementDaily {
  const at = new Date(END - (30 * 24 - i) * (DAY / 24));
  const mean = Math.round((6.4 + wobble(i / 6, 1.1)) * 10) / 10;
  return {
    member_id: "m1",
    metric_type: "blood_glucose",
    custom_metric: null,
    day: at.toISOString().slice(0, 10),
    grain: "hour",
    hour: at.getUTCHours(),
    count: 4,
    mean,
    min: Math.round((mean - 0.9) * 10) / 10,
    max: Math.round((mean + 1.3) * 10) / 10,
    first: mean,
    last: mean,
    total: mean * 4,
    unit: "mmol/L",
    mixed_units: false,
    sources: ["device"],
  };
}

/** ≤14 days: raw readings, one point per reading, no band (a reading has no spread). */
export const RawReadings: Story = {
  args: {
    data: rawReadings,
    range: { preset: "14d" },
    showControls: false,
    refLow: 3.9,
    refHigh: 10,
    yLabel: "Glucose (mmol/L)",
    grain: "raw",
  },
};

/** The regimen overlay: a lane strip under the plot showing what was being taken, with an
 *  approximate lane (inferred from the single date pair, not recorded history) beside a
 *  recorded one so the two treatments are visibly different. */
export const WithRegimenLanes: Story = {
  args: {
    ...RawReadings.args,
    regimenLanes: [
      {
        id: "sup:1",
        label: "Lisinopril 10 mg",
        kind: "medication",
        spans: [{ start: END - 10 * DAY, end: null }],
        marks: [{ at: END - 10 * DAY, type: "start", label: "Started Lisinopril 10 mg" }],
        days: Array.from({ length: 11 }, (_, i) => ({
          day: END - (10 - i) * DAY,
          // A deterministic miss on day 4 so the "incomplete" cell colour is exercised.
          level: i === 4 ? "incomplete" : "full",
        })),
        isPrivate: false,
        approximate: false,
      },
      {
        id: "sup:2",
        label: "Magnesium 400 mg",
        kind: "supplement",
        spans: [{ start: END - 13 * DAY, end: END - 6 * DAY }],
        marks: [
          { at: END - 13 * DAY, type: "start", label: "Started Magnesium 400 mg" },
          { at: END - 6 * DAY, type: "stop", label: "Stopped Magnesium 400 mg" },
        ],
        days: null,
        isPrivate: false,
        approximate: true,
      },
    ],
  },
};

/** >90 days: daily buckets. The shaded band is the day's real min–max, so a day that peaked
 *  at 14 mmol/L still shows it — the mean line alone would have flattened it away. */
export const DailyBuckets: Story = {
  args: {
    data: Array.from({ length: 365 }, (_, i) => numericBucketPoint(dayBucket(i))),
    range: { preset: "1y" },
    showControls: false,
    refLow: 3.9,
    refHigh: 10,
    yLabel: "Glucose (mmol/L)",
    grain: "day",
  },
};

/** 15–90 days: hourly buckets — ~720 exact buckets over a month. */
export const HourlyBuckets: Story = {
  args: {
    data: Array.from({ length: 30 * 24 }, (_, i) => numericBucketPoint(hourBucket(i))),
    range: { preset: "30d" },
    showControls: false,
    refLow: 3.9,
    refHigh: 10,
    yLabel: "Glucose (mmol/L)",
    grain: "hour",
  },
};

/** A cumulative metric (steps) plots the bucket's exact daily SUM as bars — a total has no
 *  spread, so there is no range band to draw. */
export const CumulativeBuckets: Story = {
  args: {
    data: Array.from({ length: 365 }, (_, i) =>
      numericBucketPoint(
        {
          ...dayBucket(i),
          metric_type: "steps",
          unit: "steps",
          total: Math.round(8000 + wobble(i, 2500)),
        },
        true,
      ),
    ),
    range: { preset: "1y" },
    showControls: false,
    refLow: null,
    refHigh: null,
    cumulative: true,
    yLabel: "Steps",
    grain: "day",
  },
};

/** A unitless custom rating, logged a handful of times — the sparse case. */
const mood = (daysAgo: number, value: number, i: number): BucketPoint => ({
  id: `mood${i}`,
  member_id: "m1",
  metric_type: "other",
  custom_metric: "mood",
  unit: null,
  measured_at: new Date(END - daysAgo * DAY).toISOString(),
  value,
  value2: null,
  notes: null,
  source: "manual",
});

/** One reading, 32 days old, in a 90-day window. With the caller's fetched window as `domain`
 *  the axis spans those 90 days and the reading sits at its date — without it the chart shrank
 *  to a ±12-hour void around a lone dot. */
export const SingleReading: Story = {
  args: {
    data: [mood(32, 4, 0)],
    range: { preset: "90d" },
    domain: { startMs: END - 90 * DAY, endMs: END },
    showControls: false,
    yLabel: "Mood",
  },
  play: async ({ canvasElement }) => {
    const chart = within(canvasElement).getByRole("img", { name: /^Mood over time\. 1 point, / });
    await expect(chart).toBeVisible();
  },
};

/** Three readings (fewer than SPARSE_READINGS) still span the fetched 30-day window, and each
 *  gets a marker — with so few, the markers ARE the data. */
export const FewReadings: Story = {
  args: {
    data: [mood(20, 5, 0), mood(12, 7, 1), mood(4, 6, 2)],
    range: { preset: "30d" },
    domain: { startMs: END - 30 * DAY, endMs: END },
    showControls: false,
    yLabel: "Mood",
  },
  play: async ({ canvasElement }) => {
    const chart = within(canvasElement).getByRole("img", { name: /^Mood over time\. 3 points, / });
    await expect(chart).toBeVisible();
    const markers = [...chart.querySelectorAll("circle")].filter((c) => c.querySelector("title"));
    await expect(markers).toHaveLength(3);
  },
};

/** One typo — 260 kg among readings around 82 — squashes every ordinary reading into a line along
 *  the floor. "Focus on usual readings" fits the axis to the usual ones; the 260 is marked on the
 *  top edge and counted in a caption, never dropped. */
export const WithExtremeReading: Story = {
  args: {
    data: [82.0, 82.4, 82.6, 83.0, 82.2, 82.8, 260].map((value, i, all) => ({
      id: `w${i}`,
      member_id: "m1",
      metric_type: "weight",
      custom_metric: null,
      unit: "kg",
      measured_at: new Date(END - (all.length - 1 - i) * DAY).toISOString(),
      value,
      value2: null,
      notes: null,
      source: "manual",
    })),
    range: { preset: "14d" },
    showControls: false,
    yLabel: "Weight (kg)",
    grain: "raw",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const toggle = canvas.getByRole("button", { name: "Focus on usual readings" });
    await expect(toggle).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(toggle);
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
    await expect(canvas.getByText("Focused on usual readings: 1 reading above the axis")).toBeVisible();
  },
};
