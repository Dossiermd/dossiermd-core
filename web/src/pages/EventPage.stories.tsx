import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoEvents, demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { EventPage } from "./EventPage";

// EventPage reads a required /calendar/:eventId route param (useParams). withApp's routePath
// mounts the story through a matching <Route> so useParams resolves to "evt_1". Both of the
// page's queries are lists (["events", familyId, "with-off"] via listEvents, ["members", familyId]); all
// data access is guarded with ?. , so seeding them empty renders the page's "Event not found"
// empty state without throwing (no CalendarEvent fixture to hand-craft).
const meta = {
  title: "Pages/Event",
  component: EventPage,
  parameters: pageParameters,
  // Seed the events list with demoEvents (id "evt_appt") and route to it, so the page finds the
  // event and renders the populated EventDetailBody instead of the not-found state.
  decorators: [
    withApp(
      (qc) => {
        qc.setQueryData(["events", "fam_demo", "with-off"], demoEvents);
        qc.setQueryData(["members", "fam_demo"], demoMembers);
      },
      { route: "/calendar/evt_appt", routePath: "/calendar/:eventId" },
    ),
  ],
} satisfies Meta<typeof EventPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Multi-step: the seeded appointment renders in the detail; click "Reschedule" to reveal the
// inline reschedule form (a safe toggle — setRescheduling(true), no mutation) and assert the
// "New date" field appears.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/cardiology check-up/i)).toBeVisible();
    await userEvent.click(await canvas.findByRole("button", { name: /^reschedule$/i }));
    await expect(await canvas.findByLabelText(/new date/i)).toBeVisible();
  },
};
