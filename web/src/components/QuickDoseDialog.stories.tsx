import type { QueryClient } from "@tanstack/react-query";
import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoFeatureFlags, demoMembers, demoSupplements, withApp } from "../../.storybook/withApp";
import { type DoseSchedule, todayIn } from "@/lib/doseSchedule";
import type { Supplement } from "@/lib/types";
import { addDaysIso } from "@/lib/utils";
import { QuickDoseDialog } from "./QuickDoseDialog";

// Quick add's "Log a dose": the person's tracked medications, then supplements, each with its
// schedule and where today stands. Opened (it's controlled), so it portals onto document.body.
// The list is seeded under the dialog's own query key; stories never SUBMIT — the log would hit
// the network-less harness — they exercise picking, which is what enables "Log dose". Each story
// brings its own withApp (a router can't nest, so there is no meta-level decorator).

const TWICE_DAILY: DoseSchedule = {
  pattern: "daily",
  every: 1,
  weekdays: [],
  month_day: null,
  cycle_on: null,
  cycle_off: null,
  anchor_date: "2026-09-07",
  slots: [
    { time: "08:00", label: "with_breakfast" },
    { time: "20:00", label: "with_dinner" },
  ],
  remind: true,
  tz: "Europe/London",
};

// Due or not is read from the schedule on its own day, never from `due_today`, so
// the once-a-week item takes tomorrow's weekday: "Not due today" whichever day the suite runs.
const tomorrow = addDaysIso(todayIn("Europe/London"), 1);
const NOT_TODAY = (new Date(`${tomorrow}T12:00:00Z`).getUTCDay() + 6) % 7; // 0 = Mon

const medication = (over: Partial<Supplement>): Supplement => ({
  ...demoSupplements[0],
  kind: "medication",
  brand: null,
  supplement_class: null,
  intake_timing: null,
  ...over,
});

const ITEMS: Supplement[] = [
  demoSupplements[0],
  medication({
    id: "med_metformin",
    name: "Metformin",
    dose: 500,
    dose_unit: "mg",
    form: "tablet",
    schedule: TWICE_DAILY,
    due_today: true,
    doses_today: 1,
    target_per_day: 2,
  }),
  medication({
    id: "med_alendronate",
    name: "Alendronate",
    dose: 70,
    dose_unit: "mg",
    form: "tablet",
    schedule: {
      ...TWICE_DAILY,
      pattern: "weekdays",
      weekdays: [NOT_TODAY],
      slots: [{ time: "07:00", label: "wake" }],
    },
    due_today: false,
    target_per_day: 1,
  }),
  medication({
    id: "med_salbutamol",
    name: "Salbutamol",
    dose: 2,
    dose_unit: "puffs",
    form: "inhaler",
    frequency: "as_needed",
    schedule: { ...TWICE_DAILY, pattern: "as_needed", slots: [], remind: false },
    due_today: false,
    target_per_day: null,
  }),
];

const seed = (items: Supplement[]) => (qc: QueryClient) => {
  qc.setQueryData(["feature-flags"], { ...demoFeatureFlags, medications: true, supplements: true });
  qc.setQueryData(["supplements", "fam_demo", "mem_self", "quick-dose"], items);
};

const meta = {
  title: "Regimen/QuickDoseDialog",
  component: QuickDoseDialog,
  args: {
    familyId: "fam_demo",
    members: demoMembers,
    defaultMemberId: "mem_self",
    open: true,
    onOpenChange: () => {},
  },
} satisfies Meta<typeof QuickDoseDialog>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Medications first, then supplements, each alphabetical, with today's status per row. */
export const WithItems: Story = {
  decorators: [withApp(seed(ITEMS))],
  play: async () => {
    const body = within(document.body);
    const group = await body.findByRole("radiogroup", { name: "Medications and supplements" });
    await expect(within(group).getAllByRole("radio")).toHaveLength(4);
    await expect(within(group).getByRole("radio", { name: /Metformin/ })).toHaveTextContent(
      "1 of 2 today",
    );
    await expect(within(group).getByRole("radio", { name: /Alendronate/ })).toHaveTextContent(
      "Not due today",
    );
  },
};

/** Nothing tracked: a plain empty state; the add links below it are the way forward. */
export const Empty: Story = {
  decorators: [withApp(seed([]))],
  play: async () => {
    const body = within(document.body);
    await expect(
      await body.findByRole("heading", { name: "Nothing tracked for Jane Doe yet" }),
    ).toBeVisible();
    await expect(body.getByRole("button", { name: "Add a new medication" })).toBeVisible();
    await expect(body.getByRole("button", { name: "Log dose" })).toBeDisabled();
  },
};

/** Picking a row prefills its standard dose and enables Log dose. */
export const Interactive: Story = {
  decorators: [withApp(seed(ITEMS))],
  play: async () => {
    const body = within(document.body);
    const logDose = body.getByRole("button", { name: "Log dose" });
    await expect(logDose).toBeDisabled();
    await userEvent.click(await body.findByRole("radio", { name: /Metformin/ }));
    await expect(body.getByRole("radio", { name: /Metformin/ })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    await expect(body.getByLabelText("Dose")).toHaveValue("500 mg");
    await expect(logDose).toBeEnabled();
  },
};
