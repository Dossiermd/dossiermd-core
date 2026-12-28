import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import type { MemberLink } from "@/lib/types";
import { demoConnections, demoMembers, withApp } from "../../.storybook/withApp";
import { ConnectionLinks } from "./ConnectionLinks";

const link = (id: string, fields: Partial<MemberLink>): MemberLink => ({
  id,
  connection_id: "con_1",
  status: "pending",
  a_family_id: "fam_other",
  a_member_id: `their_${id}`,
  a_member_name: null,
  a_member_birth_year: null,
  b_family_id: "fam_demo",
  b_member_id: null,
  b_member_name: null,
  suggested_member_id: null,
  suggested_member_name: null,
  ...fields,
});

// One person linked, one offered to us by name, one offered whose name can't be read (only
// Dismiss), and the picker to offer one of ours.
const meta = {
  title: "Components/ConnectionLinks",
  component: ConnectionLinks,
  args: {
    connection: { ...demoConnections[0], status: "accepted" },
    familyId: "fam_demo",
    members: demoMembers,
    defaultOpen: true,
  },
  decorators: [
    withApp((qc) => {
      qc.setQueryData(
        ["links", "fam_demo", "con_1"],
        [
          link("l1", {
            status: "confirmed",
            a_member_name: "Jane Smith",
            b_member_id: "mem_self",
            b_member_name: "Jane Doe",
          }),
          link("l2", { a_member_name: "Johnny Doe", a_member_birth_year: 1988 }),
          link("l3", {}),
        ],
      );
    }),
  ],
} satisfies Meta<typeof ConnectionLinks>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("Johnny Doe")).toBeVisible();
    await expect(canvas.getByText(/^We can't show who this is/)).toBeVisible();
    await expect(canvas.getAllByRole("button", { name: /confirm/i })).toHaveLength(1);
  },
};
