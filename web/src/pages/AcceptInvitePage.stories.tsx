import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { capabilityKey } from "@/lib/useCapability";
import { withApp, pageParameters } from "../../.storybook/withApp";
import type { InvitationLookup } from "@/lib/types";
import { AcceptInvitePage } from "./AcceptInvitePage";
import { accountPolicy } from "@/components/AccountAcceptanceFields.fixtures";

// Public pre-auth page opened from `/accept-invite#token=…`: withApp captures the fragment and
// the preview query is keyed on the capability's nonsecret generation. We seed that query
// with a valid invite so the accept form renders (no mount-time network fetch). user: null.
const invite: InvitationLookup = {
  valid: true,
  email: "sam@example.com",
  family_name: "Doe family",
  invited_name: null,
  kind: "join",
};

// The other offer the same link can carry: a graduation invite hands the named person their
// record so they set up their OWN account. Different heading/subtitle/button, no name field
// (the server takes it from the person record) — seeded under its own token.
const graduationInvite: InvitationLookup = {
  valid: true,
  email: "robin@example.com",
  family_name: "Doe family",
  invited_name: "Robin Doe",
  kind: "graduation",
};

// Per-story decorators (not one on meta): each kind of invite needs its own token in the
// route, and stacking two withApp wrappers would nest a <MemoryRouter> inside another.
const joinInvite = withApp((qc, cap) => {
  qc.setQueryData(capabilityKey(cap!, "invite-preview"), invite);
  qc.setQueryData(["account-policy"], accountPolicy);
}, {
  user: null,
  route: "/accept-invite#token=tok_1",
});

const meta = {
  title: "Pages/AcceptInvite",
  component: AcceptInvitePage,
  parameters: pageParameters,
} satisfies Meta<typeof AcceptInvitePage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = { decorators: [joinInvite] };

// The create-account fixture has invited_name:null, so the accept form asks for a name and a
// password. Safe multi-step: type into both editable fields and assert their values — never submit
// (the "Continue" button hits a dead api in the harness).
export const Interactive: Story = {
  decorators: [joinInvite],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const name = await canvas.findByLabelText(/your name/i);
    await userEvent.type(name, "Sam Carter");
    await expect(name).toHaveValue("Sam Carter");

    const password = await canvas.findByLabelText(/^password$/i);
    await userEvent.type(password, "hunter2hunter2");
    await expect(password).toHaveValue("hunter2hunter2");
    const confirmations = canvas.getAllByRole("checkbox");
    await expect(confirmations).toHaveLength(3);
    for (const checkbox of confirmations) await expect(checkbox).not.toBeChecked();
  },
};

/** A handover link that lost its key on the way: said before any form. */
export const IncompleteLink: Story = {
  decorators: [
    withApp((qc, cap) => {
      qc.setQueryData(capabilityKey(cap!, "invite-preview"), { ...graduationInvite, needs_key: true });
    }, {
      user: null,
      route: "/accept-invite#token=tok_grad",
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("This link is incomplete")).toBeVisible();
    await expect(canvas.queryByLabelText(/password/i)).toBeNull();
  },
};

// The graduation branch: heading/subtitle name the person + the family handing the record
// over, the name is read-only, and the submit says what it does. Not submitted (the register-
// and-graduate call would hit a dead api here, and its success path reveals a recovery phrase).
export const Graduation: Story = {
  decorators: [
    withApp((qc, cap) => {
      qc.setQueryData(capabilityKey(cap!, "invite-preview"), graduationInvite);
      qc.setQueryData(["account-policy"], accountPolicy);
    }, {
      user: null,
      route: "/accept-invite#token=tok_grad",
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/take ownership of your health record/i)).toBeVisible();
    await expect(await canvas.findByLabelText(/name/i)).toHaveValue("Robin Doe");
    await expect(
      canvas.getByRole("button", { name: /Continue/i }),
    ).toBeVisible();
  },
};
