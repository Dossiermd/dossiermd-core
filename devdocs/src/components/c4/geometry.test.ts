import { describe, expect, it } from "vitest";
import { route, type Box } from "./geometry";

const box = (left: number, top: number, width = 100, height = 40): Box => ({ left, top, width, height });
/** [x, y] of a path's first and last points. */
function ends(d: string) {
  const n = d.match(/-?\d+(\.\d+)?/g)!.map(Number);
  return { start: [n[0], n[1]], end: [n[n.length - 2], n[n.length - 1]] };
}

describe("route", () => {
  it("leaves the bottom of a box for the top of one below", () => {
    const { start, end } = ends(route(box(0, 0), box(0, 200)).d);
    expect(start).toEqual([50, 43]);
    expect(end).toEqual([50, 197]);
  });

  it("leaves the top of a box for the bottom of one above", () => {
    const { start, end } = ends(route(box(0, 200), box(0, 0)).d);
    expect(start).toEqual([50, 197]);
    expect(end).toEqual([50, 43]);
  });

  it("leans each end towards the other box, so lines into one box fan out", () => {
    const left = ends(route(box(0, 0), box(400, 200)).d);
    const right = ends(route(box(800, 0), box(400, 200)).d);
    expect(left.end[0]).toBeLessThan(450);
    expect(right.end[0]).toBeGreaterThan(450);
    // Never past the box's own edges.
    expect(left.start[0]).toBeLessThanOrEqual(100);
    expect(left.end[0]).toBeGreaterThanOrEqual(400);
  });

  it("joins neighbours on one row straight across the gap", () => {
    const { start, end } = ends(route(box(0, 0), box(140, 0)).d);
    expect(start).toEqual([103, 20]);
    expect(end).toEqual([137, 20]);
  });

  it("arcs over the row when something may sit between", () => {
    const r = route(box(0, 100), box(500, 100));
    const { start, end } = ends(r.d);
    expect(start[1]).toBe(97);
    expect(end[1]).toBe(97);
    expect(r.label.y).toBeLessThan(97);
  });

  it("puts the label nearer the far end", () => {
    const r = route(box(0, 0), box(0, 400));
    expect(r.label.y).toBeGreaterThan(220);
    expect(r.labelStart.y).toBeLessThan(180);
  });
});
