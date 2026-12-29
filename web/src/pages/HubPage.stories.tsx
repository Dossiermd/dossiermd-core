import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoFeatureFlags, demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { HubPage } from "./HubPage";

const WINDOW = { start: "2026-06-30T00:00:00Z", end: "2026-09-28T00:00:00Z", preset: "90d" };
const HUB_ID = "8d0f5c2a-1111-4000-8000-000000000001";

const meta = {
  title: "Pages/Hub",
  component: HubPage,
  parameters: pageParameters,
  decorators: [
    withApp(
      (qc) => {
        // hub_builder fails CLOSED: the story switches it on to show Customize.
        qc.setQueryData(["feature-flags"], { ...demoFeatureFlags, hub_builder: true });
        qc.setQueryData(["members", "fam_demo"], demoMembers);
        qc.setQueryData(["hubs", "fam_demo", "hub", HUB_ID], {
          id: HUB_ID,
          member_id: "mem_self",
          record_id: null,
          is_virtual: false,
          customized: true,
          hidden: false,
          title: "Marathon prep",
          tile_count: 2,
          position: 0,
          version: 3,
          template_key: null,
          default_window: { preset: "90d", start: null, end: null },
          tiles: [
            { id: "t1", kind: "stat", width: "quarter", height: "short", title: "Weight", window: null, ref: { domain: "measurement", key: "weight", field: "value" }, stat: "latest", compare: "none" },
            { id: "t2", kind: "note", width: "half", height: "short", title: "Plan", window: null, text: "Long run on Sundays." },
          ],
        });
        qc.setQueryData(["hub-data", "fam_demo", "mem_self", `hub:${HUB_ID}`, "90d"], {
          window: WINDOW,
          tz: "UTC",
          generated_at: WINDOW.end,
          tiles: [
            { tile_id: "t1", kind: "stat", status: "ok", window: WINDOW, stat: { stat: "latest", value: 71.5, unit: "kg", n: 1 } },
            { tile_id: "t2", kind: "note", status: "ok", window: WINDOW },
          ],
        });
        // Storybook's read harness rejects unscripted requests; seed the selected window too.
        qc.setQueryData(["hub-data", "fam_demo", "mem_self", `hub:${HUB_ID}`, "30d"], qc.getQueryData(["hub-data", "fam_demo", "mem_self", `hub:${HUB_ID}`, "90d"]));
      },
      { route: `/hubs/${HUB_ID}`, routePath: "/hubs/:hubId" },
    ),
  ],
} satisfies Meta<typeof HubPage>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(await c.findByText("71.5 kg")).toBeTruthy();
    await expect(c.getByText("Long run on Sundays.")).toBeTruthy();
    await expect(c.getByRole("button", { name: "Customize" })).toBeTruthy();
  },
};

export const SwitchWindow: Story = {
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await userEvent.selectOptions(await c.findByLabelText("Time range"), "30d");
    // The selected window renders its seeded answer; HubPage.test covers the pending read.
    await expect(c.getByText("71.5 kg")).toBeTruthy();
  },
};
