import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { withApp } from "../../.storybook/withApp";
import { AccountActions } from "@/pages/SettingsPage";
import type { Schemas } from "@/lib/schema";

const preview: Schemas["ClosePreviewOut"] = {
  erase: [{ family_id: "solo", name: "Personal family", members: 1, records: 3, documents: 2 }],
  shared: [{ family_id: "shared", name: "Doe family", is_last_owner: true, left_without_owner: false, candidates: [{ user_id: "user_robin", display_name: "Robin" }] }],
};
const meta = {
  title: "Shared/Close account",
  component: AccountActions,
  decorators: [withApp((qc) => {
    qc.setQueryData(["close-account-preview"], preview);
    qc.setQueryData(["twofa-status"], { enabled: true });
  })],
} satisfies Meta<typeof AccountActions>;
export default meta;
type Story = StoryObj<typeof meta>;

export const PreviewAndChoices: Story = {
  play: async ({ canvasElement }) => {
    await userEvent.click(within(canvasElement).getByRole("button", { name: "Close account…" }));
    const dialog = within(within(document.body).getByRole("dialog"));
    await expect(dialog.getByText("Personal family")).toBeVisible();
    await userEvent.click(dialog.getByRole("radio", { name: "Only my name stays" }));
    await userEvent.selectOptions(dialog.getByLabelText("New owner"), "user_robin");
    await expect(dialog.getByLabelText("Your password")).toBeVisible();
    await expect(dialog.getByLabelText("Authentication code")).toBeVisible();
  },
};
