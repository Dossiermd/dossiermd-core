import type { Meta, StoryObj } from "@storybook/react";
import { expect, fn, userEvent, within } from "storybook/test";
import { demoMembers, demoUnit, withApp } from "../../.storybook/withApp";
import type { Measurement } from "@/lib/types";
import { addDaysIso, today } from "@/lib/utils";
import type { VoiceAction, VoiceIntentOut } from "@/lib/voice";
import { VoiceReviewCard } from "./VoiceReviewCard";

// The confirm card is the reviewable heart of the voice assistant: every PROPOSED action as a
// row with its own checkbox, fields, time and person, nothing saved until confirmed. It reads
// the measurement bounds + each reading's previous value through TanStack Query, so the stories
// seed those keys (the same ones the measurement dialog uses) and never touch the network.

const PREV_WEIGHT: Measurement = {
  id: "meas_prev",
  member_id: "mem_self",
  metric_type: "weight",
  custom_metric: null,
  measured_at: `${addDaysIso(today(), -2)}T08:00:00Z`,
  value: 82,
  canonical_value:82,canonical_value2:null,canonical_unit:"kg",canonical_status:"ready",canonical_version:1,
  value2: null,
  unit: "kg",
  notes: null,
  source: "manual",
};

const meta = {
  title: "Shared/Voice review card",
  component: VoiceReviewCard,
  tags: ["autodocs"],
  args: {
    familyId: demoUnit.id,
    members: demoMembers,
    applying: false,
    onConfirm: fn(),
    onRetry: fn(),
    onReread: fn(),
  },
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["measurement-bounds"], []);
      qc.setQueryData(["measurements", demoUnit.id, "mem_self", "prev", "weight"], [PREV_WEIGHT]);
    }),
  ],
} satisfies Meta<typeof VoiceReviewCard>;

export default meta;
type Story = StoryObj<typeof meta>;

const action = (over: Partial<VoiceAction>): VoiceAction => ({
  kind: "unknown",
  confidence: 0.9,
  summary: "",
  member_id: "mem_self",
  member_name: "Jane Doe",
  candidates: [],
  journal_tags: [],
  food_items: [],
  ...over,
});
const parse = (transcript: string, actions: VoiceAction[]): VoiceIntentOut => ({
  ...actions[0],
  transcript,
  tier: "grammar",
  actions,
});

/** Two actions in one breath — each its own row, both ticked; one confirm saves both. The
 *  supplement is on Jane's list, so its person is fixed (the server 404s anyone else). */
export const MultiAction: Story = {
  args: {
    onConfirm: fn(),
    intent: parse("took my vitamin D and my weight is 82 kilos", [
      action({
        kind: "supplement",
        supplement_id: "supp_1",
        supplement_name: "Vitamin D3",
        summary: "Log Vitamin D3",
      }),
      action({ kind: "measurement", metric_type: "weight", value: 82, unit: "kg", summary: "weight 82 kg" }),
    ]),
  },
  play: async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    await expect(view.getByLabelText("Log Vitamin D3 for Jane Doe")).toBeChecked();
    await expect(view.getByLabelText("Log Weight 82 kg for Jane Doe")).toBeChecked();
    // Person is locked on the regimen-bound supplement row, editable on the reading.
    await expect(view.getAllByRole("combobox", { name: "Person" })).toHaveLength(1);
    await userEvent.click(view.getByRole("button", { name: "Confirm & save" }));
    await expect(args.onConfirm).toHaveBeenCalledTimes(1);
    const [bodies] = (args.onConfirm as ReturnType<typeof fn>).mock.calls[0];
    await expect(bodies).toHaveLength(2);
    await expect(bodies[0]).toMatchObject({ kind: "supplement", supplement_id: "supp_1", supplement_name: null });
    await expect(bodies[1]).toMatchObject({ kind: "measurement", metric_type: "weight", value: 82, unit: "kg" });
  },
};

/** A supplement that ISN'T in the regimen yet — flagged "New", with an editable name. */
export const NewSupplement: Story = {
  args: {
    intent: parse("I took some ashwagandha", [
      action({ kind: "supplement", supplement_id: null, supplement_name: "Ashwagandha" }),
    ]),
  },
};

/** A blood pressure typed the wrong way round: the soft confirm shows, the first click
 *  acknowledges it and the button becomes "Save anyway" — only THAT click saves. */
export const SwappedBloodPressure: Story = {
  args: {
    onConfirm: fn(),
    intent: parse("blood pressure 80 over 120", [
      action({
        kind: "measurement",
        confidence: 0.55,
        metric_type: "blood_pressure",
        value: 80,
        value2: 120,
        unit: "mmHg",
      }),
    ]),
  },
  play: async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    await expect(view.getByText("Low confidence — please double-check this.")).toBeVisible();
    await expect(view.getByText(/did you swap them/i)).toBeVisible();
    await userEvent.click(view.getByRole("button", { name: "Confirm & save" }));
    await expect(args.onConfirm).not.toHaveBeenCalled();
    await userEvent.click(view.getByRole("button", { name: "Save anyway" }));
    await expect(args.onConfirm).toHaveBeenCalledTimes(1);
  },
};

/** A big jump from the last weight (82 kg two days ago) — the unit-slip prompt. */
export const WeightJump: Story = {
  args: {
    intent: parse("weight 181", [action({ kind: "measurement", metric_type: "weight", value: 181, unit: "kg" })]),
  },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(view.getByText(/Did you mean 181 lb\?/)).toBeVisible();
  },
};

/** Mood, a symptom and exercise — the newer domains. */
export const MoodSymptomExercise: Story = {
  args: {
    intent: parse("feeling good, headache 6 out of 10 and I ran 5k in 28 minutes", [
      action({ kind: "journal", mood: 4, journal_tags: ["stress"] }),
      action({ kind: "symptom", symptom_kind: "headache", severity: 6, ongoing: true }),
      action({ kind: "exercise", activity_type: "running", distance_m: 5000, duration_min: 28 }),
    ]),
  },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(view.getByLabelText("Log mood 4/5 for Jane Doe")).toBeChecked();
    await expect(view.getByLabelText("Log Headache · 6/10 for Jane Doe")).toBeChecked();
    await expect(view.getByLabelText("Log Running · 5 km · 28 min for Jane Doe")).toBeChecked();
    await userEvent.click(view.getByRole("button", { name: "Remove tag stress" }));
    await expect(view.queryByRole("button", { name: "Remove tag stress" })).toBeNull();
  },
};

/** A food the catalogue doesn't know blocks the save until it's removed. */
export const FoodNotFound: Story = {
  args: {
    onConfirm: fn(),
    intent: parse("had a banana and some zorblax for breakfast", [
      action({
        kind: "food",
        meal: "breakfast",
        food_items: [
          { name: "Banana", raw_text: "a banana", quantity: 1, serving_unit: "medium", nutrients: { calories: 105 } },
          { name: "Zorblax", raw_text: "some zorblax", quantity: 1, nutrients: null },
        ],
      }),
    ]),
  },
  play: async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    await expect(view.getByText(/Not found — remove it/)).toBeVisible();
    await expect(view.getByRole("button", { name: "Confirm & save" })).toBeDisabled();
    await userEvent.click(view.getByRole("button", { name: "Remove Zorblax" }));
    await userEvent.click(view.getByRole("button", { name: "Confirm & save" }));
    const [bodies] = (args.onConfirm as ReturnType<typeof fn>).mock.calls[0];
    await expect(bodies[0]).toMatchObject({ kind: "food", meal: "breakfast" });
    await expect(bodies[0].food_items).toHaveLength(1);
  },
};

/** A deliberate refusal — the card says the server's summary and offers only "Try again". */
export const Negated: Story = {
  args: {
    intent: parse("I didn't take my metformin", [
      action({
        kind: "unknown",
        confidence: 0,
        reason: "negated",
        summary: "Sounds like you didn't take it — nothing to log.",
      }),
    ]),
  },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(view.getByText("Sounds like you didn't take it — nothing to log.")).toBeVisible();
    await expect(view.queryByRole("button", { name: "Confirm & save" })).toBeNull();
    await expect(view.getByRole("button", { name: "Try again" })).toBeVisible();
  },
};

/** Nothing loggable and no summary — the fallback phrasing hint. */
export const NotRecognised: Story = {
  args: {
    intent: parse("what's the weather like", [action({ kind: "unknown", confidence: 0 })]),
  },
};

/** A spoken time outside the 30-day window is blocked on the card, before the server. */
export const TooFarBack: Story = {
  args: {
    intent: parse("slept badly and had 2 glasses of water on the 1st", [
      action({
        kind: "water",
        metric_type: "other",
        custom_metric: "hydration",
        value: 500,
        unit: "ml",
        occurred_at: `${addDaysIso(today(), -40)}T12:00:00Z`,
      }),
    ]),
  },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(view.getByText(/from the last 30 days/)).toBeVisible();
    await expect(view.getByRole("button", { name: "Confirm & save" })).toBeDisabled();
  },
};
