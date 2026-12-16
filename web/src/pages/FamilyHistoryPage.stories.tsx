import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { FamilyHistoryPage } from "./FamilyHistoryPage";

// FamilyHistoryPage pins the subject in ?member= and reads the header's person via useActiveMember,
// which throws unless an ActiveMemberProvider is present (not part of withApp). The no-prop
// wrapper supplies the provider INSIDE withApp's Auth/Unit/Query contexts (which the provider
// itself needs). The members seed resolves the subject to "mem_self" (the signed-in person), and
// the two subject-rooted reads (hereditary-risk / family-history, keyed by that person) are seeded
// empty. Both always refetch on mount (the page's rule — seeded data can't opt out), which
// rejects in the network-less harness: once it does, both sections show their "Couldn't load"
// panel — never the empty/all-clear copy next to a failed read.
function FamilyHistoryPageStory() {
  return (
    <ActiveMemberProvider>
      <FamilyHistoryPage />
    </ActiveMemberProvider>
  );
}

const meta = {
  title: "Pages/Family history",
  component: FamilyHistoryPageStory,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["family-history", "fam_demo", "mem_self"], { entries: [] });
      qc.setQueryData(["hereditary-risk", "fam_demo", "mem_self"], []);
    }),
  ],
} satisfies Meta<typeof FamilyHistoryPageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// FamilyHistoryPage is read-only: with the meta's fixed empty fixtures it renders only its two
// section cards and their empty / unavailable states. There is no safe multi-step interaction to
// drive — no "Add …" dialog trigger, no tab/view toggle, no filter <select>, and no reachable
// Disclosure (the inline HereditaryConditions expander exists only when there are items, which
// would need non-empty fixtures we can't seed without changing meta; the UnitSwitcher is a no-op
// and the empty-state action is plain text, not a control). So this Interactive story re-asserts
// the Default surface rather than forcing an unsafe write. See `concern`. The seeded empty
// timeline is only on screen until the mount refetch rejects, so the play waits for the settled
// state (the unavailable panel) instead of racing it.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("Your hereditary risk")).toBeInTheDocument();
    await expect(
      await canvas.findByText(/Couldn['’]t load shared family history/),
    ).toBeInTheDocument();
    await expect(canvas.queryByText("No shared family history yet")).not.toBeInTheDocument();
  },
};

// The deliberate capture — "Add a relative" opens the canonical person form with
// nothing preselected ("Choose relationship"), saved as "Save relative".
export const CaptureRelative: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    (await canvas.findByRole("button", { name: "Add a relative" })).click();
    const body = within(canvasElement.ownerDocument.body);
    const dialog = await body.findByRole("dialog", { name: "Add a relative" });
    await expect(within(dialog).getByRole("option", { name: "Choose relationship" })).toBeInTheDocument();
    await expect(within(dialog).getByRole("option", { name: "No relationship recorded" })).toBeInTheDocument();
    await expect(within(dialog).getByRole("button", { name: "Save relative" })).toBeDisabled();
  },
};
