import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { pageParameters, withApp } from "../../.storybook/withApp";
import { SharingPage } from "./SharingPage";

// SharingPage composes SharingAccessCard + AutoSharingCard. It takes no route param and
// reads no active member, so plain withApp() (default demo user) is enough. All the cards'
// data access is guarded (?. / ?? []), so the empty state renders fine; we seed the shares
// overview with an empty list so the "not sharing anything" state shows without a network call.
const meta = {
  title: "Pages/Sharing",
  component: SharingPage,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["shares-overview", "fam_demo"], { items: [] });
    }),
  ],
} satisfies Meta<typeof SharingPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Expand the "Advanced sharing settings" disclosure on the AutoSharingCard and assert the
// advanced controls (hidden while collapsed — Radix Collapsible unmounts its content) are
// revealed. A pure UI reveal that needs no seeded policy/usage data, so it's deterministic.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // Collapsed to start: the advanced "Share up to" control isn't mounted yet.
    expect(canvas.queryByLabelText("Share up to")).toBeNull();

    await userEvent.click(canvas.getByRole("button", { name: "Advanced sharing settings" }));

    // After expanding, the advanced rows are revealed.
    await waitFor(() => expect(canvas.getByLabelText("Share up to")).toBeInTheDocument());
    expect(canvas.getByLabelText("Hereditary only")).toBeInTheDocument();
  },
};
