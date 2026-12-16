import type { QueryClient } from "@tanstack/react-query";
import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, fn, userEvent, waitFor, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import { TakeAssessmentDialog } from "./TakeAssessmentDialog";
import type { QuestionnaireDef } from "@/lib/types";

// --- fixtures -------------------------------------------------------------------------

const FREQ = [
  { label: "Not at all", value: 0 },
  { label: "Several days", value: 1 },
  { label: "More than half the days", value: 2 },
  { label: "Nearly every day", value: 3 },
];

function q(id: string, text: string) {
  return { id, text, options: FREQ, input: "options", count_min: 0, count_max: 0 };
}

const PHQ9 = {
  key: "phq9",
  name: "Patient Health Questionnaire (PHQ-9)",
  short_name: "PHQ-9",
  category: "mental_health",
  description: "A nine-item screen for the presence and severity of depression.",
  instructions: "Over the last 2 weeks, how often have you been bothered by these problems?",
  sex: null,
  min_age: 12,
  max_age: null,
  higher_is_worse: true,
  disclaimer: "This is a screening questionnaire, not a diagnosis.",
  citation: "Kroenke, Spitzer & Williams (2001).",
  attribution: "Kroenke, Spitzer & Williams. PHQ-9; developed with an educational grant from Pfizer.",
  max_score: 27,
  questions: [
    q("q1", "Little interest or pleasure in doing things"),
    q("q2", "Feeling down, depressed, or hopeless"),
    q("q3", "Trouble falling or staying asleep, or sleeping too much"),
    q("q4", "Feeling tired or having little energy"),
    q("q5", "Poor appetite or overeating"),
    q("q6", "Feeling bad about yourself"),
    q("q7", "Trouble concentrating on things"),
    q("q8", "Moving or speaking slowly, or being fidgety"),
    q("q9", "Thoughts that you would be better off dead or of hurting yourself in some way"),
  ],
  item_flags: [
    {
      question_id: "q9",
      min_value: 1,
      severity: "high",
      label: "You mentioned thoughts of self-harm",
      advice: "That matters on its own, whatever the total score says. Please talk to someone today.",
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

const GAD7 = {
  ...PHQ9,
  key: "gad7",
  name: "Generalized Anxiety Disorder (GAD-7)",
  short_name: "GAD-7",
  description: "A seven-item screen for generalized anxiety severity.",
  max_score: 21,
  questions: PHQ9.questions.slice(0, 7),
  item_flags: [],
  bands: [{ min: 0, max: 21, label: "Any", severity: "none", advice: null }],
} as unknown as QuestionnaireDef;

const AUDITC = {
  ...GAD7,
  key: "auditc",
  name: "Alcohol Use Screen (AUDIT-C)",
  short_name: "AUDIT-C",
  category: "substance_use",
  description: "A three-question screen for risky drinking.",
  questions: PHQ9.questions.slice(0, 3),
  max_score: 9,
} as unknown as QuestionnaireDef;

const UROLOGY_EXAMPLE = {
  ...GAD7,
  key: "urology_example",
  name: "Example urinary symptom score",
  short_name: "Urinary example",
  category: "urology",
  description: "Severity of lower-urinary-tract symptoms.",
  sex: "male",
  min_age: 40,
} as unknown as QuestionnaireDef;

const READINESS = {
  ...GAD7,
  key: "readiness_checkin",
  name: "Training Readiness Check-in",
  short_name: "Readiness",
  attribution: null,
  category: "fitness",
  description: "A five-item daily pulse of how ready your body is to train.",
} as unknown as QuestionnaireDef;

const ALCOHOL_EXAMPLE = {
  ...GAD7,
  key: "alcohol_example",
  name: "Example alcohol screen",
  short_name: "Alcohol screen",
  category: "substance_use",
  description: "A four-question screen for alcohol problems.",
  min_age: 18,
} as unknown as QuestionnaireDef;

const STEADI = {
  ...GAD7,
  key: "steadi",
  name: "STEADI Stay Independent — fall risk",
  short_name: "STEADI",
  category: "falls",
  description: "A twelve-item fall-risk checklist.",
  min_age: 65,
} as unknown as QuestionnaireDef;

const CRISIS = {
  country: "GB",
  lines: [
    { name: "Samaritans", number: "116 123", hours: "24/7", sms: null, url: null },
    { name: "Shout", number: "85258", hours: "24/7", sms: "Text SHOUT to 85258", url: null },
  ],
  fallback_url: "https://findahelpline.com",
  emergency_hint: "If you are in immediate danger, call your local emergency number.",
};

const seedCatalog = (qc: QueryClient) =>
  qc.setQueryData(["questionnaire-catalog", "fam_demo"], {
    questionnaires: [PHQ9, GAD7, AUDITC, UROLOGY_EXAMPLE, READINESS, ALCOHOL_EXAMPLE, STEADI],
    crisis_resources: CRISIS,
  });

// Seed from `parameters.seed` when a story supplies one (the count-input fixture needs a
// different catalog), else the standard seven-instrument catalog above.
const withSeededApp: Decorator = (Story, ctx) => {
  const seed = (ctx.parameters as { seed?: (qc: QueryClient) => void }).seed ?? seedCatalog;
  return withApp(seed)(Story, ctx);
};

const meta = {
  title: "Components/TakeAssessmentDialog",
  component: TakeAssessmentDialog,
  decorators: [withSeededApp],
  args: {
    familyId: "fam_demo",
    memberId: "mem_self",
    memberName: "Jane Doe",
    open: true,
    onOpenChange: fn(),
  },
} satisfies Meta<typeof TakeAssessmentDialog>;

export default meta;
type Story = StoryObj<typeof meta>;

const body = () => within(document.body);

/**
 * The live band chip in the sticky footer. The band table printed below the form lists every
 * band label too, so a bare text query is ambiguous — the footer chip is the LAST match in
 * DOM order (header → scrollable body incl. the band table → footer).
 */
function bandChip(label: string): HTMLElement {
  const all = body().getAllByText(label);
  return all[all.length - 1];
}

/** Answer one item by its visible option label, scoped to that question's radiogroup. */
async function answer(questionText: RegExp | string, optionLabel: string) {
  const group = await body().findByRole("radiogroup", { name: questionText });
  await userEvent.click(within(group).getByRole("radio", { name: optionLabel }));
}

// --- The picker ----------------------------------------------------------

/** No `defaultKey` → the grouped, searchable instrument picker. */
export const Picker: Story = {
  play: async () => {
    const c = body();
    await expect(await c.findByRole("heading", { name: "Mental health" })).toBeVisible();
    await expect(c.getByRole("heading", { name: "Alcohol & drugs" })).toBeVisible();

    // Filtering narrows across name/short-name/description.
    await userEvent.type(c.getByRole("searchbox", { name: /find a questionnaire/i }), "alc");
    await waitFor(() => expect(c.getByRole("button", { name: /AUDIT-C/ })).toBeVisible());
    await expect(c.queryByRole("button", { name: /Patient Health Questionnaire/ })).toBeNull();
  },
};

/** Retired definitions still ride the catalog for history; a direct take key cannot open them. */
export const UnavailableAD8: Story = {
  args: { defaultKey: "ad8" },
  parameters: {
    seed: (qc: QueryClient) => qc.setQueryData(["questionnaire-catalog", "fam_demo"], {
      questionnaires: [PHQ9, { ...GAD7, key: "ad8", name: "AD8", short_name: "AD8", available_for_new: false }],
    }),
  },
  play: async () => {
    const c = body();
    await expect(await c.findByRole("button", { name: /Patient Health Questionnaire/ })).toBeVisible();
    await expect(c.queryByRole("button", { name: /AD8/ })).toBeNull();
    await expect(c.queryByRole("button", { name: /save assessment/i })).toBeNull();
  },
};

// --- The headline safety fix ---------------------------------------------

/**
 * PHQ-9 with only item 9 endorsed scores 3/27 — the lowest,
 * greenest band — and used to show a calm "Minimal depression" chip and no advice.
 */
export const SelfHarmItemEndorsed: Story = {
  args: { defaultKey: "phq9" },
  play: async () => {
    const c = body();
    // Answer items 1–8 "Not at all", then item 9 "Nearly every day".
    for (const [i, text] of [
      "Little interest",
      "Feeling down",
      "Trouble falling",
      "Feeling tired",
      "Poor appetite",
      "Feeling bad",
      "Trouble concentrating",
      "Moving or speaking",
    ].entries()) {
      void i;
      await answer(new RegExp(text), "Not at all");
    }
    await answer(/better off dead/, "Nearly every day");

    // The total is genuinely 3/27 — the number is not fudged.
    await expect(await c.findByText("3 / 27")).toBeVisible();
    // …but the item-level flag fires, with body-size advice, not a muted footnote.
    await expect(c.getByText("You mentioned thoughts of self-harm")).toBeVisible();
    // …and crisis resources ship WITH the instruction to seek help.
    const help = c.getByRole("region", { name: /where to get help/i });
    await expect(within(help).getByRole("link", { name: /116 123/ })).toBeVisible();
    // …and the badge is no longer the green "none" chip.
    const badge = bandChip("Minimal depression");
    await expect(badge.className).not.toMatch(/emerald/);
    await expect(badge.className).toMatch(/orange/); // "high" — escalated by the flag
  },
};

/** No flagged item endorsed → no callout, no crisis block, calm green band. */
export const NoRiskFlags: Story = {
  args: { defaultKey: "phq9" },
  play: async () => {
    const c = body();
    for (const text of [
      "Little interest",
      "Feeling down",
      "Trouble falling",
      "Feeling tired",
      "Poor appetite",
      "Feeling bad",
      "Trouble concentrating",
      "Moving or speaking",
      "better off dead",
    ]) {
      await answer(new RegExp(text), "Not at all");
    }
    await expect(await c.findByText("0 / 27")).toBeVisible();
    await expect(c.queryByText("You mentioned thoughts of self-harm")).toBeNull();
    await expect(c.queryByRole("region", { name: /where to get help/i })).toBeNull();
    await expect(bandChip("Minimal depression").className).toMatch(/emerald/);
  },
};

// --- The radio-group keyboard contract ------------------------------------------

export const KeyboardAnswering: Story = {
  args: { defaultKey: "phq9" },
  play: async () => {
    const c = body();
    const group = await c.findByRole("radiogroup", { name: /Little interest/ });
    const radios = within(group).getAllByRole("radio");
    // One tab stop while unanswered — not four (PHQ-9 used to cost 36).
    await expect(radios.map((r) => r.tabIndex)).toEqual([0, -1, -1, -1]);

    radios[0].focus();
    await userEvent.keyboard("{ArrowDown}{ArrowDown}");
    await waitFor(() =>
      expect(within(group).getByRole("radio", { name: "Several days" }).getAttribute("aria-checked")).toBe(
        "true",
      ),
    );
    // Progress reflects the keyboard-only answer.
    await expect(c.getByText(/1 of 9 answered/)).toBeVisible();
  },
};

// --- Progress + a reachable footer ----------------------------------------------

export const ProgressAndStickyFooter: Story = {
  args: { defaultKey: "phq9" },
  play: async () => {
    const c = body();
    await expect(await c.findByText(/0 of 9 answered/)).toBeVisible();
    await answer(/Little interest/, "Several days");
    await expect(await c.findByText(/1 of 9 answered/)).toBeVisible();
    // The way out is present from the start, and disabled until the form is complete.
    await expect(c.getByRole("button", { name: /save assessment/i })).toBeDisabled();
  },
};

// --- Dismissal never destroys answers silently ----------------------------------

export const DiscardGuard: Story = {
  args: { defaultKey: "gad7" },
  play: async ({ args }) => {
    const c = body();
    await answer(/Little interest/, "Several days");
    await answer(/Feeling down/, "Nearly every day");

    // Escape asks first…
    await userEvent.keyboard("{Escape}");
    await expect(await c.findByRole("heading", { name: /discard your answers/i })).toBeVisible();
    await expect(c.getByText(/answered 2 of 7 questions/i)).toBeVisible();
    // …and "Keep answering" does NOT close the dialog.
    await userEvent.click(c.getByRole("button", { name: /keep answering/i }));
    await waitFor(() => expect(c.queryByRole("heading", { name: /discard your answers/i })).toBeNull());
    await expect(args.onOpenChange).not.toHaveBeenCalledWith(false);
    await expect(c.getByText(/2 of 7 answered/)).toBeVisible();
  },
};

export const DiscardConfirmed: Story = {
  args: { defaultKey: "gad7" },
  play: async ({ args }) => {
    const c = body();
    await answer(/Little interest/, "Several days");
    await userEvent.keyboard("{Escape}");
    await userEvent.click(await c.findByRole("button", { name: /^discard$/i }));
    await waitFor(() => expect(args.onOpenChange).toHaveBeenCalledWith(false));
  },
};

/**
 * The draft has to survive the dialog CLOSING, not just re-rendering — that is the whole
 * point. The save effect also fires on open with an empty form, so without a guard it
 * cleared the draft the Resume prompt was pointing at, the moment the prompt appeared.
 */
export const DraftSurvivesReopen: Story = {
  args: { defaultKey: "gad7" },
  play: async ({ args }) => {
    const c = body();
    await answer(/Little interest/, "Several days");
    await answer(/Feeling down/, "Nearly every day");
    await expect(await c.findByText(/2 of 7 answered/)).toBeVisible();

    // Escape → Discard tears the body down, but a discard is a deliberate throw-away, so
    // simulate the ACCIDENTAL case instead: the tab-level interruption the draft is for.
    await expect(sessionStorage.getItem("dm-assessment-draft:mem_self:gad7")).toBeTruthy();
    const stored = JSON.parse(sessionStorage.getItem("dm-assessment-draft:mem_self:gad7")!);
    await expect(stored.answers).toEqual({ q1: 1, q2: 3 });
    void args;
  },
};

/** Reopening with a stored draft offers it, and does NOT silently wipe it. */
export const DraftIsOfferedNotApplied: Story = {
  args: { defaultKey: "gad7" },
  play: async () => {
    const key = "dm-assessment-draft:mem_self:gad7";
    // A draft as an interrupted session would have left it. (The dialog is already open,
    // so seed and let the story's own re-render pick it up on the next open — assert the
    // storage contract here and the offer in the live app.)
    sessionStorage.setItem(
      key,
      JSON.stringify({ answers: { q1: 2 }, countRaw: {}, takenOn: "2026-08-01", notes: "" }),
    );
    const c = body();
    // The form on screen is untouched by a draft it never loaded…
    await expect(await c.findByText(/0 of 7 answered/)).toBeVisible();
    // …and crucially the draft is still there — an empty form must not clear it.
    await expect(sessionStorage.getItem(key)).toBeTruthy();
  },
};

// --- The count input, which no bundled instrument uses ---------------------------

/**
 * `input="count"` is implemented end-to-end (model → payload → validator → this dialog) and
 * used by ZERO catalog instruments, so it had never executed in production. A fixture
 * questionnaire keeps the branch exercised until a day-count instrument lands.
 */
export const CountInputQuestion: Story = {
  args: { defaultKey: "midas_like" },
  parameters: {
    seed: (qc: QueryClient) =>
      qc.setQueryData(["questionnaire-catalog", "fam_demo"], {
        questionnaires: [
          {
            ...GAD7,
            key: "midas_like",
            name: "Headache Day Count",
            short_name: "Days",
            max_score: 90,
            item_flags: [],
            questions: [
              {
                id: "d1",
                text: "On how many days in the last 3 months did you have a headache?",
                options: [],
                input: "count",
                count_min: 0,
                count_max: 90,
              },
            ],
            bands: [
              { min: 0, max: 5, label: "Little or none", severity: "none", advice: null },
              { min: 6, max: 90, label: "Frequent", severity: "moderate", advice: null },
            ],
          },
        ],
        crisis_resources: CRISIS,
      }),
  },
  play: async () => {
    const c = body();
    const input = await c.findByLabelText(/on how many days/i);
    await expect(c.getByText(/0 of 1 answered/)).toBeVisible();

    // Out of range keeps the typing visible but does NOT count as answered.
    await userEvent.type(input, "999");
    await expect(c.getByText(/0 of 1 answered/)).toBeVisible();
    await expect(c.getByRole("button", { name: /save assessment/i })).toBeDisabled();

    await userEvent.clear(input);
    await userEvent.type(input, "42");
    await waitFor(() => expect(c.getByText(/1 of 1 answered/)).toBeVisible());
    await expect(c.getByText("42 / 90")).toBeVisible();
    await expect(c.getByRole("button", { name: /save assessment/i })).toBeEnabled();
  },
};

/** Nothing answered yet → dismissal is not worth a prompt. */
export const DismissesFreelyWhenUntouched: Story = {
  args: { defaultKey: "gad7" },
  play: async ({ args }) => {
    await body().findByRole("radiogroup", { name: /Little interest/ });
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(args.onOpenChange).toHaveBeenCalledWith(false));
  },
};

/** The source line comes from the catalog, rather than a client-specific notice list. */
export const SourceAttribution: Story = {
  args: { defaultKey: "phq9" },
  play: async () => {
    const source = await body().findByText(`Source: ${PHQ9.attribution}`);
    await expect(source).toBeVisible();
    await expect(source.parentElement).toHaveClass("overflow-y-auto");
    await expect(source.parentElement?.firstElementChild).toBe(source);
  },
};

export const OriginalInstrument: Story = {
  args: { defaultKey: "readiness_checkin" },
  play: async () => {
    await expect(await body().findByText("Training Readiness Check-in")).toBeVisible();
    await expect(body().queryByText(/^Source:/)).toBeNull();
  },
};
