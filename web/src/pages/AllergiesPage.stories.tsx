import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, demoRecords, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AllergiesPage } from "./AllergiesPage";

// AllergiesPage is a member-scoped page: useMemberRoute → useActiveMember requires an
// ActiveMemberProvider, which withApp doesn't supply. We nest it INSIDE withApp's providers
// (it reads the Auth/Unit/Query context withApp sets up) so the hook resolves. Populated:
// seeding members resolves the active person to mem_self, and seeding their records surfaces
// the "Penicillin" allergy row (demoRecords' Type 2 diabetes is a condition, filtered out here).
// The seed is per-STORY (not on meta) so the empty-state story can seed no records — decorators
// compose rather than replace, and a second withApp would nest a MemoryRouter inside another.
const decorate = (records: typeof demoRecords): Decorator => {
  const base = withApp((qc) => {
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(["records", "fam_demo", "complete", "all"], records);
  });
  return (Story, ctx) =>
    base(
      () => (
        <ActiveMemberProvider>
          <Story />
        </ActiveMemberProvider>
      ),
      ctx,
    );
};

const meta = {
  title: "Pages/Allergies",
  component: AllergiesPage,
  parameters: pageParameters,
} satisfies Meta<typeof AllergiesPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  decorators: [decorate(demoRecords)],
  // The seeded Penicillin allergy renders as an active allergy row.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const hits = await canvas.findAllByText(/penicillin/i);
    await expect(hits.length).toBeGreaterThan(0);
  },
};

// "None recorded" is reassuring clinical information, so the empty state is the quiet
// EmptyState — never a blurred fake-data upsell. Asserts the plain-language heading and that
// the "Add record" action is still offered.
export const Empty: Story = {
  decorators: [decorate([])],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("heading", { name: /no known allergies or intolerances recorded/i }),
    ).toBeVisible();
    await expect(await canvas.findAllByRole("button", { name: /add record/i })).not.toHaveLength(0);
  },
};

// Opening the "Add record" dialog (owner role → WriteGate renders it). We only OPEN the
// canonical AddRecordDialog and assert its Radix dialog surfaced — never submit — so no
// write hits the dead api. The dialog renders in a portal on document.body, so we query
// there rather than within the canvas.
export const Interactive: Story = {
  decorators: [decorate(demoRecords)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /add record/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(await within(dialog).findByText(/add a record for/i)).toBeVisible();
  },
};
