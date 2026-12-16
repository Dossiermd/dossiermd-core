import type { QueryClient } from "@tanstack/react-query";
import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AssessmentsPage } from "./AssessmentsPage";
import { today } from "@/lib/utils";
import type { Assessment, QuestionnaireDef } from "@/lib/types";

/**
 * AssessmentsPage reads the global active-person via useMemberRoute → useActiveMember, which
 * throws outside an ActiveMemberProvider, and every data access goes through TanStack Query.
 *
 * The seed is read from `parameters.seed` rather than baked into the meta's decorator, so each
 * story can supply its OWN query-cache fixture (empty state, populated, multi-take trend)
 * while still being wrapped in the right provider order: withApp (Auth/Unit/Query/Router)
 * OUTSIDE, ActiveMemberProvider inside.
 */
const withSeededApp: Decorator = (Story, ctx) => {
  const seed = (ctx.parameters as { seed?: (qc: QueryClient) => void }).seed;
  const Inner = () => (
    <ActiveMemberProvider>
      <Story />
    </ActiveMemberProvider>
  );
  return withApp(seed)(Inner, ctx);
};

// --- fixtures -------------------------------------------------------------------------

const FREQ = [
  { label: "Not at all", value: 0 },
  { label: "Several days", value: 1 },
  { label: "More than half the days", value: 2 },
  { label: "Nearly every day", value: 3 },
];

const PHQ9 = {
  key: "phq9",
  name: "Patient Health Questionnaire (PHQ-9)",
  short_name: "PHQ-9",
  category: "mental_health",
  description: "A nine-item screen for the presence and severity of depression.",
  instructions: "Over the last 2 weeks…",
  sex: null,
  min_age: 12,
  max_age: null,
  higher_is_worse: true,
  disclaimer: "Screening, not a diagnosis.",
  citation: "Kroenke, Spitzer & Williams (2001).",
  max_score: 27,
  questions: [
    "Little interest or pleasure in doing things",
    "Feeling down, depressed, or hopeless",
    "Trouble falling or staying asleep, or sleeping too much",
    "Feeling tired or having little energy",
    "Poor appetite or overeating",
    "Feeling bad about yourself",
    "Trouble concentrating on things",
    "Moving or speaking slowly, or being fidgety",
    "Thoughts that you would be better off dead or of hurting yourself in some way",
  ].map((text, i) => ({
    id: `q${i + 1}`,
    text,
    options: FREQ,
    input: "options",
    count_min: 0,
    count_max: 0,
  })),
  item_flags: [
    {
      question_id: "q9",
      min_value: 1,
      severity: "high",
      label: "You mentioned thoughts of self-harm",
      advice: "That matters on its own, whatever the total score says.",
      crisis: true,
    },
  ],
  bands: [
    { min: 0, max: 4, label: "Minimal depression", severity: "none", advice: null },
    { min: 5, max: 9, label: "Mild depression", severity: "low", advice: null },
    { min: 10, max: 14, label: "Moderate depression", severity: "moderate", advice: null },
    { min: 15, max: 19, label: "Moderately severe depression", severity: "high", advice: null },
    { min: 20, max: 27, label: "Severe depression", severity: "severe", advice: null },
  ],
} as unknown as QuestionnaireDef;

const CRISIS = {
  country: "GB",
  lines: [{ name: "Samaritans", number: "116 123", hours: "24/7", sms: null, url: null }],
  fallback_url: "https://findahelpline.com",
  emergency_hint: "If you are in immediate danger, call your local emergency number.",
};

const CATALOG = { questionnaires: [PHQ9], crisis_resources: CRISIS };

function take(over: Partial<Assessment> & { id: string; taken_on: string; score: number }): Assessment {
  const answers = Object.fromEntries(PHQ9.questions.map((q) => [q.id, 0]));
  return {
    member_id: "mem_self",
    questionnaire_key: "phq9",
    max_score: 27,
    interpretation: "Minimal depression",
    severity: "none",
    band_severity: "none",
    flags: [],
    answers,
    notes: null,
    created_at: `${over.taken_on}T12:00:00Z`,
    ...over,
  } as Assessment;
}

/** Three monthly takes — the shape the app's own re-take cadences produce. */
const TREND: Assessment[] = [
  take({
    id: "a3",
    taken_on: "2026-08-15",
    score: 7,
    interpretation: "Mild depression",
    severity: "low",
    band_severity: "low",
    answers: { ...Object.fromEntries(PHQ9.questions.map((q) => [q.id, 1])), q8: 0, q9: 0 },
  }),
  take({
    id: "a2",
    taken_on: "2026-07-15",
    score: 14,
    interpretation: "Moderate depression",
    severity: "moderate",
    band_severity: "moderate",
    answers: { ...Object.fromEntries(PHQ9.questions.map((q) => [q.id, 2])), q9: 0 },
  }),
  take({
    id: "a1",
    taken_on: "2026-06-15",
    score: 21,
    interpretation: "Severe depression",
    severity: "severe",
    band_severity: "severe",
    answers: Object.fromEntries(PHQ9.questions.map((q) => [q.id, 3])),
  }),
];

/** The audit's headline case, as STORED: score 3, band "none", escalated to "high". */
const FLAGGED: Assessment[] = [
  take({
    id: "af",
    taken_on: "2026-08-20",
    score: 3,
    interpretation: "Minimal depression",
    severity: "high",
    band_severity: "none",
    answers: { ...Object.fromEntries(PHQ9.questions.map((q) => [q.id, 0])), q9: 3 },
    flags: [
      {
        question_id: "q9",
        severity: "high",
        label: "You mentioned thoughts of self-harm",
        advice: "That matters on its own, whatever the total score says.",
        crisis: true,
      },
    ],
  }),
];

const seed = (assessments: Assessment[]) => (qc: QueryClient) => {
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["questionnaire-catalog", "fam_demo"], CATALOG);
  qc.setQueryData(["assessments", "fam_demo", "mem_self"], assessments);
  // The mood card keys on the user's own "today", so use the same helper it does.
  qc.setQueryData(["measurements", "fam_demo", "mem_self", "mood", today()], []);
};

const meta = {
  title: "Pages/Assessments",
  component: AssessmentsPage,
  parameters: pageParameters,
  decorators: [withSeededApp],
} satisfies Meta<typeof AssessmentsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

// --- empty state ----------------------------------------------------------------------

/** Unseeded: no members, no catalog → the first-run empty state. */
export const Default: Story = {};

/** The empty state offers a way in, instead of pointing at the page header. */
export const EmptyWithCallToAction: Story = {
  parameters: {
    seed: (qc: QueryClient) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["questionnaire-catalog", "fam_demo"], CATALOG);
      qc.setQueryData(["assessments", "fam_demo", "mem_self"], []);
    },
  },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(await c.findByText(/no assessments yet/i)).toBeVisible();
    await expect(
      await c.findByRole("button", { name: /take your first questionnaire/i }),
    ).toBeVisible();
  },
};

// --- populated ------------------------------------------------------------------------

/** Every take is plotted on the instrument's own scale, with its bands. */
export const MonthlyTrend: Story = {
  parameters: { seed: seed(TREND) },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(await c.findByText("Patient Health Questionnaire (PHQ-9)")).toBeVisible();

    // The chart shows ALL three monthly takes on first render — a 14-day default window
    // could never hold more than one, because the app's cadences start at a month.
    const chart = await c.findByRole("img", { name: /PHQ-9 over time/i });
    await waitFor(() =>
      expect(chart.querySelectorAll("circle[r='3.5']").length).toBeGreaterThanOrEqual(3),
    );
    // The instrument's five bands are shaded and named, so a score means something.
    const bandTitles = [...chart.querySelectorAll("rect > title")].map((t) => t.textContent);
    await expect(bandTitles).toHaveLength(5);
    await expect(bandTitles).toContain("20–27: Severe depression");
    await expect(bandTitles).toContain("0–4: Minimal depression");
    // The series is named from the catalog, not mangled by the custom-metric humaniser.
    await expect(c.queryByText("Phq 9")).toBeNull();
  },
};

/** The stored result carries its flag, and the badge is not green. */
export const StoredSelfHarmFlag: Story = {
  parameters: { seed: seed(FLAGGED) },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    // The score is unchanged — 3/27, "Minimal depression".
    await expect(await c.findByText("Minimal depression")).toBeVisible();
    await expect(c.getByText("Minimal depression").className).not.toMatch(/emerald/);
    // The flag and the resources travel with the record, not just the moment of answering.
    await expect(c.getByText("You mentioned thoughts of self-harm")).toBeVisible();
    const help = c.getByRole("region", { name: /where to get help/i });
    await expect(within(help).getByRole("link", { name: /116 123/ })).toBeVisible();
  },
};

/** Delete asks first, and Cancel leaves the row alone. */
export const DeleteAsksFirst: Story = {
  parameters: { seed: seed(TREND) },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await userEvent.click(await c.findByRole("button", { name: /history \(3\)/i }));
    const del = await c.findAllByRole("button", { name: /^Delete PHQ-9 from/ });
    await expect(del).toHaveLength(3);

    await userEvent.click(del[0]);
    const dialog = within(document.body);
    await expect(await dialog.findByRole("heading", { name: /delete assessment\?/i })).toBeVisible();
    await expect(dialog.getByText(/this will remove the PHQ-9 taken on/i)).toBeVisible();

    await userEvent.click(dialog.getByRole("button", { name: /cancel/i }));
    await waitFor(() =>
      expect(dialog.queryByRole("heading", { name: /delete assessment\?/i })).toBeNull(),
    );
    // Nothing was destroyed.
    await expect(await c.findAllByRole("button", { name: /^Delete PHQ-9 from/ })).toHaveLength(3);
  },
};

/** A mistyped date is correctable without destroying the answers. */
export const EditCorrectsDateAndNote: Story = {
  parameters: { seed: seed(TREND) },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await userEvent.click(await c.findByRole("button", { name: /history \(3\)/i }));
    await userEvent.click((await c.findAllByRole("button", { name: /^Edit PHQ-9 from/ }))[0]);

    const dialog = within(document.body);
    await expect(await dialog.findByRole("heading", { name: /edit phq-9/i })).toBeVisible();
    // The score is shown but not editable — a different answer is a different take.
    await expect(dialog.getByText("7 / 27")).toBeVisible();
    await expect(dialog.queryByRole("radiogroup")).toBeNull();
    await expect(dialog.getByLabelText(/date/i)).toBeTruthy();
    await expect(dialog.getByLabelText(/notes/i)).toBeTruthy();

    await userEvent.click(dialog.getByRole("button", { name: /cancel/i }));
    await waitFor(() => expect(dialog.queryByRole("heading", { name: /edit phq-9/i })).toBeNull());
  },
};

/** The disclosures are the app's primitive, with a chevron that turns. */
export const PerQuestionTrend: Story = {
  parameters: { seed: seed(TREND) },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    const trigger = await c.findByRole("button", { name: /per-question trend/i });
    await expect(trigger.getAttribute("aria-expanded")).toBe("false");
    await userEvent.click(trigger);
    await waitFor(() => expect(trigger.getAttribute("aria-expanded")).toBe("true"));
    // The full item text is present — never truncated mid-phrase, least of all item 9.
    await expect(
      c.getByText("Thoughts that you would be better off dead or of hurting yourself in some way"),
    ).toBeVisible();
  },
};

/** Page-level framing, and a mood scale that says which way is up. */
export const DisclaimerAndMoodScales: Story = {
  parameters: { seed: seed(TREND) },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    // The page that renders "Severe depression" carries the disclaimer too.
    await expect(await c.findByText(/starting point for a conversation/i)).toBeVisible();

    // Each scale names its ends, and stress is worded the other way round.
    await expect(c.getByRole("group", { name: /Mood, 0 \(Low\) to 10 \(Great\)/ })).toBeTruthy();
    await expect(c.getByRole("group", { name: /Stress, 0 \(Calm\) to 10 \(Stressed\)/ })).toBeTruthy();
    await expect(c.getByRole("group", { name: /Energy, 0 \(Drained\) to 10 \(Energised\)/ })).toBeTruthy();
    // Every button carries its own name, so "8" is never announced bare.
    await expect(c.getByRole("button", { name: "Mood 8 of 10" })).toBeVisible();
  },
};
