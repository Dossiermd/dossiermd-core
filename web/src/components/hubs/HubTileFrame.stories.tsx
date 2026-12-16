import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import type { TileResult } from "@/lib/hubTypes";
import { HubTileFrame } from "./HubTileFrame";

/** The one hub tile chrome: a status message replaces the body — a tile is never silently blank. */
const meta = {
  title: "Hubs/HubTileFrame",
  component: HubTileFrame,
  parameters: { layout: "padded" },
  decorators: [
    (Story) => (
      <div style={{ width: 360 }}>
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof HubTileFrame>;
export default meta;
type Story = StoryObj<typeof meta>;

const WINDOW = { start: "2026-06-30T00:00:00Z", end: "2026-09-28T00:00:00Z", preset: "90d" };
const insufficient = {
  tile_id: "t1",
  kind: "correlation",
  status: "insufficient",
  reason: "not_enough_days",
  detail: { have: 9, need: 14 },
  window: WINDOW,
} as unknown as TileResult;

export const WithBody: Story = {
  args: { title: "Notes", presentation: "populated", children: <p>Bring the glucose diary.</p> },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(c.getByRole("group", { name: "Notes" })).toBeTruthy();
    await expect(c.getByText("Bring the glucose diary.")).toBeTruthy();
  },
};

export const NotEnoughDays: Story = {
  args: { title: "Sleep vs mood", presentation: "unavailable", result: insufficient, ownWindow: true, children: <p>never shown</p> },
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    await expect(c.getByText("Not enough overlapping days yet — 9 of 14.")).toBeTruthy();
    await expect(c.getByText("Own window")).toBeTruthy();
    await expect(c.queryByText("never shown")).toBeNull();
  },
};

export const Loading: Story = {
  args: { title: "Weight", presentation: "loading", loading: true },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByRole("status", { name: "Loading" })).toBeTruthy();
  },
};
