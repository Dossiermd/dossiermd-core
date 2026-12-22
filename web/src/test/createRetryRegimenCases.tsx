import { fireEvent, screen } from "@testing-library/react";
import { AddSupplementDialog } from "@/components/AddSupplementDialog";
import { QuickDoseDialog } from "@/components/QuickDoseDialog";
import { SupplementReminderDialog } from "@/components/SupplementReminderDialog";
import { SupplyPanel } from "@/components/SupplyPanel";
import { SupplementsPage } from "@/pages/SupplementsPage";
import { NutritionPage } from "@/pages/NutritionPage";
import { TravelPage } from "@/pages/TravelPage";
import { createRenderedCase, click, input, familyPath, fictionalMember as person } from "./createRetrySupport";
import type { Supplement } from "@/lib/types";

const supplement = { id: "s1", member_id: "m1", active: true, frequency: "daily", due_today: true, name: "Fictional supplement", brand: null, dose: 1, dose_unit: "mg", kind: "supplement", nutrients: {}, taken_today: false, doses_today: 0, target_per_day: 1, is_course: false, course_complete: false, days_remaining: null, started_on: "2026-10-01", ended_on: null, form: "tablet", timing: null, intake_timing: null, route: null, prescriber: null, source_url: null, notes: null, storage: null, supplement_class: null, code_system: null, unii_code: null, unii_display: null, exclude_from_processing: false, adherence_30d: null, reminder_event_id: null, reminder_times: [] };
// A tracked item for the stock writes: POST …/stock
// answers 200 with the item, and a replayed key answers the item as it now stands.
const tracked = { ...supplement, supply: { unit: "tablet", per_dose: 1, pack_size: 30, warn_days: 7, warn_left: 5, on_hand: 23, status: "ok", as_needed: false, runs_out_on: "2026-11-08", enough_until: "2026-11-07", days_left: 23, beyond_horizon: false, counted_at: "2026-10-01T09:00:00Z", last_refill_at: null, as_of: "2026-10-16" } } as unknown as Supplement;
const catalogItem = { id: "cat1", name: "Fictional supplement", default_dose: 1, default_unit: "mg", form: "tablet", category: null, unii: null, source: "seed", is_custom: false };
const reads = { [`${familyPath}/supplements`]: [supplement], [`${familyPath}/supplement-intakes`]: [], [`${familyPath}/supplement-catalog`]: [catalogItem] };
const cid = (file: string, scope: string, adapter: string) => `web:web/src/components/${file}.tsx:${scope}:${adapter}:1`;
const travelReads = { [`${familyPath}/travel-catalog`]: { disclaimer: "Fictional guidance", destinations: [{ key: "fictional", name: "Fictional destination", region: "Fictional region", vaccines: [{ code: "hep_a", name: "Hepatitis A", requirement: "recommended", note: "" }], medications: [{ name: "Fictional prophylaxis", category: "malaria", note: "" }], advice: [] }] }, [`${familyPath}/immunizations`]: [] };
export const createRetryRegimenCases = [
  createRenderedCase({ id: cid("AddSupplementDialog", "SearchTab", "addSupplement"), group: "clinical", path: `${familyPath}/supplements`, reads,
    view: () => <AddSupplementDialog familyId="f1" memberId="m1" open hideTrigger />,
    fill: async () => { fireEvent.change(screen.getByPlaceholderText(/Search \(e.g./), { target: { value: "Fictional" } }); await click(/Fictional supplement/); }, submit: () => click("Add supplement"), result: () => supplement,
  }),
  ...["createCustomSupplement", "addSupplement"].map((adapter) => createRenderedCase({
    id: cid("AddSupplementDialog", "CustomTab", adapter), group: "clinical", path: `${familyPath}/${adapter === "createCustomSupplement" ? "supplement-catalog" : "supplements"}`, reads,
    responses: { [`POST ${familyPath}/supplements`]: supplement },
    expectedAuxiliaryWrites: adapter === "createCustomSupplement" ? { [`POST ${familyPath}/supplements`]: 1 } : undefined,
    view: () => <AddSupplementDialog familyId="f1" memberId="m1" open hideTrigger />,
    fill: async () => { fireEvent.mouseDown(screen.getByRole("tab", { name: "Custom" })); input("Name", "Fictional supplement"); input("Dose", "1.5"); input("Dose unit", "mg"); if (adapter === "createCustomSupplement") fireEvent.click(screen.getByRole("checkbox", { name: /Save to my supplements/ })); }, submit: () => click("Add supplement"), result: () => adapter === "createCustomSupplement" ? catalogItem : supplement,
  })),
  createRenderedCase({ id: cid("QuickDoseDialog", "QuickDoseDialog", "logSupplement"), group: "tracking", path: `${familyPath}/supplements/s1/log`, fullReplay: false, reads,
    view: () => <QuickDoseDialog familyId="f1" members={[person]} defaultMemberId="m1" open onOpenChange={() => {}} />,
    fill: async () => { fireEvent.click(await screen.findByRole("radio", { name: /Fictional supplement/ })); }, submit: () => click("Log dose"),
  }),
  createRenderedCase({ id: cid("SupplementReminderDialog", "SupplementReminderDialog", "logSupplement"), group: "tracking", path: `${familyPath}/supplements/s1/log`, fullReplay: false, reads,
    view: () => <SupplementReminderDialog familyId="f1" supplementId="s1" memberId="m1" open onOpenChange={() => {}} canEdit />,
    fill: async () => { await screen.findByRole("button", { name: "Taken as prescribed" }); }, submit: () => click("Taken as prescribed"),
  }),
  createRenderedCase({ id: cid("SupplyPanel", "StockDialog", "recordSupplyStock"), group: "tracking", path: `${familyPath}/supplements/s1/stock`, reads,
    status: 200, replayStatus: 200, result: () => tracked,
    view: () => <SupplyPanel familyId="f1" memberId="m1" supplement={tracked} />,
    fill: async () => { await click("Refilled"); await screen.findByRole("dialog", { name: "Record a refill" }); }, submit: () => click("Add to supply"),
  }),
  ...[1, 2].map((ordinal) => createRenderedCase({
    id: `web:web/src/pages/SupplementsPage.tsx:SupplementRow:logSupplement:${ordinal}`, group: "tracking", path: `${familyPath}/supplements/s1/log`, fullReplay: false, reads,
    view: () => <SupplementsPage />, route: "/supplements/m1", routePath: "/supplements/:memberId",
    fill: async () => { if (ordinal === 2) { await click("Earlier…"); input("Date the dose was taken", "2026-10-15"); input("Time the dose was taken", "09:00"); } else { await screen.findByRole("button", { name: "Log dose" }); await screen.findByLabelText("Choose date"); } }, submit: () => click(ordinal === 1 ? "Log dose" : "Log"),
  })),
  createRenderedCase({ id: "web:web/src/pages/NutritionPage.tsx:WaterCard:createMeasurement:1", group: "tracking", path: `${familyPath}/measurements`, fullReplay: false,
    reads: { [`${familyPath}/food-entries`]: [], [`${familyPath}/nutrition-goal`]: null, [`${familyPath}/supplements`]: [], [`${familyPath}/supplement-intakes`]: [] }, view: () => <NutritionPage />,
    fill: async () => { await screen.findByRole("button", { name: "+200 ml" }); }, submit: () => click("+200 ml"),
  }),
  createRenderedCase({ id: "web:web/src/pages/TravelPage.tsx:TravelPage:createImmunization:1", group: "clinical", path: `${familyPath}/immunizations`, reads: travelReads,
    view: () => <TravelPage />, fill: async () => { await screen.findByRole("button", { name: "Record" }); }, submit: () => click("Record"),
  }),
  createRenderedCase({ id: "web:web/src/pages/TravelPage.tsx:TravelPage:addSupplement:1", group: "clinical", path: `${familyPath}/supplements`, reads: travelReads,
    view: () => <TravelPage />, fill: async () => { await screen.findByRole("button", { name: "Add medication" }); }, submit: () => click("Add medication"), result: () => ({ ...supplement, kind: "medication" }),
  }),
];
