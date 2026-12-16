import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { withApp, pageParameters } from "../../.storybook/withApp";
import { NotificationsPage } from "./NotificationsPage";

// NotificationsPage reads useUnit (from withApp) and a single useQuery
// (["notifications", familyId]) that is `enabled` because the demo unit resolves.
// It uses no route param and no ActiveMemberProvider. Its only data access is guarded
// (notifications.data ?? []), but seeding the list with [] renders a deterministic empty
// state and keeps the enabled query from firing a network call.
const meta = {
  title: "Pages/Notifications",
  component: NotificationsPage,
  parameters: pageParameters,
  decorators: [withApp((qc) => qc.setQueryData(["notifications", "fam_demo"], []))],
} satisfies Meta<typeof NotificationsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// The meta seeds the notifications list with [], so the page renders only its empty
// state. There is no safe, non-writing multi-step interaction available: this page has
// no text inputs, filters, or disclosures, and its only controls (Mark all read /
// Snooze / opening a row) require seeded notifications AND are mutations/navigation
// (forbidden in the dead-api harness). So Interactive is a minimal re-assert of the
// empty-state surface. See `concern`.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const heading = await canvas.findByText("Nothing to see here");
    await expect(heading).toBeVisible();
    await expect(
      canvas.getByText("Reminders and family updates will show up here."),
    ).toBeVisible();
  },
};
