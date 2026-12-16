import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoGeneticVariants, demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { GeneticsPage } from "./GeneticsPage";
import { completeHistoryOf } from "@/lib/historyPage";

// GeneticsPage is member-scoped: it resolves the active person via useMemberRoute →
// useActiveMember, which throws unless an ActiveMemberProvider is present (not part of
// withApp). The no-prop wrapper supplies the provider INSIDE withApp's Auth/Unit/Query
// contexts (which the provider itself needs). We seed the members list so the active
// person resolves to "mem_self", and seed that person's genetics query with a pathogenic
// BRCA1 variant so the page renders its populated variant list without a network call.
function GeneticsPageStory() {
  return (
    <ActiveMemberProvider>
      <GeneticsPage />
    </ActiveMemberProvider>
  );
}

const meta = {
  title: "Pages/Genetics",
  component: GeneticsPageStory,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["genetics", "fam_demo", "mem_self"], completeHistoryOf(demoGeneticVariants));
    }),
  ],
} satisfies Meta<typeof GeneticsPageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    expect((await canvas.findAllByText(/brca1/i)).length).toBeGreaterThan(0);
  },
};

// Multi-step: click the primary "Add variant" action (the demo role is owner, so the
// WriteGate renders it) to OPEN the variant dialog, then assert the dialog surfaced. Radix
// portals the dialog onto document.body, so we query there — and we never submit the form.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /add variant/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(await within(dialog).findByText(/add a variant/i)).toBeVisible();
  },
};
