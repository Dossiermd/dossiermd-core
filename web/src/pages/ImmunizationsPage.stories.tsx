import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoImmunizations, demoMembers, demoMe, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { ImmunizationsPage } from "./ImmunizationsPage";

// ImmunizationsPage resolves the globally-selected person via useMemberRoute → useActiveMember,
// which throws unless an ActiveMemberProvider is present (it is NOT part of withApp), so the
// no-prop wrapper supplies it INSIDE withApp's Auth/Unit/Query contexts. This is a child-centric
// page: the curated age-based schedule + the recorded MMR dose both belong to "mem_child" (who has
// a birth_date), so withApp's routePath mounts the story through a matching /immunizations/:memberId
// <Route> and routes to "mem_child" — useMemberRoute reads the path segment as the active member,
// which enables the member-scoped immunizations query. We seed the members list (the key the
// provider AND the page both read) plus that child's recorded doses (demoImmunizations = one MMR),
// so the page renders populated: the age-derived schedule for an 8-year-old + the recorded dose.
function ImmunizationsPageStory() {
  return (
    <ActiveMemberProvider>
      <ImmunizationsPage />
    </ActiveMemberProvider>
  );
}

const meta = {
  title: "Pages/Immunizations",
  component: ImmunizationsPageStory,
  parameters: pageParameters,
  decorators: [
    withApp(
      (qc) => {
        qc.setQueryData(["members", "fam_demo"], demoMembers);
        qc.setQueryData(["members", "fam_demo", demoMe.id], demoMembers);
        qc.setQueryData(["immunizations", "fam_demo", "mem_child", demoMe.id], demoImmunizations);
      },
      { route: "/immunizations/mem_child", routePath: "/immunizations/:memberId" },
    ),
  ],
} satisfies Meta<typeof ImmunizationsPageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  // "MMR" renders in the curated schedule ("MMR (measles, mumps, rubella)") AND the recorded-doses
  // list (the seeded MMR dose), so match all occurrences.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const mmr = await canvas.findAllByText(/mmr/i);
    await expect(mmr.length).toBeGreaterThan(0);
  },
};

// This page has NO dialog trigger, tab, view toggle, or disclosure — every action button writes
// (Mark given today / Delete dose / Record dose), all of which are forbidden here. The one safe,
// non-writing interactive control is the "Record a dose" form's Vaccine <select> (a
// segmented-style catalog picker). We drive it through several values and assert the selection
// updates in place, without ever submitting the form. The role is "owner", so WriteGate renders
// the card and the select is present.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const vaccine = await canvas.findByLabelText("Vaccine");
    await expect(vaccine).toHaveValue("hepb"); // default = VACCINES[0] (Hepatitis B)
    await userEvent.selectOptions(vaccine, "mmr");
    await expect(vaccine).toHaveValue("mmr");
    await userEvent.selectOptions(vaccine, "influenza");
    await expect(vaccine).toHaveValue("influenza");
  },
};
