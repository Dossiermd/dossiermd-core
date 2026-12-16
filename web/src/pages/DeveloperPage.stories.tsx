import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoFeatureFlags, demoUnit, pageParameters, withApp } from "../../.storybook/withApp";
import { sessionIdentity } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { DeveloperPage } from "./DeveloperPage";

const meta = {
  title: "Pages/Developer",
  component: DeveloperPage,
  parameters: pageParameters,
} satisfies Meta<typeof DeveloperPage>;
export default meta;
type Story = StoryObj<typeof meta>;
const emptyPage = withApp((qc) => {
  qc.setQueryData(["feature-flags"], { ...demoFeatureFlags, public_api: true });
  qc.setQueryData(["api-tokens", `${sessionIdentity()}:${demoUnit.id}:${demoUnit.role}`], []);
  qc.setQueryData(["api-scopes"], []);
  qc.setQueryData(["2fa-status"], { enabled: false });
});

export const Empty: Story = {
  decorators: [emptyPage],
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByRole("button", { name: "Create API key" })).toBeEnabled();
  },
};

export const CreateRequiresPassword: Story = {
  decorators: [emptyPage],
  play: async ({ canvasElement }) => {
    await userEvent.click(within(canvasElement).getByRole("button", { name: "Create API key" }));
    const dialog = within(await within(document.body).findByRole("dialog"));
    await expect(dialog.getByLabelText("Current password")).toHaveValue("");
    await expect(dialog.getByRole("button", { name: "Create key" })).toBeDisabled();
  },
};

const usageToken: Schemas["ApiTokenOut"] = {
  id: "usage-fixture", name: "Usage fixture", family_id: demoUnit.id, scopes: ["measurements:read"],
  read_only: true, last_four: "1234", token: null, created_at: "2026-10-24T12:00:00Z",
  expires_at: null, revoked_at: null, last_used_at: "2026-10-25T12:00:00Z",
};
function usageStory(points: Schemas["ApiUsageOut"]["points"], failed = false): Story {
  return {
    decorators: [withApp((qc) => {
      const identity = `${sessionIdentity()}:${demoUnit.id}:${demoUnit.role}`;
      qc.setQueryData(["api-tokens", identity], [usageToken]);
      const key = ["api-token-usage", usageToken.id, identity];
      qc.setQueryDefaults(["api-token-usage"], { retryOnMount: false });
      qc.setQueryData(key, { key_id: usageToken.id, points });
      if (failed) qc.getQueryCache().find({ queryKey: key })?.setState({
        status: "error", error: new Error("Offline fixture"), fetchStatus: "idle",
      });
    })],
    play: async ({ canvasElement }) => {
      const canvas = within(canvasElement);
      await userEvent.click(canvas.getByRole("button", { name: "Usage" }));
      await expect(canvas.getByRole("table", { name: "Daily API usage" })).toBeVisible();
      if (failed) await expect(canvas.getByText("Couldn't refresh usage. Showing the last successful usage.")).toBeVisible();
    },
  };
}
export const ZeroUsage = usageStory([]);
export const OneRequest = usageStory([{ day: "2026-10-25", requests: 1, errors: 0 }]);
export const ManyRequests = usageStory([
  { day: "2026-10-24", requests: 1, errors: 0 },
  { day: "2026-10-25", requests: 2, errors: 1 },
  { day: "2026-10-26", requests: 10_001, errors: 2 },
]);
export const RefreshFailed = usageStory([{ day: "2026-10-25", requests: 42, errors: 2 }], true);
