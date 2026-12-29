import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { useState, type ComponentProps } from "react";
import { DoseScheduleEditor } from "@/components/DoseScheduleEditor";
import { defaultSchedule, type DoseSchedule } from "@/lib/doseSchedule";

type Props = ComponentProps<typeof DoseScheduleEditor>;

/** The editor is controlled; hold the value the way the add/edit dialogs do. */
function Controlled(props: Props) {
  const [value, setValue] = useState(props.value);
  return <DoseScheduleEditor {...props} value={value} onChange={setValue} />;
}

const BASE = defaultSchedule("Europe/London");

const meta = {
  title: "Regimen/DoseScheduleEditor",
  component: DoseScheduleEditor,
  args: { value: BASE, onChange: () => {}, idPrefix: "dse", kind: "medication" },
  render: (args) => <Controlled {...args} />,
} satisfies Meta<typeof DoseScheduleEditor>;

export default meta;
type Story = StoryObj<typeof meta>;

/** A new item: every day, one 08:00 dose, reminders off. */
export const Default: Story = {};

const SPECIFIC_DAYS: DoseSchedule = {
  ...BASE,
  pattern: "weekdays",
  weekdays: [0, 2, 4],
  slots: [
    { time: "08:00", label: "with_breakfast" },
    { time: "20:00", label: null },
  ],
  remind: true,
};

/** Mon/Wed/Fri, two times (one labelled), reminders on. */
export const SpecificDays: Story = { args: { value: SPECIFIC_DAYS } };

/** Times kept in another zone after a move, with the button that brings them to the viewer's. */
export const OtherTimeZone: Story = {
  args: { value: { ...SPECIFIC_DAYS, tz: "Australia/Sydney" } },
};

/** 21 days on, 7 off — e.g. a contraceptive pill pack. */
export const Cycle: Story = {
  args: {
    value: {
      ...BASE,
      pattern: "cycle",
      cycle_on: 21,
      cycle_off: 7,
      anchor_date: "2026-09-07",
      slots: [{ time: "20:00", label: null }],
    },
  },
};

/** No schedule: no times, no reminder switch — just the plain-language line. */
export const AsNeeded: Story = {
  args: { value: { ...BASE, pattern: "as_needed", slots: [], remind: false } },
};

/** A quick pick rewrites the times, and the live summary follows. Ends with the
 *  every-few-hours helper open, so the a11y pass covers its inputs too. */
export const Interactive: Story = {
  args: { kind: "supplement" },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const pick = canvas.getByRole("button", { name: "Twice a day" });
    await expect(pick).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(pick);
    await expect(pick).toHaveAttribute("aria-pressed", "true");
    const summary = canvasElement.querySelector('[aria-live="polite"]');
    await expect(summary?.textContent).toContain("twice a day");
    await expect(canvas.getAllByLabelText(/^Time \d+$/)).toHaveLength(2);

    const helper = canvas.getByRole("button", { name: "Every few hours…" });
    await userEvent.click(helper);
    await expect(helper).toHaveAttribute("aria-expanded", "true");
    await expect(canvas.getByLabelText("Hours between doses")).toBeInTheDocument();
  },
};


export const TwelveSlots: Story = {
  args: { value: {...BASE, pattern: "weekdays", weekdays: [0], slots: Array.from({length: 12}, (_, i) => ({time: `${String(i + 8).padStart(2, "0")}:00`, label: null}))} },
  play: async ({canvasElement}) => {
    const canvas = within(canvasElement);
    await expect(canvas.getAllByLabelText(/^Time \d+$/)).toHaveLength(12);
    await expect(canvas.getAllByLabelText(/^When \d+$/)).toHaveLength(12);
    await expect(canvas.getByLabelText("Remove the 19:00 dose")).toBeVisible();
  },
};

const STORED_CONFLICT: DoseSchedule = { ...BASE, slots: [{ time: "08:00", label: "night" }] };

/** A schedule stored with 'At night' at 08:00 opens with the review sentence and
 *  both explicit choices; opening it changes nothing. */
export const LegacyTimingReview: Story = {
  args: { value: STORED_CONFLICT, originalSchedule: STORED_CONFLICT },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Check timing: ‘At night’ is saved with 08:00.")).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Use 21:00" })).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Keep 08:00 without a label" })).toBeVisible();
  },
};

/** A time typed over a labelled slot asks rather than repairing it. */
export const PendingTimingChoice: Story = {
  args: { value: { ...BASE, slots: [{ time: "09:00", label: "night" }] } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("button", { name: "Use time only" })).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Keep label time" })).toBeVisible();
  },
};
