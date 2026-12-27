import { summaryCase } from "@/test/measurementSummaryFixtures";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, screen } from "@testing-library/react";
import { AgpChart, agpRunPoints } from "./AgpChart";
import { AGP_NOT_ENOUGH } from "@/lib/agp";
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
    from_minute: n * 30,
    to_minute: (n + 1) * 30,
    n: 12,
    days_observed: 12,
    p5: p50 - spread * 2,
    p25: p50 - spread,
    p50,
    p75: p50 + spread,
    p95: p50 + spread * 2,
  };
}

/** Half-hour slots from `from` to `to`, inclusive. */
const slots = (from: number, to: number, p50 = 6) =>
  Array.from({ length: to - from + 1 }, (_, i) => slot(from + i, p50));

describe("AgpChart", () => {
  it("breaks the envelope across missing slots rather than spanning them", () => {
    // Nothing between 06:00 and 14:00. A single ribbon across the eight unmeasured hours would
    // assert a glucose range nobody recorded.
    const profile = [...slots(0, 11), ...slots(28, 43)];
    const { container } = render(<AgpChart profile={profile} unit="mmol/L" />);

    // One <g> per contiguous run, each carrying its 5–95 band, 25–75 band and median line.
    const groups = container.querySelectorAll("svg > g");
    expect(groups).toHaveLength(2);
    groups.forEach((g) => expect(g.querySelectorAll("path")).toHaveLength(3));
  });

  it("draws a slot with too few readings or days as a gap", () => {
    const thin = [{ n: 2 }, { days_observed: 2 }].map((few) =>
      slots(0, 47).map((p) => (p.slot === 20 ? { ...p, ...few } : p)));
    for (const profile of thin) {
      const { container, unmount } = render(<AgpChart profile={profile} unit="mmol/L" />);
      expect(container.querySelectorAll("svg > g")).toHaveLength(2);
      unmount();
    }
    expect(AGP_NOT_ENOUGH).toContain("Your recorded readings are shown in the chart above.");
  });

  it("exposes the pattern as text, not only as a picture", () => {
    // The binding a11y convention: an SVG data chart carries role="img" + an aria-label that
    // says what it shows. A screen-reader user must be able to learn "mornings run high"
    // without seeing the envelope.
    const profile = slots(0, 30, 5.2);
    profile[16] = slot(16, 11.6); // the post-breakfast peak
    render(<AgpChart profile={profile} unit="mmol/L" />);

    const chart = screen.getByRole("img");
    expect(chart.getAttribute("aria-label")).toContain("5.2 mmol/L");
    expect(chart.getAttribute("aria-label")).toContain("11.6 mmol/L");
    expect(chart.getAttribute("aria-label")).toContain("08:00");
  });

  it("says so plainly when there is not enough of a day to overlay", () => {
    // Two isolated finger-sticks used to draw two "envelopes". They are readings, not a pattern.
    for (const profile of [[slot(18, 6)], [slot(13, 5), slot(41, 7)], []]) {
      const { unmount } = render(<AgpChart profile={profile} unit="mmol/L" />);
      expect(screen.queryByRole("img")).toBeNull();
      expect(screen.getByText(AGP_NOT_ENOUGH)).toBeTruthy();
      unmount();
    }
  });

  it("draws a slot with no neighbours across its own width", () => {
    // A slot between two gaps is one point, and one point per run paints nothing.
    const profile = [...slots(0, 23), slot(26, 5), slot(40, 7)];
    const { container } = render(<AgpChart profile={profile} unit="mmol/L" />);
    const medians = [...container.querySelectorAll("path.stroke-primary")].map((p) => p.getAttribute("d") ?? "").slice(1);
    expect(medians).toHaveLength(2);
    for (const d of medians) {
      const [from, to] = d.replace("M ", "").split(" L ").map((point) => Number(point.split(" ")[0]));
      expect(to).toBeGreaterThan(from);
    }
    expect(agpRunPoints([slot(12, 5)]).map((p) => p.minute)).toEqual([360, 390]);
    expect(agpRunPoints([slot(12, 5), slot(13, 5)]).map((p) => p.minute)).toEqual([375, 405]);
  });

  it("labels both axes", () => {
    // Binding chart convention (root CLAUDE.md): a chart with no axis labels is a bug.
    const profile = slots(12, 40);
    render(<AgpChart profile={profile} unit="mmol/L" />);
    expect(screen.getByText("Time of day")).toBeTruthy();
    expect(screen.getByText("Glucose (mmol/L)")).toBeTruthy();
  });

  it.each([["mg/dL", "Glucose (mg/dL)"], [null, "Glucose"], ["  ", "Glucose"]])(
    "titles the value axis for %s",
    (unit, title) => {
      render(<AgpChart profile={slots(12, 40)} unit={unit} />);
      expect(screen.getByText("Time of day")).toBeTruthy();
      expect(screen.getByText(title)).toBeTruthy();
      expect(screen.getByRole("img").getAttribute("aria-label")).toContain("overlaid on one 24-hour clock");
    },
  );

  it("draws no pattern from the complete case, five readings on one morning", () => {
    const complete = summaryCase("complete");
    render(<AgpChart profile={complete.profile ?? []} unit="mmol/L" low={3.9} high={10} />);
    expect(screen.getByText(AGP_NOT_ENOUGH)).toBeTruthy();
    expect((complete.profile ?? []).map((p) => [p.slot, p.n, p.p50])).toEqual([[18, 2, 4.45], [19, 2, 8.5], [20, 1, 12]]);
  });
});


it("updates AGP ticks and accessible peak clocks without changing the 0–24 domain", () => {
  const profile = slots(0, 30, 5.2);
  profile[16] = slot(16, 11.6);
  // The peak starts at a non-hour slot boundary: preserve its actual wall-clock minutes.
  profile[16].from_minute = 8 * 60 + 5;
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
