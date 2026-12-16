import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { InsurancePage } from "./InsurancePage";
import { completeHistoryOf } from "@/lib/historyPage";

// InsurancePage is unit-scoped (useUnit → activeUnit from withApp's demoUnit); it takes no route
// param and no active-member context. Its two queries are enabled once familyId ("fam_demo") is
// truthy, so we seed both to keep the render network-free: an empty insurance list renders the
// clean "No policies yet" empty state (all data access is guarded with ?? [] / ?.), a good smoke.
const meta = {
  title: "Pages/Insurance",
  component: InsurancePage,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      // The hub reads three empty lists → the Overview empty state renders; all access is guarded.
      qc.setQueryData(["insurance", "fam_demo"], completeHistoryOf([]));
      qc.setQueryData(["insurance-claims", "fam_demo"], completeHistoryOf([]));
      qc.setQueryData(["medical-expenses", "fam_demo"], completeHistoryOf([]));
    }),
  ],
} satisfies Meta<typeof InsurancePage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Safe multi-step interaction across the hub: switch to the Policies tab, open the "Add policy"
// dialog (owner role → WriteGate renders it), and assert the Radix dialog surfaces. No form submit.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("tab", { name: /policies/i }));
    const [addButton] = await canvas.findAllByRole("button", { name: /add policy/i });
    await userEvent.click(addButton);

    const body = within(document.body);
    const dialog = await body.findByRole("dialog");
    await expect(within(dialog).getByText("Add a policy")).toBeInTheDocument();
    await expect(within(dialog).getByLabelText("Insurer")).toBeInTheDocument();
  },
};
