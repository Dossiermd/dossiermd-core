import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { Hypnogram, type SleepStageSeg } from "./Hypnogram";

afterEach(cleanup);

/**
 * The hypnogram redraws stage BLOCKS (not a stepped line),
 * top→bottom Deep/Light/REM/Awake, with hour+minute totals via the shared
 * `fmtDuration` (never raw "120m"). TWIN: Android `ui/Hypnogram.kt` / iOS `UI/Hypnogram.swift` —
 * this exact worked night is pinned there too, byte-identical, by `TwinLogicTest.kt`
 * `hypnogram_lane_totals_match_web_twin_worked_night` and `TwinLogicTests.swift`
 * `testHypnogramLaneTotalsMatchWebTwin`.
 */
const NIGHT: SleepStageSeg[] = [
  { stage: "light", start: "2026-02-15T23:12:00Z", end: "2026-02-16T00:00:00Z" }, // 48m
  { stage: "deep", start: "2026-02-16T00:00:00Z", end: "2026-02-16T02:00:00Z" }, // 2h
  { stage: "rem", start: "2026-02-16T02:00:00Z", end: "2026-02-16T03:00:00Z" }, // 1h
  { stage: "awake", start: "2026-02-16T03:00:00Z", end: "2026-02-16T03:10:00Z" }, // 10m
  { stage: "light", start: "2026-02-16T03:10:00Z", end: "2026-02-16T07:04:00Z" }, // 3h54m
];

describe("Hypnogram", () => {
  it("draws filled stage blocks, not a stepped line", () => {
    const { container } = render(<Hypnogram stages={NIGHT} />);
    // Blocks: one <rect> per segment. A stepped line would be a single <path>/<line> run.
    expect(container.querySelectorAll("svg rect")).toHaveLength(NIGHT.length);
    expect(container.querySelectorAll("svg path, svg polyline")).toHaveLength(0);
  });

  it("lists per-stage totals top-to-bottom Deep, Light, REM, Awake", () => {
    const { container } = render(<Hypnogram stages={NIGHT} />);
    const rows = [...container.querySelectorAll(".text-muted-foreground > span")];
    const order = rows.map((row) => row.textContent?.trim().match(/^(Deep|Light|REM|Awake)/)?.[1]);
    expect(order).toEqual(["Deep", "Light", "REM", "Awake"]);
  });

  it("formats per-stage totals as hours+minutes via fmtDuration, never raw minutes", () => {
    const { container } = render(<Hypnogram stages={NIGHT} />);
    const text = container.textContent ?? "";
    // Light totals 48m + 3h54m = 4h42m; Deep 2h (a whole hour drops "0m"); REM 1h.
    expect(text).toContain("4h 42m");
    expect(text).toContain("Deep 2h ");
    expect(text).toContain("REM 1h ");
    // Never the old raw-minute format.
    expect(text).not.toMatch(/282m|120m|60m/);
  });

  it("exposes the night's start/end as a text alternative", () => {
    render(<Hypnogram stages={NIGHT} />);
    const chart = screen.getByRole("img");
    expect(chart.getAttribute("aria-label")).toContain("per-stage totals below");
  });

  it("renders nothing for fewer than two valid segments", () => {
    const { container } = render(<Hypnogram stages={[NIGHT[0]]} />);
    expect(container.firstChild).toBeNull();
  });
});
