import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { demoUnit, withApp, pageParameters } from "../../.storybook/withApp";
import type { UnitUsage } from "@/lib/types";
import { PlanSummaryCard } from "./PlanSummaryCard";

export const planUsageFixture: UnitUsage = {
  members_used: 2, member_seats: 3, users_used: 1, user_seats: null,
  storage_used_bytes: 1024, storage_quota_bytes: 1000000, upload_limits: { file_bytes: 26214400, total_bytes: 104857600, files: 200 }, preferred_taxonomy: "icd10",
  nutrition_units: "metric", default_private: false, hide_past_reminders: true,
  caregiver_digest_enabled: false, digest_email_enabled: false, archive_import_enabled: false,
  billing_enabled: false, plan: "free", plan_status: "none", cancel_at_period_end: false,
  plan_summary: { mode: "early_access", display_name: "Early access",
    included_features: [{ key: "measurements", label: "Measurements" }],
    excluded_features: [{ key: "voice", label: "Voice — unavailable on this instance" }],
    upgrade_available: false, manage_available: false },
};
const meta = { title: "Settings/Plan summary", component: PlanSummaryCard, parameters: pageParameters,
  excludeStories: ["planUsageFixture"], args: { variant: "summary" },
} satisfies Meta<typeof PlanSummaryCard>;
export default meta;
type Story = StoryObj<typeof meta>;
export const EarlyAccess: Story = {
  decorators: [withApp(qc => qc.setQueryData(["usage", demoUnit.id], planUsageFixture))],
  play: async ({ canvasElement }) => { const canvas = within(canvasElement); await expect(canvas.getByText("Early access")).toBeVisible(); await expect(canvas.getByRole("link", { name: "Plan & limits" })).toHaveAttribute("href", "/plan"); },
};
export const SelfHosted: Story = {
  decorators: [withApp(qc => qc.setQueryData(["usage", demoUnit.id], { ...planUsageFixture, plan_summary: { ...planUsageFixture.plan_summary, mode: "self_hosted", display_name: "Self-hosted" } }))],
};
export const Unavailable: Story = {
  decorators: [withApp(qc => qc.setQueryData(["usage", demoUnit.id], { ...planUsageFixture, plan_summary: null, member_seats: 0, user_seats: 0, storage_quota_bytes: 0 }))],
  play: async ({ canvasElement }) => { const canvas = within(canvasElement); await expect(canvas.getByText("Plan details unavailable")).toBeVisible(); await expect(canvas.getByText("People · of 0")).toBeVisible(); },
};
