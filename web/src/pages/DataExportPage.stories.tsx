import { RecentAuthDialog } from "@/components/RecentAuthDialog";
import { RECENT_AUTH_FAILED } from "@/lib/recentAuth";
import type { Meta, StoryObj } from "@storybook/react";
import { expect, screen, userEvent, waitFor, within } from "storybook/test";
import { demoUnit, withApp, pageParameters } from "../../.storybook/withApp";
import type { Schemas } from "@/lib/schema";
import type { UnitUsage } from "@/lib/types";
import { DataExportPage } from "./DataExportPage";

// DataExportPage reads the active unit (useUnit, via withApp) plus a usage query for the
// "people / files" figures in the archive header, and drives export/import through mutations.
// withApp()'s default demo user/unit is enough for a smoke render — the header stats simply
// don't render until usage resolves, which the gate assertions below don't depend on.
// withApp() lives on each STORY (not the meta) so ImportEnabled can seed its own usage query —
// two withApp() decorators would nest one MemoryRouter inside another, which react-router forbids.
const meta = {
  title: "Pages/Data export",
  component: DataExportPage,
  parameters: pageParameters,
} satisfies Meta<typeof DataExportPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = { decorators: [withApp()] };

// Acknowledging that the archive is DECRYPTED data leaving the encryption boundary
// is what unlocks the download: the button is gated (disabled) until the checkbox is
// ticked. Drive that gate and assert the button transitions disabled -> enabled.
export const Interactive: Story = {
  decorators: [withApp()],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The archive download is the gated one (the encrypted backup is "Download backup" and is
    // never gated — its contents stay encrypted, so there's nothing to acknowledge).
    const downloadBtn = canvas.getByRole("button", { name: /download my archive/i });
    expect(downloadBtn).toBeDisabled();

    const ack = canvas.getByRole("checkbox");
    await userEvent.click(ack);
    expect(ack).toBeChecked();

    await waitFor(() => expect(downloadBtn).toBeEnabled());
  },
};

// Archive import is off by default at launch (DM_ARCHIVE_IMPORT_ENABLED) — the "Import an archive"
// card only renders once the instance's usage says it's on.
const importEnabledUsage: UnitUsage = {
  billing_enabled: false,
  plan: null,
  plan_status: null,
  trial_ends_at: null,
  current_period_end: null,
  cancel_at_period_end: false,
  members_used: 3,
  member_seats: null,
  users_used: 1,
  user_seats: null,
  storage_used_bytes: 200_000_000,
  storage_quota_bytes: null, upload_limits: { file_bytes: 26214400, total_bytes: 104857600, files: 200 },
  preferred_taxonomy: "icd10",
  nutrition_units: "metric",
  default_private: false,
  hide_past_reminders: true,
  caregiver_digest_enabled: false,
  digest_email_enabled: false,
  archive_import_enabled: true,
};

export const ImportEnabled: Story = {
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["usage", demoUnit.id], importEnabledUsage);
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText(/import an archive/i)).toBeVisible();
    await expect(canvas.getByRole("button", { name: /choose a file/i })).toBeVisible();
  },
};

// "Delete this family" — owner-only whole-family crypto-shred. demoUnit's
// role is "owner" so the card renders by default; seed the preview + 2FA-status queries the
// dialog reads on open (both GET, so the harness's mutation-echo proxy leaves them real/
// rejecting otherwise — see .storybook/vitest.setup.ts) and drive the DELETE + password gate.
const erasePreviewFixture: Schemas["FamilyErasePreviewOut"] = {
  members: 4,
  logins_affected: 2,
  records: 128,
  documents: 12,
  shares_revoked: 3,
};

export const DeleteFamily: Story = {
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["erase-preview", demoUnit.id], erasePreviewFixture);
      qc.setQueryData(["twofa-status"], { enabled: false });
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: /delete this family…/i }));
    // The confirm dialog renders through a Radix Portal onto document.body, outside
    // canvasElement — query it via `screen`, not `canvas`.
    await expect(screen.getByText("128")).toBeVisible();
    const confirmBtn = screen.getByRole("button", { name: "Delete everything" });
    expect(confirmBtn).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Your password"), "hunter2");
    expect(confirmBtn).toBeDisabled();
    await userEvent.type(screen.getByLabelText('Type "DELETE" to confirm'), "DELETE");
    await waitFor(() => expect(confirmBtn).toBeEnabled());
  },
};

// The canonical prompt uses the same named controls and wrapping action layout on every entry.
export const RecentAuthPrompt: Story = {
  render: () => <RecentAuthDialog open factorRequired busy={false} error={RECENT_AUTH_FAILED}
    onPassword={() => {}} onPasskey={() => {}} onCancel={() => {}} />,
  play: async () => {
    await expect(screen.getByRole("dialog", {name: "Confirm it's you"})).toBeVisible();
    await expect(screen.getByLabelText("Current password")).toBeVisible();
    await expect(screen.getByRole("button", {name: "Cancel"})).toBeEnabled();
  },
};
