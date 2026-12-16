import { screen } from "@testing-library/react";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { InviteStep } from "@/components/onboarding/InviteStep";
import { LabStep } from "@/components/onboarding/LabStep";
import { MedicationStep } from "@/components/onboarding/MedicationStep";
import { RelativesStep } from "@/components/onboarding/RelativesStep";
import { createRenderedCase, click, input, familyPath, fictionalMember as person } from "./createRetrySupport";

const cid = (file: string, adapter: string) => `web:web/src/components/onboarding/${file}.tsx:${file}:${adapter}:1`;
const value = (label: string | RegExp) => (screen.getByLabelText(label) as HTMLInputElement).value;

/** The onboarding follow-up steps mount as the wizard hosts them: the real step over a `self`
 *  member, with the contexts at their defaults (the step's own save path is what is under test). */
export const createRetryOnboardingStepCases = [
  createRenderedCase({ id: cid("MedicationStep", "addSupplement"), group: "clinical", path: `${familyPath}/supplements`,
    reads: { [`${familyPath}/supplement-catalog`]: [] },
    view: () => <MedicationStep familyId="f1" self={person} onDone={() => {}} />,
    fill: async () => { input("Medication", "Fictional medication"); },
    submit: () => click("Add medication"), draft: () => value("Medication"),
  }),
  createRenderedCase({ id: cid("LabStep", "createLabPanel"), group: "clinical", path: `${familyPath}/lab-panels`,
    reads: { [`${familyPath}/lab-catalog`]: { analytes: [] } }, flags: { labs: true },
    view: () => <LabStep familyId="f1" self={person} onDone={() => {}} />,
    fill: async () => { input("Test name", "Fictional analyte"); input(/Result/, "5.4"); input("Unit", "mmol/L"); },
    submit: () => click("Save result"), draft: () => [value("Test name"), value(/Result/), value("Unit")],
  }),
  createRenderedCase({ id: cid("RelativesStep", "createMember"), group: "people", path: `${familyPath}/members`,
    view: () => <RelativesStep familyId="f1" self={person} onDone={() => {}} />,
    // The relationship is a deliberate choice (no Mother default).
    fill: async () => { input("Their name", "Fictional relative"); input("Relationship to you", "Mother"); input(/Birth year/, "1960"); },
    submit: () => click("Save"), draft: () => [value("Their name"), value(/Birth year/)],
  }),
  createRenderedCase({ id: cid("InviteStep", "inviteMember"), group: "people", path: "/api/units/f1/invitations",
    // The acknowledged invite shows InviteLinkResult, whose title needs the wizard's dialog.
    view: () => <Dialog open><DialogContent><InviteStep familyId="f1" self={person} onDone={() => {}} /></DialogContent></Dialog>,
    fill: async () => { input("Email", "fictional@example.com"); },
    submit: () => click(/Create invite/), draft: () => value("Email"),
    result: (body) => ({ ...(body as object), id: "inv1", token: "fictional-token", email_delivery: "none" }),
  }),
];
