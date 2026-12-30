import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoEvents, demoMembers, demoSupplements, pageParameters, withApp } from "../../.storybook/withApp";
import { isoOf, monthGridCells } from "@/components/MonthGrid";
import type { CalendarEvent } from "@/lib/types";
import { addDaysIso, today } from "@/lib/utils";
import { SchedulePage } from "./SchedulePage";

// The CalendarWidget fetches only the visible grid's window, so its events query key is
// ["events", familyId, start, end]. Replicate that window here (same clock as the widget) so
// seeded events hydrate the grid as well as the agenda's unwindowed ["events", familyId] list.
const _now = new Date();
const _cells = monthGridCells(_now.getFullYear(), _now.getMonth());
const _gridStart = isoOf(_cells[0]);
const _yearBack = addDaysIso(isoOf(_now), -366);
const evStart = _gridStart < _yearBack ? _gridStart : _yearBack;
const evEnd = isoOf(_cells[_cells.length - 1]);

const meta = {
  title: "Pages/Schedule",
  component: SchedulePage,
  parameters: pageParameters,
} satisfies Meta<typeof SchedulePage>;

export default meta;
type Story = StoryObj<typeof meta>;

// Decorators are per-story (not meta-level): DoseFlood seeds a different event list, and
// nesting a second withApp inside a meta-level one would mount a router inside a router.
const seeded = (events: CalendarEvent[]) =>
  withApp((qc) => {
    qc.setQueryData(["events", "fam_demo"], events); // the agenda
    qc.setQueryData(["events", "fam_demo", evStart, evEnd], events); // CalendarWidget (windowed)
    qc.setQueryData(["members", "fam_demo"], demoMembers);
  });

// Populated: seed the events + members lists so the agenda renders a real upcoming event.
export const Default: Story = {
  decorators: [seeded(demoEvents)],
  // The seeded upcoming appointment renders in the agenda (and the mini-calendar), so match all.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const appt = await canvas.findAllByText(/cardiology check-up/i);
    await expect(appt.length).toBeGreaterThan(0);
  },
};

// A real supplement stack: sixteen daily "Take …" reminders all due today, plus the one
// appointment. Before the routine-nudge collapse this made every day cell (and the "Today"
// agenda card) a wall of identical dose rows that buried the appointment — the regression
// this story guards. Both the agenda's grouped disclosure and the grid's summary chip must
// keep the doses out of the flat lists while leaving them one click away.
const DOSES = [
  "Vitamin D3",
  "Atorvastatin",
  "Omega-3 fish oil",
  "Magnesium",
  "Vitamin B12",
  "Zinc",
  "Iron",
  "Folate",
  "Creatine",
  "Ashwagandha",
  "CoQ10",
  "Probiotic",
  "Vitamin C",
  "Selenium",
  "Calcium",
  "Melatonin",
];
const doseReminders: CalendarEvent[] = DOSES.map((name, i) => ({
  ...demoEvents[0],
  id: `evt_dose_${i}`,
  event_type: "supplement",
  scheduled_for: today(),
  scheduled_time: "08:00",
  recurrence_interval: 1,
  recurrence_unit: "day",
  title: `Take ${name}`,
  location: null,
}));
const floodedEvents = [...demoEvents, ...doseReminders];

export const DoseFlood: Story = {
  decorators: [seeded(floodedEvents)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The appointment is still a first-class row…
    await expect((await canvas.findAllByText(/cardiology check-up/i)).length).toBeGreaterThan(0);
    // …the agenda collapses the sixteen doses behind one group…
    await expect(await canvas.findByText("Doses · 16")).toBeVisible();
    // …and each flooded day cell shows one summary chip instead of sixteen rows.
    await expect((await canvas.findAllByText("16 doses")).length).toBeGreaterThan(0);
    // Nothing lists the individual doses until the user asks for them.
    await expect(canvas.queryAllByText(/^Take /).length).toBeLessThan(3);
  },
};

// Multi-step: click the header "Add event" button (owner role → WriteGate renders it) and
// assert the AddEventDialog opens. Radix renders it in a portal, so query document.body.
// Opens only — never submits (no write hits the dead api).
export const Interactive: Story = {
  decorators: [seeded(demoEvents)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /add event/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(await within(dialog).findByText(/schedule an event/i)).toBeVisible();
  },
};

// Every reminder with its switch: one dose on, one off, a sleep reminder and a coming appointment.
export const Reminders: Story = {
  args: { variant: "reminders" },
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["events", "fam_demo", "with-off"], [
        ...demoEvents,
        {
          ...demoEvents[0],
          id: "evt_sleep",
          event_type: "sleep",
          is_reminder: true,
          scheduled_for: today(),
          scheduled_time: "22:00",
          reminder_due_at: `${addDaysIso(today(), 1)}T00:00:00Z`,
          recurrence_interval: 1,
          recurrence_unit: "day",
          title: "Log your sleep",
          location: null,
        },
        {
          ...demoEvents[0],
          id: "evt_weight",
          event_type: "measurement",
          is_reminder: true,
          remind: false,
          scheduled_for: today(),
          scheduled_time: "08:00",
          recurrence_interval: 1,
          recurrence_unit: "week",
          title: "Measure weight",
          location: null,
        },
      ] satisfies CalendarEvent[]);
      qc.setQueryData(["supplements", "fam_demo", "reminders"], [
        { ...demoSupplements[0], id: "med_1", kind: "medication", name: "Verapamil", reminder_times: [], reminder_event_id: null },
        { ...demoSupplements[0], reminder_times: ["08:00"] },
      ]);
      qc.setQueryData(["treatment-cycles", "fam_demo", "reminders"], []);
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("switch", { name: "Remind about Verapamil" })).not.toBeChecked();
    await expect(canvas.getByRole("switch", { name: "Remind about Log your sleep" })).toBeChecked();
    await expect(canvas.getByRole("switch", { name: "Remind about Measure weight" })).not.toBeChecked();
  },
};
