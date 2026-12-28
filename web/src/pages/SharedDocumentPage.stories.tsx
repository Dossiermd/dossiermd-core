import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { KDF_PARAMS } from "@/lib/outwardSeal";
import { capabilityKey } from "@/lib/useCapability";
import { pageParameters, withApp } from "../../.storybook/withApp";
import { SharedDocumentPage } from "./SharedDocumentPage";

// SharedDocumentPage is the PUBLIC, pre-auth viewer opened from a `/share#token=…&k=…` link (the
// retired `/s/<token>` is refused); withApp lands on /share with a ready handle
// and the meta is seeded under the capability's nonsecret key; user is null (no auth,
// no ActiveMemberProvider). We seed the meta query with requires_password so the page renders
// the password gate — the no-password path would auto-fire a file fetch (network) on mount.
const meta = {
  title: "Pages/SharedDocument",
  component: SharedDocumentPage,
  parameters: pageParameters,
  decorators: [
    withApp(
      (qc, cap) => {
        qc.setQueryData(capabilityKey(cap!, "document-meta"), {
          kind: "document",
          requires_password: true,
          needs_link_key: true,
          kdf: { salt: "AwMDAwMDAwMDAwMDAwMDAw", params: KDF_PARAMS },
          expires_at: "2026-12-31T00:00:00Z",
        });
      },
      { user: null, route: `/share#token=tok_1&k=${"A".repeat(43)}`, routePath: "/share" },
    ),
  ],
} satisfies Meta<typeof SharedDocumentPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Safe multi-step interaction: the seeded meta gates on a password, so the page renders the
// PasswordGate. Type into the password field and assert the value updated — never clicking the
// "View file" submit (which would hit the dead api). The gate is inline, so query canvasElement.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const field = await canvas.findByLabelText(/file password/i);
    await userEvent.type(field, "hunter2");
    await expect(field).toHaveValue("hunter2");
  },
};
