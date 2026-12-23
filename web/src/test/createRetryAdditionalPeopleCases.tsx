import { screen } from "@testing-library/react";
import { landOn } from "@/test/capability";
import { MemberForm, MeasurementForm, GettingStartedWizard } from "@/components/GettingStartedWizard";
import { EventDetailBody } from "@/components/EventDetail";
import { SchedulePage } from "@/pages/SchedulePage";
import { IntakeFillPage } from "@/pages/IntakeFillPage";
import type { CalendarEvent } from "@/lib/types";
import { createRenderedCase, click, input, familyPath, fictionalMember as person } from "./createRetrySupport";
const event = { id: "e1", member_id: "m1", title: "Fictional appointment", event_type: "appointment", scheduled_for: "2026-10-22", scheduled_time: "09:00", status: "scheduled", recurrence_interval: null, recurrence_unit: null, reminder_days_before: 1 } as CalendarEvent;
const cid = (file: string, scope: string, adapter: string) => `web:web/src/components/${file}.tsx:${scope}:${adapter}:1`;
export const createRetryAdditionalPeopleCases = [
  createRenderedCase({ id: cid("GettingStartedWizard", "MemberForm", "createMember"), group: "people", path: `${familyPath}/members`,
    view: () => <MemberForm familyId="f1" self={person} onDone={() => {}} />,
    // The relationship is a deliberate choice (no Father default).
    fill: async () => { input("Their name", "Fictional relative"); input("Relationship to you", "Father"); }, submit: () => click("Save"), draft: () => (screen.getByLabelText("Their name") as HTMLInputElement).value,
  }),
  createRenderedCase({ id: cid("GettingStartedWizard", "MeasurementForm", "createMeasurement"), group: "tracking", path: `${familyPath}/measurements`, fullReplay: false,
    view: () => <MeasurementForm familyId="f1" self={person} onDone={() => {}} />,
    fill: async () => { input(/Value/, "72.5"); }, submit: () => click("Save"), draft: () => (screen.getByLabelText(/Value/) as HTMLInputElement).value,
  }),
  createRenderedCase({ id: cid("GettingStartedWizard", "RecordStepForm", "createRecord"), group: "people", path: `${familyPath}/records`, reads: { [`${familyPath}/documents`]: [], [`${familyPath}/collections`]: [] },
    view: () => <GettingStartedWizard open onOpenChange={() => {}} />,
    fill: async () => { await click("Get started"); await click("Next"); await click("Next"); input(/^(What is it\?|Condition|Allergy|Medication)$/, "Fictional condition"); }, submit: () => click("Save"),
  }),
  ...["resolveEventKeyed:resolveEvent", "EventDetailContent:resolveEventKeyed"].map((edge) => createRenderedCase({
    id: `web:web/src/components/EventDetail.tsx:${edge}:1`, group: "people", path: `${familyPath}/events/e1/resolve`, status: 200,
    view: () => <EventDetailBody familyId="f1" event={event} memberName={person.display_name} onDone={() => {}} />,
    fill: async () => { await screen.findByRole("button", { name: "Mark done" }); }, submit: () => click("Mark done"), result: () => ({ ...event, status: "completed" }),
  })),
  createRenderedCase({ id: cid("EventDetail", "EventDetailContent", "createEvent"), group: "people", path: `${familyPath}/events`,
    view: () => <EventDetailBody familyId="f1" event={{ ...event, status: "missed" }} memberName={person.display_name} onDone={() => {}} />,
    fill: async () => { await click("Reschedule"); input("New date", "2026-11-02"); }, submit: () => click("Reschedule"),
  }),
  createRenderedCase({ id: "web:web/src/pages/SchedulePage.tsx:EventRow:resolveEventKeyed:1", group: "people", path: `${familyPath}/events/e1/resolve`, status: 200,
    view: () => <SchedulePage />, reads: { [`${familyPath}/events`]: [event] },
    fill: async () => { await screen.findByRole("button", { name: "Mark done" }); }, submit: () => click("Mark done"), result: () => ({ ...event, status: "completed" }),
  }),
  // The mailed link is captured like the module entry does; every request is a POST
  // carrying the in-memory handle, so meta and catalog answer as POST fixtures.
  createRenderedCase({ id: "web:web/src/pages/IntakeFillPage.tsx:IntakeFillPage:submitSharedIntake:1", group: "people", path: "/api/capabilities/intake/submit", route: "/intake", status: 200,
    beforeMount: () => { landOn("/intake#token=fictional-link"); },
    view: () => <IntakeFillPage />, responses: {
      "POST /api/capabilities/intake/meta": { requires_password: false, person_name: "Fictional person", family_name: "Fictional family", expires_at: "2026-11-01T00:00:00Z" },
      "POST /api/capabilities/intake/catalog": { groups: [] },
    },
    fill: async () => { await screen.findByRole("button", { name: "Submit" }); }, submit: () => click("Submit"), result: () => ({ ok: true }),
  }),
];
