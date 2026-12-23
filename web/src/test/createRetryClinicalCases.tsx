import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect } from "vitest";
import { AddLabPanelDialog } from "@/components/AddLabPanelDialog";
import { CareTeamPage } from "@/pages/CareTeamPage";
import { GeneticsPage } from "@/pages/GeneticsPage";
import { TreatmentsPage } from "@/pages/TreatmentsPage";
import { InsurancePage } from "@/pages/InsurancePage";
import { ImmunizationsPage } from "@/pages/ImmunizationsPage";
import { createRenderedCase, click, input, familyPath, fictionalMember as person } from "./createRetrySupport";

const id = (file: string, scope: string, adapter: string) => `web:web/src/pages/${file}.tsx:${scope}:${adapter}:1`;
const insuranceReads = {
  [`${familyPath}/insurance-policies`]: [{ id: "p1", insurer: "Fictional insurer", member_id: "m1", coverage_type: "medical", currency: "GBP", renewal_date: "2027-03-01" }],
  [`${familyPath}/insurance-claims`]: [], [`${familyPath}/medical-expenses`]: [],
};
const tab = async (name: string) => { fireEvent.mouseDown(await screen.findByRole("tab", { name })); };
const inDialog = async (name: string) => { fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name })); };
/** The setting has answered, and the switch's hidden checkbox, updated a moment later, shows it too. */
function privacySettled() {
  const toggle = screen.getByRole("switch", { name: "Keep private" });
  const mirror = toggle.parentElement!.querySelector<HTMLInputElement>("input[type=checkbox]");
  return !toggle.hasAttribute("disabled") && (!mirror || String(mirror.checked) === toggle.getAttribute("aria-checked"));
}

export const createRetryClinicalCases = [
  createRenderedCase({ id: "web:web/src/components/AddLabPanelDialog.tsx:AddLabPanelDialog:createLabPanel:1", group: "clinical", path: `${familyPath}/lab-panels`,
    view: () => <AddLabPanelDialog familyId="f1" member={person} catalog={{ panels: [], analytes: [] }} open
      seed={{ panelType: "other", collectedOn: "2026-10-15", results: [{ analyte: "synthetic", analyte_label: "Synthetic", value: 1, confidence: 1, context: "", range_unread: false, label: "", source: "regex" }] }} />,
    fill: async () => { input("Notes", "Fictional café 🌱"); }, submit: () => click("Save results"),
  }),
  createRenderedCase({ id: id("CareTeamPage", "ProviderDialog", "createCareProvider"), group: "clinical", path: `${familyPath}/care-providers`,
    view: () => <CareTeamPage />, reads: { [`${familyPath}/care-providers`]: [] },
    fill: async () => { fireEvent.click((await screen.findAllByRole("button", { name: "Add provider" })).slice(-1)[0]); input("Name", "Fictional clinician"); }, submit: () => inDialog("Add provider"),
  }),
  createRenderedCase({ id: "web/genetics-create", group: "clinical", path: `${familyPath}/genetic-variants`,
    view: () => <GeneticsPage />, reads: { [`${familyPath}/genetic-variants`]: [] },
    fill: async () => { fireEvent.click((await screen.findAllByRole("button", { name: "Add variant" })).slice(-1)[0]); input("Gene", "Fictional gene"); }, submit: () => inDialog("Add variant"),
  }),
  createRenderedCase({ id: id("TreatmentsPage", "CycleDialog", "createTreatmentCycle"), group: "clinical", path: `${familyPath}/treatment-cycles`,
    view: () => <TreatmentsPage />, reads: { [`${familyPath}/treatment-cycles`]: [] },
    fill: async () => { fireEvent.click((await screen.findAllByRole("button", { name: "Add treatment" })).slice(-1)[0]); input("Regimen", "Fictional regimen"); input("Started on", "2026-10-16"); await waitFor(() => expect(privacySettled()).toBe(true)); }, submit: () => inDialog("Add treatment"),
  }),
  createRenderedCase({ id: id("InsurancePage", "PolicyDialog", "createInsurancePolicy"), group: "clinical", path: `${familyPath}/insurance-policies`,
    view: () => <InsurancePage />, reads: insuranceReads,
    fill: async () => { await tab("Policies"); await click("Add policy"); input("Insurer", "Fictional insurer"); }, submit: () => inDialog("Add policy"),
  }),
  createRenderedCase({ id: id("InsurancePage", "ClaimDialog", "createInsuranceClaim"), group: "clinical", path: `${familyPath}/insurance-claims`,
    view: () => <InsurancePage />, reads: insuranceReads,
    fill: async () => { await tab("Claims"); await click("Add claim"); input("Provider", "Fictional clinic"); input("Billed", "12.5"); }, submit: () => inDialog("Add claim"),
  }),
  createRenderedCase({ id: id("InsurancePage", "ExpenseDialog", "createMedicalExpense"), group: "clinical", path: `${familyPath}/medical-expenses`,
    view: () => <InsurancePage />, reads: insuranceReads,
    fill: async () => { await tab("Expenses"); await click("Add expense"); input("Amount", "12.5"); }, submit: () => inDialog("Add expense"),
  }),
  createRenderedCase({ id: id("InsurancePage", "PoliciesTab", "createEvent"), group: "people", path: `${familyPath}/events`,
    view: () => <InsurancePage />, reads: insuranceReads,
    fill: async () => { await tab("Policies"); }, submit: () => click("Add a renewal reminder for Fictional insurer"),
  }),
  createRenderedCase({ id: id("ImmunizationsPage", "RecordDoseCard", "createImmunization"), group: "clinical", path: `${familyPath}/immunizations`,
    view: () => <ImmunizationsPage />, reads: { [`${familyPath}/immunizations`]: [] },
    fill: async () => { await screen.findByRole("button", { name: "Record dose" }); input("Provider", "Fictional clinic"); }, submit: () => click("Record dose"),
    draft: () => ({ vaccine: (screen.getByLabelText("Vaccine") as HTMLSelectElement).value, provider: (screen.getByLabelText("Provider") as HTMLInputElement).value }),
  }),
  createRenderedCase({ id: id("ImmunizationsPage", "ImmunizationsPage", "createImmunization"), group: "clinical", path: `${familyPath}/immunizations`,
    view: () => <ImmunizationsPage />, reads: { [`${familyPath}/immunizations`]: [] },
    fill: async () => { fireEvent.click((await screen.findAllByRole("button", { name: /^Record .* as given$/ }))[0]); }, submit: () => inDialog("Record dose"),
  }),
  createRenderedCase({ id: id("ImmunizationsPage", "ScheduleDoseDialog", "createEvent"), group: "clinical", path: `${familyPath}/events`,
    view: () => <ImmunizationsPage />, reads: { [`${familyPath}/immunizations`]: [] },
    fill: async () => { fireEvent.click((await screen.findAllByRole("button", { name: /^Schedule / }))[0]); input("Date", "2026-11-02"); }, submit: () => click("Schedule"),
  }),
];
