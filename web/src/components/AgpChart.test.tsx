import { summaryCase } from "@/test/measurementSummaryFixtures";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, screen } from "@testing-library/react";
import { AgpChart, agpRunPoints } from "./AgpChart";
import type { AgpSlot } from "@/lib/types";

import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
  setUserFormatPreferences({ country: "GB", timezone: "UTC" }, { locale: "en-US", timezone: "America/New_York" });
});
afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

/**
 * The AGP day overlay.
 *
 * TWIN: Android `ui/AgpChart.kt` (`agpProfile`/`agpRuns`, pinned in `TwinLogicTest.kt`) and the
 * server's `_agp_profile` (`tests/test_measurement_summary.py`). The envelope maths lives on the
 * server; what these pin is the RENDERING contract — the two properties that make the chart
 * honest rather than merely pretty.
 */
function slot(n: number, p50: number, spread = 1): AgpSlot {
  return {
    slot: n,
    from_minute: n * 60,
    to_minute: (n + 1) * 60,
    n: 12,
    p5: p50 - spread * 2,
    p25: p50 - spread,
    p50,
    p75: p50 + spread,
    p95: p50 + spread * 2,
  };
}

describe("AgpChart", () => {
  it("breaks the envelope across missing slots rather than spanning them", () => {
    // Readings only between 01:00–03:00 and 14:00–15:00. A single ribbon across the eleven
    // unmeasured hours would assert a glucose range nobody recorded.
    const profile = [1, 2, 3, 14, 15].map((h) => slot(h, 6));
    const { container } = render(<AgpChart profile={profile} unit="mmol/L" />);

    // One <g> per contiguous run, each carrying its 5–95 band, 25–75 band and median line.
    const groups = container.querySelectorAll("svg > g");
    expect(groups).toHaveLength(2);
    groups.forEach((g) => expect(g.querySelectorAll("path")).toHaveLength(3));
  });

  it("exposes the pattern as text, not only as a picture", () => {
    // The binding a11y convention: an SVG data chart carries role="img" + an aria-label that
    // says what it shows. A screen-reader user must be able to learn "mornings run high"
    // without seeing the envelope.
    const profile = [
      slot(3, 5.2),
      slot(4, 5.4),
      slot(8, 11.6), // the post-breakfast peak
      slot(9, 9.1),
    ];
    render(<AgpChart profile={profile} unit="mmol/L" />);

    const chart = screen.getByRole("img");
    expect(chart.getAttribute("aria-label")).toContain("5.2 mmol/L");
    expect(chart.getAttribute("aria-label")).toContain("11.6 mmol/L");
    expect(chart.getAttribute("aria-label")).toContain("08:00");
  });

  it("says so plainly when there is not enough of a day to overlay", () => {
    // One slot is a reading, not a pattern. Drawing a one-point "envelope" would imply a
    // daily shape from a single time of day.
    render(<AgpChart profile={[slot(9, 6)]} unit="mmol/L" />);
    expect(screen.queryByRole("img")).toBeNull();
    expect(screen.getByText(/not enough readings across the day/i)).toBeTruthy();
  });

  it("draws a slot with no neighbours across its own width", () => {
    // Finger-sticks at fixed times fill slots that never touch: one point per run paints nothing.
    const { container } = render(<AgpChart profile={[slot(6, 5), slot(20, 7)]} unit="mmol/L" />);
    const medians = [...container.querySelectorAll("path.stroke-primary")].map((p) => p.getAttribute("d") ?? "");
    expect(medians).toHaveLength(2);
    for (const d of medians) {
      const [from, to] = d.replace("M ", "").split(" L ").map((point) => Number(point.split(" ")[0]));
      expect(to).toBeGreaterThan(from);
    }
    expect(agpRunPoints([slot(6, 5)]).map((p) => p.minute)).toEqual([360, 420]);
    expect(agpRunPoints([slot(6, 5), slot(7, 5)]).map((p) => p.minute)).toEqual([390, 450]);
  });

  it("labels both axes", () => {
    // Binding chart convention (root CLAUDE.md): a chart with no axis labels is a bug.
    const profile = [6, 7, 8].map((h) => slot(h, 6));
    render(<AgpChart profile={profile} unit="mmol/L" />);
    expect(screen.getByText("Time of day")).toBeTruthy();
    expect(screen.getByText("Glucose (mmol/L)")).toBeTruthy();
  });

  it.each([["mg/dL", "Glucose (mg/dL)"], [null, "Glucose"], ["  ", "Glucose"]])(
    "titles the value axis for %s",
    (unit, title) => {
      render(<AgpChart profile={[6, 7, 8].map((h) => slot(h, 6))} unit={unit} />);
      expect(screen.getByText("Time of day")).toBeTruthy();
      expect(screen.getByText(title)).toBeTruthy();
      expect(screen.getByRole("img").getAttribute("aria-label")).toContain("overlaid on one 24-hour clock");
    },
  );

  it("draws the server profile of the complete case, two runs across a missing slot", () => {
    const complete = summaryCase("complete");
    const { container } = render(<AgpChart profile={(complete.profile ?? []).filter((p) => p.slot !== 19)} unit="mmol/L" low={3.9} high={10} />);
    // One median path per consecutive run: slots 18 and 20 are never bridged.
    expect(container.querySelectorAll("path.stroke-primary")).toHaveLength(2);
    expect((complete.profile ?? []).map((p) => [p.slot, p.n, p.p50])).toEqual([[18, 2, 4.45], [19, 2, 8.5], [20, 1, 12]]);
  });
});


it("updates AGP ticks and accessible peak clocks without changing the 0–24 domain", () => {
  const profile = [slot(3, 5.2), slot(8, 11.6)];
  // The peak starts at a non-hour slot boundary: preserve its actual wall-clock minutes.
  profile[1].from_minute = 8 * 60 + 5;
  const { container } = render(<AgpChart profile={profile} unit="mmol/L" />);
  const ticks = () => [...container.querySelectorAll("svg > text")].slice(3, 8);
  expect(ticks().map((node) => node.textContent)).toEqual(["00:00", "06:00", "12:00", "18:00", "00:00"]);
  expect(screen.getByRole("img").getAttribute("aria-label")).toContain("highest around 08:05");
  const positions = ticks().map((node) => node.getAttribute("x"));
  const paths = [...container.querySelectorAll("path")].map((node) => node.getAttribute("d"));

  act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }, { locale: "en-GB", timezone: "Asia/Kathmandu" }));
  expect(ticks().map((node) => node.textContent)).toEqual(["12:00 AM", "6:00 AM", "12:00 PM", "6:00 PM", "12:00 AM"]);
  expect(screen.getByRole("img").getAttribute("aria-label")).toContain("highest around 8:05 AM");
  expect(ticks().map((node) => node.getAttribute("x"))).toEqual(positions);
  expect(positions[0]).toBe("44");
  expect(positions[4]).toBe("588");
  expect([...container.querySelectorAll("path")].map((node) => node.getAttribute("d"))).toEqual(paths);
});
