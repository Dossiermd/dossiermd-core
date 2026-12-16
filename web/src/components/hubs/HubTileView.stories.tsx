import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import type { HubTile as HubTileConfig, TileResult } from "@/lib/hubTypes";
import { HubGrid } from "./HubGrid";
import { HubTileView } from "./HubTileView";

const WINDOW = { start: "2026-06-30T00:00:00Z", end: "2026-09-28T00:00:00Z", preset: "90d" };
const tiles = [
  { id: "t1", kind: "stat", width: "quarter", height: "short", title: null, window: null, ref: { domain: "measurement", key: "weight", field: "value" }, stat: "latest", compare: "none" },
  { id: "t2", kind: "note", width: "half", height: "short", title: "For the appointment", window: null, text: "Ask about the new dose." },
  { id: "t3", kind: "correlation", width: "full", height: "short", title: "Sleep vs mood", window: { preset: "30d", start: null, end: null }, x: { domain: "sleep", key: "night", field: "duration" }, y: { domain: "mood", key: "journal", field: "mood" }, lag_days: 0 },
  { id: "t4", kind: "glucose", width: "full", height: "tall", title: null, window: null },
] as unknown as HubTileConfig[];

const results = new Map<string, TileResult>(
  (
    [
      { tile_id: "t1", kind: "stat", status: "ok", window: WINDOW, stat: { stat: "latest", value: 82, unit: "kg", n: 1 } },
      { tile_id: "t2", kind: "note", status: "ok", window: WINDOW },
      { tile_id: "t3", kind: "correlation", status: "insufficient", reason: "not_enough_days", detail: { have: 9, need: 14 }, window: WINDOW },
      { tile_id: "t4", kind: "glucose", status: "client", window: WINDOW },
    ] as unknown as TileResult[]
  ).map((r) => [r.tile_id, r]),
);

function Dashboard() {
  return (
    <HubGrid
      tiles={tiles}
      scopeKey="story/mem_self/hub/90d"
      renderTile={(t, _i, report) => (
        <HubTileView
          tile={t}
          result={results.get(t.id)}
          memberId="mem_self"
          onPresentation={report}
          inApp={(tile) => (tile.kind === "glucose" ? <p>Glucose panel (in-app component)</p> : undefined)}
        />
      )}
    />
  );
}

const meta = { title: "Hubs/HubTileView", component: Dashboard, parameters: { layout: "padded" } } satisfies Meta<typeof Dashboard>;
export default meta;
type Story = StoryObj<typeof meta>;

export const MixedDashboard: Story = {
  play: async ({ canvasElement }) => {
    const c = within(canvasElement);
    // Heading falls back to the series label when the tile has no title.
    await expect(c.getByRole("group", { name: "Weight" })).toBeTruthy();
    await expect(c.getByText("82 kg")).toBeTruthy();
    await expect(c.getByText("Ask about the new dose.")).toBeTruthy();
    await expect(c.getByText("Not enough overlapping days yet — 9 of 14.")).toBeTruthy();
    await expect(c.getByText("Own window")).toBeTruthy();
    // A rich kind renders the app's component, not a status message.
    await expect(c.getByText("Glucose panel (in-app component)")).toBeTruthy();
    // Desktop (jsdom's 1024 px window): the quarter tile spans 1 of 4 columns.
    const statCell = canvasElement.querySelector('[data-tile-id="t1"]') as HTMLElement;
    await expect(statCell.style.gridColumn).toBe("span 1 / span 1");
  },
};
