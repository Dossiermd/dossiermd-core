import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect } from "vitest";
import { AddSleepDialog } from "@/components/AddSleepDialog";
import { LogIntimacyDialog } from "@/components/LogIntimacyDialog";
import { DosesCard } from "@/components/DosesCard";
import { MedChangeCard } from "@/components/MedChangeCard";
import { StandTestPanel } from "@/components/StandTestPanel";
import { NewbornPage } from "@/pages/NewbornPage";
import { PregnancyPage } from "@/pages/PregnancyPage";
import { JournalPage } from "@/pages/JournalPage";
import { CyclePage } from "@/pages/CyclePage";
import { SleepPage } from "@/pages/SleepPage";
import { EpisodesPage } from "@/pages/EpisodesPage";
import { openClientJournalText, storeJournalKey } from "@/lib/vaultCustody";
import { createRenderedCase, click, input, familyPath, fictionalMember as person } from "./createRetrySupport";

const cid = (file: string, scope: string, adapter: string) => `web:web/src/components/${file}.tsx:${scope}:${adapter}:1`;
const pid = (file: string, scope: string, adapter: string) => `web:web/src/pages/${file}.tsx:${scope}:${adapter}:1`;
const pregnancy = { id: "p1", member_id: "m1", active: true, started_on: "2026-04-01", last_period_date: "2026-04-01", due_date: "2027-01-06", ended_on: null, notes: null };
const pregnancyReads = { [`${familyPath}/cycle-logs`]: [], [`${familyPath}/pregnancies`]: [pregnancy], [`${familyPath}/pregnancy-logs`]: [] };
const cycleReads = { [`${familyPath}/cycle-logs`]: [{ id: "c1", member_id: "m1", logged_on: "2026-09-01", flow: "medium", symptoms: [] }], [`${familyPath}/pregnancies`]: [], [`${familyPath}/cycle-preference`]: {} };
const journalReads = { [`${familyPath}/journal-entries`]: [], [`${familyPath}/sleep-entries`]: [] };
export const createRetryTrackingCases = [
  createRenderedCase({ id: cid("AddSleepDialog", "AddSleepDialog", "createSleep"), group: "tracking", fullReplay: false, path: `${familyPath}/sleep-entries`,
    view: () => <AddSleepDialog familyId="f1" memberId="m1" memberName={person.display_name} open />,
    fill: async () => { input("Notes", "Fictional night café 🌱"); }, submit: () => click("Save"),
  }),
  createRenderedCase({ id: cid("LogIntimacyDialog", "LogIntimacyDialog", "logIntimacy"), group: "tracking", fullReplay: false, path: `${familyPath}/intimacy-log`,
    view: () => <LogIntimacyDialog familyId="f1" member={person} open onOpenChange={() => {}} />,
    fill: async () => { await screen.findByRole("button", { name: "Protected" }); }, submit: () => click("Protected"),
  }),
  createRenderedCase({ id: cid("DosesCard", "LogDoseDialog", "createDose"), group: "tracking", fullReplay: false, path: `${familyPath}/doses`,
    view: () => <DosesCard familyId="f1" member={person} />, reads: { [`${familyPath}/doses`]: [] },
    fill: async () => { await click("Log dose"); input("Name", "Fictional dose"); input("Amount", "1.5"); }, submit: () => click("Log dose"),
  }),
  createRenderedCase({ id: cid("MedChangeCard", "DoseChangeDialog", "createEpisode"), group: "tracking", fullReplay: false, path: `${familyPath}/episodes`,
    view: () => <MedChangeCard familyId="f1" memberId="m1" />, reads: { [`${familyPath}/members/m1/trigger-analysis`]: { status: "locked", findings: [] } },
    fill: async () => { await click("Log a change"); input("Medication", "Fictional medication"); input("From", "1 mg"); input("To", "2 mg"); }, submit: () => click("Save"),
  }),
  createRenderedCase({ id: cid("StandTestPanel", "StandTestDialog", "createStandTest"), group: "tracking", fullReplay: false, path: `${familyPath}/stand-tests`,
    view: () => <StandTestPanel familyId="f1" member={person} />, reads: { [`${familyPath}/members/m1/orthostatic-summary`]: { tests: [], latest: null } },
    fill: async () => { await click("Log a test"); input("Resting (lying) heart rate", "60"); input("1 min", "80"); }, submit: () => click("Save"),
  }),
  createRenderedCase({ id: pid("NewbornPage", "NewbornPage", "createNewbornLog"), group: "tracking", fullReplay: false, path: `${familyPath}/newborn-logs`,
    view: () => <NewbornPage />, reads: { [`${familyPath}/newborn-logs`]: [] },
    fill: async () => { await screen.findByRole("button", { name: "Nurse · left" }); }, submit: () => click("Nurse · left"),
  }),
  createRenderedCase({ id: "web:web/src/pages/NewbornPage.tsx:NewbornPage:createNewbornLog:2", group: "tracking", fullReplay: false, path: `${familyPath}/newborn-logs`,
    view: () => <NewbornPage />, reads: { [`${familyPath}/newborn-logs`]: [] },
    fill: async () => { await click("Bottle / pump"); input("Volume (ml)", "90"); }, submit: () => click("Log"),
  }),
  createRenderedCase({ id: pid("PregnancyPage", "StartPregnancy", "createPregnancy"), group: "clinical", path: `${familyPath}/pregnancies`,
    view: () => <PregnancyPage />, reads: { [`${familyPath}/pregnancies`]: [], [`${familyPath}/cycle-logs`]: [] },
    fill: async () => { await screen.findByLabelText("Estimated due date"); input("Estimated due date", "2027-06-08"); input("Notes (optional)", "Fictional pregnancy");
      // Start waits for the family's "Private by default".
      await waitFor(() => expect((screen.getByRole("button", { name: "Start tracking" }) as HTMLButtonElement).disabled).toBe(false)); }, submit: () => click("Start tracking"),
  }),
  createRenderedCase({ id: pid("PregnancyPage", "KickCounter", "createPregnancyLog"), group: "tracking", fullReplay: false, path: `${familyPath}/pregnancy-logs`,
    view: () => <PregnancyPage />, reads: pregnancyReads,
    fill: async () => { await click("Start & count first kick"); await click("Record a kick"); }, submit: () => click("Finish & save"),
    draft: () => screen.queryByRole("button", { name: "Record a kick" })?.closest("section")?.textContent,
  }),
  createRenderedCase({ id: pid("PregnancyPage", "ContractionTimer", "createPregnancyLog"), group: "tracking", fullReplay: false, path: `${familyPath}/pregnancy-logs`,
    view: () => <PregnancyPage />, reads: pregnancyReads,
    fill: async () => { await click("Start a contraction"); }, submit: () => click("Stop"),
    draft: () => !!screen.queryByRole("button", { name: "Stop" }),
  }),
  createRenderedCase({ id: pid("JournalPage", "EntryEditor", "putJournalEntry"), group: "tracking", fullReplay: false, method: "PUT", path: `${familyPath}/journal-entries`,
    view: () => <JournalPage />, reads: journalReads,
    fill: async () => { await storeJournalKey(person.user_id!, new Uint8Array(32).fill(0x6b), { persistReload: false }); await screen.findByLabelText("Journal entry"); input("Journal entry", "Fictional café 🌱"); }, submit: () => click("Save entry"),
    draft: () => (screen.getByLabelText("Journal entry") as HTMLTextAreaElement).value,
    readBody: async (sent) => {
      const { text, encrypted_text, ...body } = JSON.parse(sent);
      expect(text).toBe("");
      return JSON.stringify({ ...body, words: (await openClientJournalText(person.user_id!, body.entry_date, encrypted_text))?.text });
    },
  }),
  createRenderedCase({ id: pid("JournalPage", "JournalReminderCard", "createEvent"), group: "people", path: `${familyPath}/events`,
    view: () => <JournalPage />, reads: journalReads,
    fill: async () => { await screen.findByRole("button", { name: "Remind me daily" }); }, submit: () => click("Remind me daily"),
  }),
  createRenderedCase({ id: pid("CyclePage", "CyclePage", "logCycle"), group: "tracking", fullReplay: false, path: `${familyPath}/cycle-logs`,
    view: () => <CyclePage />, reads: cycleReads,
    fill: async () => { await click("Log today"); input("Notes", "Fictional cycle note");
      // Save waits for the family's "Private by default".
      await waitFor(() => expect((screen.getByRole("button", { name: "Save entry" }) as HTMLButtonElement).disabled).toBe(false)); }, submit: () => click("Save entry"),
  }),
  createRenderedCase({ id: pid("CyclePage", "CycleReminderCard", "createEvent"), group: "people", path: `${familyPath}/events`,
    view: () => <CyclePage />, reads: cycleReads,
    fill: async () => { await screen.findByRole("button", { name: "Remind me daily" }); }, submit: () => click("Remind me daily"),
  }),
  createRenderedCase({ id: pid("SleepPage", "SleepReminderCard", "createEvent"), group: "people", path: `${familyPath}/events`,
    view: () => <SleepPage />, reads: { [`${familyPath}/sleep-entries`]: [] },
    fill: async () => { await screen.findByRole("button", { name: "Set reminder" }); }, submit: () => click("Set reminder"),
  }),
  createRenderedCase({ id: pid("EpisodesPage", "AddEpisodeDialog", "createEpisode"), group: "tracking", fullReplay: false, path: `${familyPath}/episodes`,
    view: () => <EpisodesPage />, reads: { [`${familyPath}/episodes`]: [], [`${familyPath}/episode-patterns`]: {}, [`${familyPath}/sleep-entries`]: [] },
    fill: async () => { fireEvent.click((await screen.findAllByRole("button", { name: "Log episode" }))[0]); input("What kind", "Fictional flare"); input("Duration in hours", "1"); input("Notes", "Fictional café 🌱"); }, submit: async () => { fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save episode" })); },
  }),
];
