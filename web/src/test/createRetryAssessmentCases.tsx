import { HubPage } from "@/pages/HubPage";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { Toaster } from "sonner";
import { AssessmentReminderDialog } from "@/components/AssessmentReminderDialog";
import { TakeAssessmentDialog } from "@/components/TakeAssessmentDialog";
import { ScheduleScreeningDialog } from "@/components/ScreeningRow";
import { TriggersPanel } from "@/components/TriggersPanel";
import { AssessmentsPage } from "@/pages/AssessmentsPage";
import type { ScreeningDef } from "@/lib/screening";
import { createRenderedCase, click, input, familyPath, fictionalMember as person } from "./createRetrySupport";

const questionnaire = { key: "mood", name: "Fictional mood check", short_name: "Mood", category: "mental_health", description: "One fictional question.", instructions: "Choose an answer.", sex: null, min_age: null, max_age: null, higher_is_worse: true, disclaimer: "Not a diagnosis.", citation: "", max_score: 1,
  questions: [{ id: "q1", text: "Feeling low?", input: "options", count_min: 0, count_max: 0, options: [{ label: "No", value: 0 }, { label: "Yes", value: 1 }] }], item_flags: [], bands: [{ min: 0, max: 1, label: "Any", severity: "none", advice: null }] };
const assessment = { id: "a1", member_id: "m1", questionnaire_key: "mood", taken_on: "2026-10-16", answers: { q1: 1 }, score: 1, max_score: 1, severity: "none", band_label: "Any", notes: null, created_at: "2026-10-16T10:00:00Z" };
const reads = { [`${familyPath}/questionnaire-catalog`]: { questionnaires: [questionnaire], crisis_resources: [] }, [`${familyPath}/assessments`]: [] };
const packReads = { [`${familyPath}/condition-pack-catalog`]: { packs: [{ key: "migraine", label: "Fictional migraine", symptom_kinds: ["migraine"], checkin_fields: [{ key: "stress", label: "Stress", kind: "scale", min: 0, max: 10 }, { key: "travel", label: "Travel", kind: "toggle" }] }] }, [`${familyPath}/members/m1/trigger-analysis`]: { status: "locked", attacks_logged: 0, attacks_needed: 5, findings: [] } };
const cid = (file: string, scope: string, adapter: string) => `web:web/src/components/${file}.tsx:${scope}:${adapter}:1`;
const hubWindow = { start: "2026-07-19T00:00:00Z", end: "2026-10-17T00:00:00Z" };
const triggerHubReads = { ...packReads,
  "/api/feature-flags": { trigger_finder: true, hub_builder: true },
  [`${familyPath}/hubs/hub-1`]: {
    id: "hub-1", member_id: "m1", record_id: null, is_virtual: false, customized: true,
    hidden: false, title: "Fictional triggers", tile_count: 1, position: 0, version: 1,
    template_key: null, template_restorable: false, default_window: { preset: "90d", start: null, end: null },
    tiles: [{ id: "trigger-tile", kind: "triggers", pack: "migraine", width: "full", height: "auto", title: "Fictional triggers", window: null }],
  },
};
const triggerHubData = { [`POST ${familyPath}/members/m1/hub-data`]: {
  window: hubWindow, tz: "UTC", generated_at: "2026-10-16T12:00:00Z",
  tiles: [{ tile_id: "trigger-tile", kind: "triggers", status: "client", window: hubWindow }],
} };
export const createRetryAssessmentCases = [
  // The hub's in-app triggers tile mounts the same TriggersPanel; each of its creates is its own launcher.
  createRenderedCase({ id: "web:web/src/pages/HubPage.tsx:HubPage:makeInApp:1", group: "tracking", path: `${familyPath}/daily-checkins`, fullReplay: false,
    reads: triggerHubReads, responses: triggerHubData,
    view: () => <HubPage />, route: "/hubs/hub-1", routePath: "/hubs/:hubId",
    fill: async () => { await click("Check in"); fireEvent.click(await screen.findByRole("switch", { name: "Travel" })); }, submit: () => click("Save"),
  }),
  createRenderedCase({ id: "web:web/src/pages/HubPage.tsx:HubPage:makeInApp:2", group: "tracking", path: `${familyPath}/episodes`, fullReplay: false,
    reads: triggerHubReads, responses: triggerHubData,
    view: () => <HubPage />, route: "/hubs/hub-1", routePath: "/hubs/:hubId",
    fill: async () => { await screen.findByRole("button", { name: "Log migraine" }); }, submit: () => click("Log migraine"),
  }),
  createRenderedCase({ id: cid("AssessmentReminderDialog", "AssessmentReminderDialog", "createEvent"), group: "people", path: `${familyPath}/events`, reads,
    view: () => <AssessmentReminderDialog familyId="f1" memberId="m1" memberName={person.display_name} trigger={<button>Reminders</button>} />,
    fill: async () => { await click("Reminders"); await click(/Fictional mood check/i); }, submit: () => click(/Every month/i),
  }),
  createRenderedCase({ id: cid("TakeAssessmentDialog", "TakeAssessmentBody", "createAssessment"), group: "clinical", path: `${familyPath}/assessments`, reads,
    view: () => <TakeAssessmentDialog familyId="f1" memberId="m1" memberName={person.display_name} defaultKey="mood" open onOpenChange={() => {}} />,
    fill: async () => { fireEvent.click(await screen.findByRole("radio", { name: "Yes" })); input("Notes (optional)", "Fictional café 🌱"); }, submit: () => click("Save assessment"), result: () => assessment,
  }),
  createRenderedCase({ id: cid("TakeAssessmentDialog", "TakeAssessmentBody", "createEvent"), group: "people", path: `${familyPath}/events`, reads,
    responses: { [`POST ${familyPath}/assessments`]: assessment },
    view: () => <TakeAssessmentDialog familyId="f1" memberId="m1" memberName={person.display_name} defaultKey="mood" open onOpenChange={() => {}} />,
    fill: async () => { fireEvent.click(await screen.findByRole("radio", { name: "Yes" })); await click("Save assessment"); await screen.findByRole("button", { name: /Every month/i }); }, submit: () => click(/Every month/i),
  }),
  createRenderedCase({ id: cid("ScreeningRow", "ScheduleScreeningDialog", "createEvent"), group: "people", path: `${familyPath}/events`,
    view: () => <ScheduleScreeningDialog familyId="f1" memberId="m1" def={{ key: "colon", label: "Fictional screening", intervalYears: 10 } as unknown as ScreeningDef} onClose={() => {}} />,
    fill: async () => { input("Date", "2026-11-02"); }, submit: () => click("Schedule"),
  }),
  createRenderedCase({ id: cid("TriggersPanel", "TriggersPanel", "createEvent"), group: "people", path: `${familyPath}/events`, reads: packReads,
    view: () => <TriggersPanel familyId="f1" member={person} packKey="migraine" recordId="r1" />,
    fill: async () => { await screen.findByRole("switch", { name: "Remind me to check in daily" }); }, submit: async () => { const toggle = screen.getByRole("switch", { name: "Remind me to check in daily" }); await waitFor(() => { if ((toggle as HTMLButtonElement).disabled) throw new Error("Waiting for reminder read"); }); fireEvent.click(toggle); },
  }),
  createRenderedCase({ id: "web:web/src/pages/HubPage.tsx:HubPage:makeInApp:3", group: "people", path: `${familyPath}/events`,
    reads: { ...packReads,
      "/api/feature-flags": { trigger_finder: true, hub_builder: true },
      [`${familyPath}/hubs/hub-1`]: {
        id: "hub-1", member_id: "m1", record_id: null, is_virtual: false, customized: true,
        hidden: false, title: "Fictional triggers", tile_count: 1, position: 0, version: 1,
        template_key: null, template_restorable: false, default_window: { preset: "90d", start: null, end: null },
        tiles: [{ id: "trigger-tile", kind: "triggers", pack: "migraine", width: "full", height: "auto", title: "Fictional triggers", window: null }],
      },
    },
    responses: { [`POST ${familyPath}/members/m1/hub-data`]: {
      window: { start: "2026-07-19T00:00:00Z", end: "2026-10-17T00:00:00Z" }, tz: "UTC", generated_at: "2026-10-16T12:00:00Z",
      tiles: [{ tile_id: "trigger-tile", kind: "triggers", status: "client", window: { start: "2026-07-19T00:00:00Z", end: "2026-10-17T00:00:00Z" } }],
    } },
    view: () => <HubPage />, route: "/hubs/hub-1", routePath: "/hubs/:hubId",
    fill: async () => { await screen.findByRole("switch", { name: "Remind me to check in daily" }); },
    submit: async () => { const toggle = screen.getByRole("switch", { name: "Remind me to check in daily" }); await waitFor(() => { if ((toggle as HTMLButtonElement).disabled) throw new Error("Waiting for reminder read"); }); fireEvent.click(toggle); },
  }),
  createRenderedCase({ id: cid("TriggersPanel", "TriggersPanel", "createEpisode"), group: "tracking", path: `${familyPath}/episodes`, reads: packReads, fullReplay: false,
    view: () => <TriggersPanel familyId="f1" member={person} packKey="migraine" recordId="r1" />,
    fill: async () => { await screen.findByRole("button", { name: "Log migraine" }); }, submit: () => click("Log migraine"),
  }),
  createRenderedCase({ id: cid("TriggersPanel", "CheckinDialog", "createCheckin"), group: "tracking", path: `${familyPath}/daily-checkins`, reads: packReads, fullReplay: false,
    view: () => <TriggersPanel familyId="f1" member={person} packKey="migraine" recordId="r1" />,
    fill: async () => { await click("Check in"); fireEvent.click(await screen.findByRole("switch", { name: "Travel" })); }, submit: () => click("Save"),
  }),
  createRenderedCase({ id: "web:web/src/pages/AssessmentsPage.tsx:MoodCheckinCard:createMeasurement:1", group: "tracking", path: `${familyPath}/measurements`, reads, fullReplay: false,
    view: () => <AssessmentsPage />,
    fill: async () => { await screen.findByRole("button", { name: "Mood 5 of 10" }); }, submit: () => click("Mood 5 of 10"),
  }),
  createRenderedCase({ id: "web:web/src/pages/AssessmentsPage.tsx:InstrumentSection:createAssessment:1", group: "clinical", path: `${familyPath}/assessments`, reads: { ...reads, [`${familyPath}/assessments`]: [assessment] },
    responses: { [`DELETE ${familyPath}/assessments/a1`]: null }, result: () => assessment,
    view: () => <><AssessmentsPage /><Toaster /></>,
    fill: async () => { await click(/History \(1\)/); await click(/Delete Mood from/); await click("Delete"); await screen.findByRole("button", { name: "Undo" }); }, submit: () => click("Undo"),
  }),
];
