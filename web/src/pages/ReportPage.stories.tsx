import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { capabilityKey } from "@/lib/useCapability";
import { pageParameters, withApp } from "../../.storybook/withApp";
import { ReportPage } from "./ReportPage";

// ReportPage is a PUBLIC, pre-auth page opened from a `/report#token=…&k=…` share link; withApp
// captures it like the module entry and lands on the tokenless /report with a ready handle.
// { user: null } models the no-auth session. We seed the no-PHI meta probe and the opened report
// under the capability's nonsecret keys (no password attempt yet: unlock 0) so the
// page skips the loading/password gates and renders. sections=[] keeps every optional section off
// (they're each guarded by has()), so no unconditional data access can crash the render.
const meta = {
  title: "Pages/Report",
  component: ReportPage,
  parameters: pageParameters,
  decorators: [
    withApp(
      (qc, cap) => {
        qc.setQueryData(capabilityKey(cap!, "report-meta"), {
          requires_password: false,
          needs_link_key: true,
          kdf: null,
          expires_at: "2026-02-01T00:00:00Z",
        });
        qc.setQueryData(capabilityKey(cap!, "report-sealed", 0), { asOf: "2026-01-01T00:00:00Z", report: {
          member_name: "Jane Doe",
          generated_at: "2026-01-01T00:00:00Z",
          expires_at: "2026-02-01T00:00:00Z",
          sections: [],
          profile: null,
          records: [],
          measurements: [],
          labs: [],
          immunizations: [],
          hereditary: [],
          supplements: [],
          documents: [],
          cycle: null,
        } });
      },
      { user: null, route: `/report#token=tok_1&k=${"A".repeat(43)}`, routePath: "/report" },
    ),
  ],
} satisfies Meta<typeof ReportPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// This public report renders read-only with the seeded fixtures (requires_password: false,
// sections: []) — no text inputs, filters, tabs, or disclosures. Its one interactive control is
// a "Print / Save PDF" button that opens the OS print dialog (unsafe to click in a browser test),
// and the password-gate input is never mounted because meta seeds requires_password: false (which
// I can't change). So this is a minimal re-assertion of a Default element rather than a driven
// multi-step interaction — see the reported `concern`.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const heading = await canvas.findByRole("heading", { name: "Jane Doe" });
    await expect(heading).toBeVisible();
    await expect(canvas.getByText(/read-only summary shared by the patient/i)).toBeVisible();
  },
};
