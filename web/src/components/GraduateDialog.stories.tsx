import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import type { Member } from "@/lib/types";
import { GraduateDialog } from "./GraduateDialog";

// The "hand their record over" invite: a managed person is offered their OWN account, taking
// a copy of their record with them. It's a connected component (TanStack mutation), so it
// renders through the shared withApp decorator; nothing is seeded because it issues no
// queries. Stories never SUBMIT — the mutation would hit a dead api in the harness — they
// exercise the form itself (email, retention choice, keep-connected switch), which is also
// what the axe pass needs to see.
const member: Member = {
  id: "mem_teen",
  display_name: "Robin Doe",
  relationship_label: "Child",
  sex: "female",
  birth_year: 2008,
  birth_date: "2008-05-10",
  is_deceased: false,
  deceased_on: null,
  deceased_on_approximate: false,
  blood_type: null,
  is_self: false,
  user_id: null,
  has_photo: false,
  linked_unit_name: null,
};

const meta = {
  title: "Shared/Graduate dialog",
  component: GraduateDialog,
  tags: ["autodocs"],
  args: { familyId: "fam_demo", member },
  decorators: [withApp()],
} satisfies Meta<typeof GraduateDialog>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Closed — just the discreet person-page trigger. */
export const Default: Story = {};

/** Opened: the invite form, defaulting to a full copy staying behind + families connected. */
export const Open: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: /set up their own account/i }));

    const body = within(document.body);
    await expect(await body.findByText(/set robin doe up with their own account/i)).toBeVisible();
    await expect(body.getByLabelText(/their email/i)).toBeVisible();
  },
};

/** Filling it in and choosing a purge retention reveals the "data will be removed" warning. */
export const PurgeRetention: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: /set up their own account/i }));

    const body = within(document.body);
    const email = await body.findByLabelText(/their email/i);
    await userEvent.type(email, "robin@example.com");
    await expect(email).toHaveValue("robin@example.com");

    await userEvent.click(body.getByRole("radio", { name: /basic profile only/i }));
    await expect(await body.findByText(/will be removed from this family/i)).toBeVisible();
  },
};
