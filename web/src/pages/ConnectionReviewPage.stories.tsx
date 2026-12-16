import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { demoConnections, demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { ConnectionReviewPage } from "./ConnectionReviewPage";

// ConnectionReviewPage reads a required /connections/:connectionId route param and the active unit
// (useUnit). Seed a pending INCOMING connection (id "con_1") + members so the page finds it and
// renders the populated ConnectionCard with its Accept/Decline actions (owner role → canManage).
const meta = {
  title: "Pages/ConnectionReview",
  component: ConnectionReviewPage,
  parameters: pageParameters,
  decorators: [
    withApp(
      (qc) => {
        qc.setQueryData(["connections", "fam_demo"], demoConnections);
        qc.setQueryData(["members", "fam_demo"], demoMembers);
      },
      { route: "/connections/con_1", routePath: "/connections/:connectionId" },
    ),
  ],
} satisfies Meta<typeof ConnectionReviewPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Multi-step (mutation — safe now that the api mutation layer is mocked): the seeded incoming
// request renders; click "Accept" → the scope disclosure dialog opens (nothing sent yet) →
// "Accept & connect" → acceptConnection resolves → onSuccess shows an "Updated" toast.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/smith family/i)).toBeVisible();
    await userEvent.click(await canvas.findByRole("button", { name: /^accept$/i }));
    // The dialog is a Radix portal on document.body, outside the story canvas.
    const dialog = await within(document.body).findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Accept & connect" }));
    // acceptConnection's onSuccess fires toast.success("Updated") (sonner → document.body).
    await waitFor(async () =>
      expect(await within(document.body).findByText(/updated/i)).toBeInTheDocument(),
    );
  },
};
