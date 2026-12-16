import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, demoTravelCatalog, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { TravelPage } from "./TravelPage";

// TravelPage is member-scoped via useMemberRoute → useActiveMember, which throws unless an
// ActiveMemberProvider is present (it is NOT part of withApp), so the no-prop wrapper supplies
// it INSIDE withApp's Auth/Unit/Query contexts. Default route "/" is fine — it reads no route
// param. We seed the members list (so the chips render and the active person resolves to self)
// and the travel catalog (["travel-catalog", "fam_demo"]) so the page renders its destination
// picker + vaccines/medications/advice. destKey starts "", so `dest` falls back to
// destinations[0] (Thailand) — the page populates without needing a selection. Self's
// immunisations are seeded (none yet): the Record buttons are offered only once that read has
// landed — an unseeded read rejects here, and the page then (rightly) offers none.
function TravelPageStory() {
  return (
    <ActiveMemberProvider>
      <TravelPage />
    </ActiveMemberProvider>
  );
}

const meta = {
  title: "Pages/Travel",
  component: TravelPageStory,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["travel-catalog", "fam_demo"], demoTravelCatalog);
      qc.setQueryData(["immunizations", "fam_demo", "mem_self"], []);
    }),
  ],
} satisfies Meta<typeof TravelPageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The default destination (Thailand) renders its recommended vaccines — a clear signal the
    // catalog is seeded and the destination list resolved to destinations[0].
    expect((await canvas.findAllByText(/hepatitis a/i)).length).toBeGreaterThan(0);
    expect((await canvas.findAllByText(/thailand/i)).length).toBeGreaterThan(0);
  },
};

// Safe multi-step interaction: the page scopes its travel guidance by person via a row of member
// filter chips (three members are seeded, so the chips render). Jane (self) starts selected; the
// page's only "Add" affordances are write mutations (Record vaccine / Add medication) and the
// destination <select> has a single seeded option, so re-scoping to another person is the safe,
// read-only interaction here — clicking John's chip changes the active member (URL/global state,
// no write). Assert his chip flips to the pressed/selected state.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const johnChip = await canvas.findByRole("button", { name: /john/i, pressed: false });
    await userEvent.click(johnChip);
    expect(await canvas.findByRole("button", { name: /john/i, pressed: true })).toBeInTheDocument();
  },
};
