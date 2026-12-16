import { act, cleanup, render, screen } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { afterEach, expect, it, vi } from "vitest";
import type { HubTilePresentation } from "@/lib/hubs";
import type { HubTile, TileResult } from "@/lib/hubTypes";
import { HubGrid } from "./HubGrid";
import { HubTileView } from "./HubTileView";

afterEach(cleanup);
const tile: HubTile = { id: "insulin", kind: "insulin", width: "half", height: "tall" };
const window = { start: "2026-10-01T00:00:00Z", end: "2026-10-16T23:59:59Z" };

it.each(["empty", "unavailable", "forbidden"] as const)("removes the tall minimum for %s", (status) => {
  const result: TileResult = { tile_id: tile.id, kind: tile.kind, status, window };
  const { container } = render(<HubGrid tiles={[tile]} scopeKey="fam/mem/hub/october"
    renderTile={(t, _i, report) => <HubTileView tile={t} result={result} memberId="mem" onPresentation={report} />} />);
  const cell = container.querySelector("[data-tile-id='insulin']")!;
  expect(cell.getAttribute("data-presentation")).toBe(status === "empty" ? "empty" : "unavailable");
  expect(cell.className).not.toMatch(/min-h-\[(28|14)rem\]/);
  expect(cell.className).toContain("self-start");
  expect(cell.parentElement?.className).toContain("items-start");
  expect(screen.getByRole("group").className).not.toContain("h-full");
});

it.each([false, true])("retains configured sizes for content and editing=%s", (editing) => {
  const populated: HubTile = { id: "note", kind: "note", text: "Maya's plan", height: "tall", width: "half" };
  const { container } = render(<HubGrid tiles={[tile, populated]} scopeKey="fam/mem/hub/october" editing={editing}
    renderTile={(t, _i, report) => <HubTileView tile={t} memberId="mem" onPresentation={report}
      result={{ tile_id: t.id, kind: t.kind, status: t.id === tile.id ? "empty" : "ok", window }} />} />);
  expect(container.querySelector("[data-tile-id='note']")?.className).toContain("min-h-[28rem]");
  expect(container.querySelector("[data-tile-id='insulin']")?.className.includes("min-h-[28rem]")).toBe(editing);
  // The visible frame inherits its cell's minimum; reserving blank space outside the card is insufficient.
  expect(screen.getByRole("group", { name: "Note" }).className).toContain("min-h-[inherit]");
});

it("resets cells on scope and tile-window changes and ignores old reports", () => {
  let report!: (state: HubTilePresentation) => void;
  const draw = (scopeKey: string, configured: HubTile = tile) => <HubGrid tiles={[configured]} scopeKey={scopeKey}
    renderTile={(_t, _i, callback) => { report = callback; return <p>Read pending</p>; }} />;
  const { container, rerender } = render(draw("fam/maya/hub/30d"));
  const old = report;
  act(() => report("populated"));
  expect(container.querySelector("[data-presentation='populated']")).toBeTruthy();
  rerender(draw("fam/alex/hub/30d"));
  act(() => old("empty"));
  expect(container.querySelector("[data-presentation='loading']")).toBeTruthy();
  act(() => report("populated"));
  rerender(draw("fam/alex/hub/30d", { ...tile, window: { preset: "90d" } }));
  expect(container.querySelector("[data-presentation='loading']")).toBeTruthy();
});

it("keeps a live body mounted through its reports and gives frame and grid the same state", () => {
  let report!: (state: HubTilePresentation) => void;
  const mounted = vi.fn();
  function Live() {
    useLayoutEffect(() => { mounted(); }, []);
    return <p>Saved content with a read notice</p>;
  }
  const { container } = render(<HubGrid tiles={[tile]} scopeKey="fam/mem/hub/october"
    renderTile={(t, _i, callback) => <HubTileView tile={t} memberId="mem" onPresentation={callback}
      result={{ tile_id: t.id, kind: t.kind, status: "client", window }}
      inApp={(_tile, onPresentation) => { report = onPresentation!; return <Live />; }} />} />);
  for (const state of ["populated", "error", "empty", "loading"] as const) {
    act(() => report(state));
    expect(container.querySelector("[data-tile-id]")?.getAttribute("data-presentation")).toBe(state);
    expect(screen.getByRole("group").getAttribute("aria-busy")).toBe(String(state === "loading"));
    expect(screen.getByText("Saved content with a read notice")).toBeTruthy();
  }
  expect(mounted).toHaveBeenCalledTimes(1);
});
