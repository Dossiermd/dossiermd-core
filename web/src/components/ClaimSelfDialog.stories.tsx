import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { Meta, StoryObj } from "@storybook/react";
import { expect, fn, within } from "storybook/test";
import { demoUnit, withApp } from "../../.storybook/withApp";
import type { Member } from "@/lib/types";
import { ClaimSelfDialog } from "./ClaimSelfDialog";

// ClaimSelfDialog fetches its own member (useQuery, enabled: open) to catch a STALE suggestion,
// so it needs the query-client/auth/unit stack withApp provides — seeded with the target
// person's data at the query's exact key, the same way page stories seed their queries.
const targetMember: Member = {
  id: "mem_target",
  display_name: "Alex Doe",
  relationship_label: null,
  sex: null,
  birth_year: null,
  birth_date: null,
  is_deceased: false,
  deceased_on: null,
  deceased_on_approximate: false,
  blood_type: null,
  is_self: false,
  user_id: null,
  has_photo: false,
  linked_unit_name: null,
};

function ClaimStory(props: React.ComponentProps<typeof ClaimSelfDialog>) {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const getMember = api.getMember;
    api.getMember = async () => targetMember;
    setReady(true);
    return () => { api.getMember = getMember; };
  }, []);
  return ready ? <ClaimSelfDialog {...props} /> : null;
}

const meta = {
  title: "Shared/Claim self dialog",
  component: ClaimSelfDialog,
  render: (args) => <ClaimStory {...args} />,
  tags: ["autodocs"],
  args: {
    familyId: demoUnit.id,
    memberId: targetMember.id,
    open: true,
    onOpenChange: fn(),
  },
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["member", demoUnit.id, targetMember.id], targetMember);
    }),
  ],
} satisfies Meta<typeof ClaimSelfDialog>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The archive marked an unclaimed person as its exporter's own self — the dialog offers to
 * link the caller's login to them. The dialog content is portaled to document.body. */
export const Default: Story = {
  play: async () => {
    const body = within(document.body);
    await expect(await body.findByText(/link your login/i)).toBeVisible();
    await expect(body.getByText(/an archive suggestion is not permission/i)).toBeVisible();
    await expect(await body.findByRole("button", { name: /link my login/i })).toBeVisible();
  },
};
