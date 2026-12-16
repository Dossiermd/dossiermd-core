import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { PageVerdict, verdictToneForSeverity, type VerdictTone } from "./PageVerdict";
import { LoadGauge } from "./exercise/LoadGauge";
import { Button } from "./ui/button";

// The shared "this page's headline finding" band, extracted from the Exercise hero so Sleep,
// Nutrition and Labs can each open with a verdict instead of a title + an Add button.
//
// It is presentational and provider-free, so the stories exercise it directly. Every story renders
// inside a mock page shell (an <h1>, exactly as PageHeader supplies in the real app) because the
// band's heading level is essential: the verdict is an <h2> UNDER the page title, and axe's
// heading-order / page-has-heading-one only mean anything with that context present.
const meta = {
  title: "Shared/Page verdict",
  component: PageVerdict,
  tags: ["autodocs"],
  parameters: { layout: "fullscreen" },
  decorators: [
    (Story) => (
      <div className="bg-background p-6">
        <h1 className="mb-6 font-serif text-[34px] font-medium leading-tight tracking-tight">
          Sleep
        </h1>
        <Story />
      </div>
    ),
  ],
  args: {
    eyebrow: "Last 30 nights",
    tone: "good",
    headline: "Consistent sleeper — 7h 32m average.",
    detail: "You're within half an hour of your usual bedtime on 24 of the last 30 nights.",
    metrics: [
      { label: "Average", value: "7h 32m" },
      { label: "Quality", value: "81", hint: "/ 100" },
      { label: "Nights logged", value: "28 / 30" },
    ],
  },
} satisfies Meta<typeof PageVerdict>;

export default meta;
type Story = StoryObj<typeof meta>;

/**
 * The canonical shape: small-caps window, a one-sentence verdict, the evidence under it, and the
 * key figures as a hairline index to the right.
 */
export const Good: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The verdict is an h2 beneath the page's own h1 — a summary OF the page, not a rival title.
    await expect(
      canvas.getByRole("heading", { level: 2, name: /consistent sleeper/i }),
    ).toBeVisible();
    // …and it names the landmark, so a screen reader announces the finding on entry.
    await expect(canvas.getByRole("region", { name: /consistent sleeper/i })).toBeInTheDocument();
    // Colour is never the carrier: the finding is legible with the palette switched off.
    await expect(canvas.getByText(/7h 32m average/i)).toBeVisible();
  },
};

const TONE_EXAMPLES: { tone: VerdictTone; eyebrow: string; headline: string; detail: string }[] = [
  {
    tone: "good",
    eyebrow: "Last 30 nights",
    headline: "Consistent sleeper — 7h 32m average.",
    detail: "Within half an hour of your usual bedtime on 24 of the last 30 nights.",
  },
  {
    tone: "watch",
    eyebrow: "This week",
    headline: "Protein's been light — 12g under target most days.",
    detail: "5 of the last 7 days landed below your 110g goal.",
  },
  {
    tone: "attention",
    eyebrow: "Last panel · 14 Jun",
    headline: "Three analytes came back outside their reference range.",
    detail: "HbA1c, LDL cholesterol and ALT are all flagged high.",
  },
  {
    tone: "urgent",
    eyebrow: "Last panel · 14 Jun",
    headline: "Potassium is flagged critical — 6.4 mmol/L.",
    detail: "Reference range is 3.5–5.1 mmol/L. Worth a call today.",
  },
  {
    tone: "neutral",
    eyebrow: "Last 30 nights",
    headline: "Not enough nights logged to call it yet.",
    detail: "3 of the last 30 nights have an entry. A week's worth gives a trend.",
  },
];

/**
 * The escalation ramp: sage → ochre → clay → destructive, plus steel for "nothing to conclude".
 * Each headline states its finding in words, so the column reads identically in greyscale — the
 * tone rail and dot are reinforcement, never the message.
 */
export const Tones: Story = {
  render: () => (
    <div className="space-y-4">
      {TONE_EXAMPLES.map((t) => (
        <PageVerdict key={t.tone} {...t} />
      ))}
    </div>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // Five bands, five sentences — one heading each, all at the same level.
    await expect(canvas.getAllByRole("heading", { level: 2 })).toHaveLength(5);
    await expect(canvas.getByText(/flagged critical/i)).toBeVisible();
  },
};

/**
 * `verdictToneForSeverity` maps the signal sweep's vocabulary onto the band's, so a page leading
 * with its worst `Signal` doesn't invent a second one. `info` → `neutral` is the only rename.
 */
export const FromSignalSeverity: Story = {
  render: () => (
    <PageVerdict
      tone={verdictToneForSeverity("attention")}
      eyebrow="Worth a look"
      headline="Blood pressure is above range on 6 of the last 10 readings."
      detail="Averaging 148/92 over the past fortnight, against a 140/90 band."
      metrics={[
        { label: "Average", value: "148 / 92" },
        { label: "In range", value: "40", hint: "%" },
      ]}
    />
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("heading", { level: 2 })).toHaveTextContent(/above range/i);
  },
};

/** The minimum viable verdict: a sentence and nothing else. A page with one number worth stating
 *  shouldn't have to manufacture an index to use the band. */
export const HeadlineOnly: Story = {
  args: {
    eyebrow: undefined,
    detail: undefined,
    metrics: undefined,
    tone: "neutral",
    headline: "Nothing logged yet — add a night to start the trend.",
  },
};

/** Headline + evidence, no figures — the shape Labs uses when the finding is qualitative. */
export const WithoutMetrics: Story = {
  args: {
    metrics: undefined,
    tone: "watch",
    eyebrow: "Last 14 nights",
    headline: "Bedtime has drifted about 50 minutes later.",
    detail: "Wake time hasn't moved, so the shift is coming straight out of total sleep.",
  },
};

/** The top-right action slot. Style the control for the ink surface — the band is a fixed dark
 *  panel in every theme, so a default `outline` button (card surface) would fight it. */
export const WithAction: Story = {
  args: {
    action: (
      <Button
        variant="outline"
        size="sm"
        className="border-white/25 bg-transparent text-[hsl(40_30%_92%)] hover:bg-white/10 hover:text-white"
      >
        Log a night
      </Button>
    ),
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("button", { name: /log a night/i })).toBeVisible();
  },
};

/**
 * Wrapping under pressure: an over-long headline, a four-item index and a 360px column — the band
 * must wrap the sentence, drop the index below it, and never scroll sideways.
 */
export const LongHeadline: Story = {
  render: () => (
    <div className="max-w-[360px]">
      <PageVerdict
        tone="attention"
        eyebrow="Last 90 nights · all household members"
        headline="Sleep has been fragmented on most nights this quarter — an average of 3.4 awakenings and 41 minutes awake after first falling asleep."
        detail="That's up from 1.9 awakenings over the previous quarter, and it tracks with the later bedtimes logged since March."
        metrics={[
          { label: "Average", value: "6h 04m" },
          { label: "Awakenings", value: "3.4", hint: "/ night" },
          { label: "Awake after onset", value: "41m" },
          { label: "Nights logged", value: "76 / 90" },
        ]}
      />
    </div>
  ),
};

/**
 * The `children` slot — the escape hatch that let this be extracted at all. Exercise's hero is
 * exactly this band plus its acute:chronic {@link LoadGauge}, so the component never has to learn
 * what a training load is.
 */
export const WithInstrument: Story = {
  render: () => (
    <PageVerdict
      tone="good"
      eyebrow="This week"
      headline="Load's balanced — a good week to push."
      metrics={[
        { label: "Workouts", value: "3 / 7" },
        { label: "Volume", value: "8,510", hint: "kg" },
        { label: "Distance", value: "11.83", hint: "km" },
      ]}
    >
      <LoadGauge ratio={0.87} building={false} tone="dark" className="max-w-sm" />
    </PageVerdict>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The gauge brings its own text alternative (role="img" + aria-label) — a chart in the band
    // still has to be describable.
    await expect(canvas.getByRole("img", { name: /acute to chronic training load/i })).toBeVisible();
  },
};
