import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { AddEventDialog } from "@/components/AddEventDialog";
import { AddRecordDialog } from "@/components/AddRecordDialog";
import { AddRelationshipDialog } from "@/components/AddRelationshipDialog";
import { RelationshipsCard } from "@/components/RelationshipsCard";
import { GiveLoginAccessDialog } from "@/components/GiveLoginAccessDialog";
import { InviteUserDialog } from "@/components/InviteUserDialog";
import { IntakeDialog } from "@/components/IntakeDialog";
import { NewHubDialog } from "@/components/hubs/NewHubDialog";
import { createRenderedCase, click, input, familyPath, fictionalMember as person, fictionalOther as other } from "./createRetrySupport";

const id = (file: string, scope: string, adapter: string) => `web:web/src/components/${file}.tsx:${scope}:${adapter}:1`;
export const createRetryPeopleCases = [
  createRenderedCase({ id: id("AddEventDialog", "AddEventDialog", "createEvent"), group: "people", path: `${familyPath}/events`,
    view: (changed) => <AddEventDialog familyId="f1" members={[person, other]} defaultMemberId="m1" open hideTrigger draft={changed ? { title: "Changed external title", member_id: "m1", scheduled_for: "2026-10-22", scheduled_time: "", location: "" } : undefined} />,
    fill: async () => { input("Title", "Fictional appointment"); input("Date", "2026-10-22"); }, submit: () => click("Schedule"),
  }),
  createRenderedCase({ id: id("AddRecordDialog", "AddRecordDialog", "createRecord"), group: "people", path: `${familyPath}/records`,
    view: (changed) => <AddRecordDialog familyId="f1" member={person} defaultType="note" allowedTypes={["note"]} defaultTitle={changed ? "Changed external title" : undefined} />,
    // A new record's date starts unknown; choosing "Date" reveals the day input.
    fill: async () => { await click("Add record"); input("Title", "Fictional note"); input("Notes", "Fictional café 🌱"); fireEvent.click(screen.getByRole("radio", { name: "Date" })); input("Date", "2026-10-16"); }, submit: () => click("Save record"),
  }),
  createRenderedCase({ id: id("AddRelationshipDialog", "AddRelationshipDialog", "createRelationship"), group: "people", path: `${familyPath}/relationships`,
    view: (changed) => <AddRelationshipDialog familyId="f1" members={[person, { ...other, display_name: changed ? "Changed external suggestion" : other.display_name }]} />,
    fill: async () => { await click("Add relationship"); const controls = within(screen.getByRole("dialog")).getAllByLabelText("Person"); fireEvent.change(controls[0], { target: { value: "m1" } }); fireEvent.change(controls[1], { target: { value: "m2" } }); },
    submit: async () => { fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Add relationship" })); },
  }),
  createRenderedCase({ id: id("RelationshipsCard", "RelationshipsCard", "createRelationship"), group: "people", path: `${familyPath}/relationships`,
    view: () => <RelationshipsCard familyId="f1" member={person} />,
    fill: async () => { const select = await screen.findByRole("combobox", { name: "Person" }); await within(select).findByText(other.display_name); fireEvent.change(select, { target: { value: "m2" } }); },
    submit: () => click("Add"), draft: () => (screen.getByRole("combobox", { name: "Person" }) as HTMLSelectElement).value,
  }),
  createRenderedCase({ id: id("GiveLoginAccessDialog", "GiveLoginAccessDialog", "inviteMember"), group: "people", path: "/api/units/f1/invitations",
    view: () => <GiveLoginAccessDialog familyId="f1" member={other} open />,
    fill: async () => { input("Their email", "fictional@example.invalid"); }, submit: () => click("Create invite"),
    result: (body) => ({ id: "i1", ...(body as object), token: null, email_delivery: "not_attempted" }),
  }),
  createRenderedCase({ id: id("InviteUserDialog", "InviteUserDialog", "inviteMember"), group: "people", path: "/api/units/f1/invitations",
    view: () => <InviteUserDialog familyId="f1" />,
    fill: async () => { await click("Invite user"); input("Name", "Fictional invitee"); input("Email", "fictional@example.invalid"); }, submit: () => click("Create invite"),
    result: (body) => ({ id: "i1", ...(body as object), token: null, email_delivery: "not_attempted" }),
  }),
  createRenderedCase({ id: id("IntakeDialog", "IntakeDialog", "submitIntake"), group: "people", path: `${familyPath}/members/m1/intake-submissions`,
    view: () => <IntakeDialog familyId="f1" member={person} />,
    reads: { [`${familyPath}/intake-catalog`]: { groups: [], condition_systems: [], screeners: [] } },
    fill: async () => { await click(/health-history intake/i); await screen.findByRole("button", { name: "Finish & save" }); }, submit: () => click("Finish & save"),
  }),
  createRenderedCase({ id: id("hubs/NewHubDialog", "NewHubDialog", "createHub"), group: "people", path: `${familyPath}/members/m1/hubs`,
    view: () => <NewHubDialog familyId="f1" memberId="m1" mode="blank" trigger={<button>New hub</button>} />,
    fill: async () => { await waitFor(() => { if (!screen.getByRole("button", { name: "New hub" }).hasAttribute("aria-haspopup")) throw new Error("Waiting for hub permission"); }); await click("New hub"); input("Name", "Fictional hub"); }, submit: () => click("New hub"),
  }),
];
