import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import type { RouteSplit } from "@/lib/workouts";
import { SplitsTable } from "./RouteMap";

// One imported 131 km ride produced an 11,361px Cardio page: 131 uncapped split rows, and every
// pace/time cell an em-dash because the GPX carried no timestamps. Both
// halves of the fix are pinned here. jsdom has no layout, so these stories exercise the
// CONTRACT — the scroll container, the sticky opaque header, the suppression — and the a11y of
// the new scrollable region; the pixel check is the spec's screenshot pass.
//
// SplitsTable is pure (it reads only its `splits` prop), so these stories need no providers,
// no network and no `withApp` decorator.
const meta = {
  title: "Shared/Route splits",
  component: SplitsTable,
  parameters: { layout: "padded" },
  decorators: [
    (Story) => (
      <div className="max-w-md">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof SplitsTable>;

export default meta;
type Story = StoryObj<typeof meta>;

/**
 * A 131 km ride is 131 splits. `timed` mirrors a GPX that carried `<time>`; without it
 * `routeSplits()` returns `seconds: 0` and pace "—" on every single split.
 */
const splitsOf = (n: number, timed: boolean): RouteSplit[] =>
  Array.from({ length: n }, (_, i) => ({
    km: i + 1,
    distanceM: 1000,
    seconds: timed ? 300 + (i % 30) : 0,
    pace: timed ? "5:00 /km" : "—",
  }));

/**
 * 131 timed splits. Every row stays in the DOM — the cap is the viewport, not the data — so the
 * table scrolls inside its own 320px box instead of pushing the charts and personal records off
 * the page. The region is keyboard-reachable (`tabIndex=0`) because it scrolls but holds nothing
 * focusable, and the Km/Pace/Time header is sticky over an OPAQUE background so the rows can't
 * be read through it.
 */
export const SplitsTimed: Story = {
  args: { splits: splitsOf(131, true) },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const box = canvas.getByRole("group", { name: /splits/i });
    expect(box.className).toContain("overflow-y-auto");
    // A cap exists; its exact pixel bound is pinned numerically in RouteMap.test.tsx.
    expect(box.className).toMatch(/(?:^|\s)max-h-\d+(?:\s|$)/);
    expect(box).toHaveAttribute("tabindex", "0");

    const thead = canvasElement.querySelector("thead") as HTMLElement;
    expect(thead.className).toContain("sticky");
    // `sticky` alone does nothing without an offset — top-0 is the essential half.
    expect(thead.className).toContain("top-0");
    // Opacity-free background present, translucent one absent — either failure lets the rows
    // scroll visibly through the headers.
    expect(thead.className).toMatch(/(?:^|\s)bg-\w[\w-]*(?:\s|$)/);
    expect(thead.className).not.toMatch(/bg-\w[\w-]*\/\d+/);

    expect(canvasElement.querySelectorAll("tbody tr")).toHaveLength(131);
  },
};

/**
 * The same 131 km ride from a bare GPX with no `<time>`: every pace and time cell would read
 * "—". An all-em-dash table reads as broken rather than as absent, so nothing renders at all —
 * the map and elevation profile carry the session on their own.
 */
export const SplitsUntimed: Story = {
  args: { splits: splitsOf(131, false) },
  play: async ({ canvasElement }) => {
    expect(canvasElement.querySelector("table")).toBeNull();
    expect(canvasElement.querySelector("[role='group']")).toBeNull();
  },
};
