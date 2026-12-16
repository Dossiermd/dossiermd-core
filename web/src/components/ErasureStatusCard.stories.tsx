import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import type { Schemas } from "@/lib/schema";
import { ErasureStatusCard } from "./ErasureStatusCard";

const meta = {
  title: "Shared/Erasure status",
  component: ErasureStatusCard,
  tags: ["autodocs"],
  args: { requestId: "erase-request" },
  decorators: [withApp((client) => {
    // Seed both states without network or timer-driven changes in the story harness.
    client.setQueryDefaults(["erasure-request"], { enabled: false });
    const accepted: Schemas["ErasureRequestOut"] = {
      id: "erase-request", scope: "family", status: "accepted",
      accepted_at: "2026-10-04T12:00:00Z", completed_at: null,
    };
    client.setQueryData(["erasure-request", accepted.id], accepted);
    client.setQueryData(["erasure-request", "completed-request"], {
      ...accepted, id: "completed-request", status: "completed",
      completed_at: "2026-10-04T12:00:03Z",
    } satisfies Schemas["ErasureRequestOut"]);
  })],
} satisfies Meta<typeof ErasureStatusCard>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Deleting: Story = {
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByRole("status")).toHaveTextContent("Deleting…");
  },
};

export const Deleted: Story = {
  args: { requestId: "completed-request" },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByRole("status")).toHaveTextContent("Deleted");
  },
};
