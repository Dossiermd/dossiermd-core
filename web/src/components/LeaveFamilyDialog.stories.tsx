import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import { LeaveFamilyDialog } from "./LeaveFamilyDialog";

const meta = {
  title: "Shared/Leave family",
  component: LeaveFamilyDialog,
  decorators: [withApp((qc) => qc.setQueryData(["twofa-status"], { enabled: false }))],
  args: {
    familyId: "fam_demo", familyName: "Doe family", isLastOwner: false,
    candidates: [{ user_id: "user_robin", display_name: "Robin" }],
  },
} satisfies Meta<typeof LeaveFamilyDialog>;
export default meta;
type Story = StoryObj<typeof meta>;

export const SharedFamily: Story = {
  play: async ({ canvasElement }) => {
    await userEvent.click(within(canvasElement).getByRole("button", { name: "Leave family…" }));
    const dialog = within(document.body).getByRole("dialog", { name: "Leave Doe family?" });
    await expect(within(dialog).getByRole("radio", { name: "Everything stays with the family" })).toBeChecked();
    await userEvent.click(within(dialog).getByRole("radio", { name: "Nothing stays — remove me completely" }));
    await expect(within(dialog).getByRole("radio", { name: "Nothing stays — remove me completely" })).toBeChecked();
  },
};

export const LastOwner: Story = {
  args: { isLastOwner: true },
  play: async ({ canvasElement }) => {
    await userEvent.click(within(canvasElement).getByRole("button", { name: "Leave family…" }));
    const dialog = within(within(document.body).getByRole("dialog"));
    await userEvent.selectOptions(dialog.getByLabelText("New owner"), "user_robin");
    await expect(dialog.getByLabelText("New owner")).toHaveValue("user_robin");
  },
};
