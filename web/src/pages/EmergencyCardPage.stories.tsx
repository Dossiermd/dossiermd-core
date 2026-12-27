import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { personRecordsQuery } from "@/lib/allRecords";
import { completeHistoryOf } from "@/lib/historyPage";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { EmergencyCardPage } from "./EmergencyCardPage";

const robin = { ...demoMembers[2], blood_type: "O+" };
const record = (id: string, over: object) => ({
  id, member_id: robin.id, body: null, details: null, ended_on: null, exclude_from_processing: false, ...over,
});

const noted = (rows: unknown[]) => ({ rows, privateLeftOut: false });

const meta = {
  title: "Pages/EmergencyCard",
  component: EmergencyCardPage,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], [...demoMembers.slice(0, 2), robin]);
      qc.setQueryData(personRecordsQuery("fam_demo", robin.id).queryKey, noted([
        record("rec_1", {
          record_type: "allergy", title: "Peanuts", body: "Carries an adrenaline auto-injector.",
          details: { severity: "life-threatening", reaction: "Anaphylaxis" },
        }),
        record("rec_2", { record_type: "allergy", title: "Amoxicillin", ended_on: "2025-02-01", details: { severity: "mild", reaction: "Rash" } }),
        record("rec_3", { record_type: "condition", title: "Asthma", exclude_from_processing: true }),
      ]) as never);
      qc.setQueryData(["supplements", "fam_demo", robin.id, "medication", "noted"], noted([{
        id: "med_1", member_id: robin.id, kind: "medication", name: "Salbutamol inhaler", active: true, course_complete: false,
        frequency: "as_needed", dose: 2, dose_unit: "puffs", schedule: null, reminder_times: [], exclude_from_processing: false,
      }]) as never);
      qc.setQueryData(["care-providers", "fam_demo", "member", robin.id], completeHistoryOf([{
        id: "prov_1", member_id: robin.id, name: "Rosa Doe", phone: "+44 20 7946 0123", contact_relationship: "Aunt",
        roles: ["emergency_contact"], record_ids: [],
      }]) as never);
    }, { route: `/people/${robin.id}/emergency-card`, routePath: "/people/:memberId/emergency-card" }),
  ],
} satisfies Meta<typeof EmergencyCardPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/Carries an adrenaline auto-injector/)).toBeInTheDocument();
    await expect(canvas.getByRole("link", { name: "Call Rosa Doe, +44 20 7946 0123" })).toHaveAttribute("href", "tel:+442079460123");
  },
};
