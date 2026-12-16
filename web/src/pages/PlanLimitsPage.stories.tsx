import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { demoUnit, withApp, pageParameters } from "../../.storybook/withApp";
import { planUsageFixture } from "@/components/PlanSummaryCard.stories";
import { PlanLimitsPage } from "./PlanLimitsPage";
const meta = { title: "Pages/Plan & limits", component: PlanLimitsPage, parameters: pageParameters,
  decorators: [withApp(qc => qc.setQueryData(["usage", demoUnit.id], planUsageFixture))],
} satisfies Meta<typeof PlanLimitsPage>;
export default meta;
type Story = StoryObj<typeof meta>;
export const EarlyAccess: Story = {
  play: async ({ canvasElement }) => { const canvas = within(canvasElement); await expect(canvas.getByRole("heading", { name: "Plan & limits" })).toBeVisible(); await expect(canvas.getByText("Backup and export are available on every plan.")).toBeVisible(); },
};
