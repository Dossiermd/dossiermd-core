import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { withApp, pageParameters } from "../../.storybook/withApp";
import type { Invitation } from "@/lib/types";
import { UsersPage } from "./UsersPage";

// UsersPage reads the active unit (owner role) and two lists: memberships (always) and
// invitations (when the caller can manage — the demo owner can). All row/pending access is
// ?.-guarded, so seeding both queries with [] gives a clean empty-state smoke render and
// avoids any mount-time network fetch. No route param, no active-member context.
// Per-story decorators (not one on meta): the pending-invite story seeds a different
// invitations list, and stacking two withApp wrappers would nest a <MemoryRouter>.
const emptyLists = withApp((qc) => {
  qc.setQueryData(["memberships", "fam_demo"], []);
  qc.setQueryData(["invitations", "fam_demo"], []);
});

const meta = {
  title: "Pages/Users",
  component: UsersPage,
  parameters: pageParameters,
} satisfies Meta<typeof UsersPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = { decorators: [emptyLists] };

// The seeded page renders the empty state (no memberships/invitations), so its only interactive
// control is the owner's "Invite user" dialog trigger. Open it (portaled to document.body) and
// type into the email field — a safe multi-step interaction that never submits the invite.
export const Interactive: Story = {
  decorators: [emptyLists],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /invite user/i }));
    const dialog = within(await within(document.body).findByRole("dialog"));
    const email = await dialog.findByLabelText(/email/i);
    await userEvent.type(email, "sam@example.com");
    await expect(email).toHaveValue("sam@example.com");
  },
};

// Two pending invites of DIFFERENT kinds. A join invite shows the role it grants here; a
// graduation invite grants no membership (its role is dead data), so the row says what it
// actually offers and carries an "Own account" badge. Dates are fixed so the row never
// flips to "expired".
const pendingInvites: Invitation[] = [
  {
    id: "inv_join",
    family_id: "fam_demo",
    email: "sam@example.com",
    role: "member",
    status: "pending",
    member_id: null,
    kind: "join",
    created_at: "2026-01-05T10:00:00Z",
    expires_at: "2099-01-01T00:00:00Z",
    token: "tok_join",
  },
  {
    id: "inv_grad",
    family_id: "fam_demo",
    email: "robin@example.com",
    role: "member",
    status: "pending",
    member_id: "mem_child",
    kind: "graduation",
    created_at: "2026-01-06T10:00:00Z",
    expires_at: "2099-01-01T00:00:00Z",
    token: "tok_grad",
  },
];

export const PendingInvites: Story = {
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["memberships", "fam_demo"], []);
      qc.setQueryData(["invitations", "fam_demo"], pendingInvites);
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/invited as/i)).toBeVisible();
    await expect(canvas.getByText(/invited to set up their own account/i)).toBeVisible();
    await expect(canvas.getByText("Own account")).toBeVisible();
  },
};
