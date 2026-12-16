import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import type { CalendarEvent } from "@/lib/types";
import { LogMeasurementPage } from "./LogMeasurementPage";

// LogMeasurementPage reads a required /log/:eventId route param (useParams) and resolves the
// reminder from the family's events list. withApp's routePath mounts the story through a matching
// <Route> so useParams resolves to "evt_1"; we seed the events list with a measurement reminder for
// mem_self plus that member's detail so the page renders the pre-filled AddMeasurementDialog. Other
// context (Unit/Auth, useUnitRole) comes from withApp — no ActiveMemberProvider is needed here.
const event: CalendarEvent = {
  id: "evt_1",
  member_id: "mem_self",
  record_id: null,
  event_type: "measurement",
  scheduled_for: "2026-07-05",
  scheduled_time: null,
  status: "scheduled",
  completed_on: null,
  recurrence_interval: 1,
  recurrence_unit: "day",
  recurrence_weekdays: null,
  recurrence_until: null,
  recurrence_count: null,
  reminder_days_before: 0,
  title: "Log your weight",
  notes: null,
  location: null,
  metric_type: "weight",
  custom_metric: null,
  questionnaire_key: null,
  created_at: "2026-07-01T00:00:00Z",
};

const meta = {
  title: "Pages/LogMeasurement",
  component: LogMeasurementPage,
  parameters: pageParameters,
  decorators: [
    withApp(
      (qc) => {
        qc.setQueryData(["events", "fam_demo"], [event]);
        qc.setQueryData(["member", "fam_demo", "mem_self"], demoMembers[0]);
      },
      { route: "/log/evt_1", routePath: "/log/:eventId" },
    ),
  ],
} satisfies Meta<typeof LogMeasurementPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// The page opens the pre-filled AddMeasurementDialog (Radix → portal on document.body). Switching
// the metric to Blood pressure flips the form to its paired layout — revealing a Diastolic field and
// relabelling the first input "Systolic". Pure view-change (no mutation / navigation), so it's safe.
export const Interactive: Story = {
  play: async () => {
    const body = within(document.body);
    const dialog = within(await body.findByRole("dialog"));

    // The reminder's metric (weight) is single-valued — no diastolic input yet.
    expect(dialog.queryByLabelText("Diastolic")).toBeNull();

    await userEvent.selectOptions(dialog.getByLabelText("Measurement"), "blood_pressure");

    // Blood pressure is paired: a Diastolic field appears and the first input becomes "Systolic".
    expect(await dialog.findByLabelText("Diastolic")).toBeInTheDocument();
    expect(dialog.getByLabelText("Systolic")).toBeInTheDocument();
  },
};
