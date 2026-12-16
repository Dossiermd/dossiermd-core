import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { CareTeamPage } from "./CareTeamPage";
import { completeHistoryOf } from "@/lib/historyPage";

// CareTeamPage is unit-scoped (useUnit from withApp), no route param and no active-member
// context. Its two queries (members + care-providers) are enabled once familyId resolves, so
// we seed both: demoMembers for the roster and an empty provider list, which renders the
// "No providers yet" empty state — a clean smoke render with no unconditional data access to
// crash on (providers.data ?? [] and members.data?.find are both guarded).
const meta = {
  title: "Pages/CareTeam",
  component: CareTeamPage,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["care-providers", "fam_demo"], completeHistoryOf([]));
    }),
  ],
} satisfies Meta<typeof CareTeamPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Safe multi-step interaction: the empty state ("No providers yet") surfaces an "Add provider"
// button (owner role → WriteGate renders). Clicking it OPENS the Radix add-provider dialog — no
// write. The dialog renders in a portal on document.body, so we assert within(document.body).
// (Two triggers exist — the page-header action and the empty-state action — both render the same
// ProviderDialog, so we click the first.)
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const [addButton] = await canvas.findAllByRole("button", { name: /add provider/i });
    await userEvent.click(addButton);

    const body = within(document.body);
    const dialog = await body.findByRole("dialog");
    await expect(dialog).toBeInTheDocument();
    // The dialog's title + name field confirm the add flow opened (nothing submitted).
    await expect(within(dialog).getByText(/add a provider/i)).toBeInTheDocument();
    await expect(within(dialog).getByLabelText(/name/i)).toBeInTheDocument();
  },
};
