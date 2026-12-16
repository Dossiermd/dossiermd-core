import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, demoNewbornLogs, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { NewbornPage } from "./NewbornPage";
import { completeHistoryOf } from "@/lib/historyPage";

// NewbornPage resolves the globally-selected person via useMemberRoute → useActiveMember, which
// throws unless an ActiveMemberProvider is present (it is NOT part of withApp). Newborn is a
// child-centric page, so we mount it through a "/newborn/:memberId" route pointed at the child
// (mem_child, who demoNewbornLogs belongs to): useMemberRoute reads the path segment, so
// activeMember resolves to "mem_child" and the header reads "for Robin Doe". We seed the members
// list (also read by the provider) and that child's newborn logs (a completed nursing feed + a
// wet nappy) so the page renders its populated day list with no network call.
function NewbornPageStory() {
  return (
    <ActiveMemberProvider>
      <NewbornPage />
    </ActiveMemberProvider>
  );
}

const meta = {
  title: "Pages/Newborn",
  component: NewbornPageStory,
  parameters: pageParameters,
  decorators: [
    withApp(
      (qc) => {
        qc.setQueryData(["members", "fam_demo"], demoMembers);
        qc.setQueryData(["newborn", "fam_demo", "mem_child"], completeHistoryOf(demoNewbornLogs));
      },
      { route: "/newborn/mem_child", routePath: "/newborn/:memberId" },
    ),
  ],
} satisfies Meta<typeof NewbornPageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  // The seeded nursing feed renders as "Nursing · Left · 20 m" via newbornEntryLine in the
  // day list.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const nursing = await canvas.findAllByText(/nursing/i);
    await expect(nursing.length).toBeGreaterThan(0);
  },
};

// Opening the "Bottle / pump" quick-log surfaces the BottleDialog (a Radix Dialog rendered in a
// portal on document.body) — a safe, read-only open (we never submit it, so no dead-api write).
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /bottle \/ pump/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(
      await within(dialog).findByText(/log a bottle or pumping session/i),
    ).toBeVisible();
  },
};
