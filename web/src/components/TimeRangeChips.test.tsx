import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TimeRangeChips } from "./TimeRangeChips";

afterEach(cleanup);

/**
 * jsdom does no layout, so scrollWidth/clientWidth are always 0 — the overflow fade can only
 * be exercised by stubbing them. That is the point of the test: it pins the RULE (fade the
 * edge that still has content beyond it, and only that edge), which is what regressed.
 */
function renderRow(metrics?: { scrollWidth: number; clientWidth: number; scrollLeft: number }) {
  const onChange = vi.fn();
  const { container } = render(
    <TimeRangeChips value={{ preset: "30d" }} onChange={onChange} />,
  );
  const row = container.querySelector("[class*='overflow-x-auto']") as HTMLElement;
  if (metrics) {
    Object.defineProperty(row, "scrollWidth", { value: metrics.scrollWidth, configurable: true });
    Object.defineProperty(row, "clientWidth", { value: metrics.clientWidth, configurable: true });
    row.scrollLeft = metrics.scrollLeft;
    fireEvent.scroll(row);
  }
  return { row, onChange };
}

describe("TimeRangeChips overflow affordance", () => {
  it("shows no fade when the row fits", () => {
    const { row } = renderRow({ scrollWidth: 300, clientWidth: 300, scrollLeft: 0 });
    expect(row.className).not.toMatch(/mask-image/);
  });

  it("fades the right edge when there is more to the right", () => {
    // The audit's case: "Custom" clipped flush at the card edge with nothing to say so.
    const { row } = renderRow({ scrollWidth: 356, clientWidth: 342, scrollLeft: 0 });
    expect(row.className).toMatch(/mask-image/);
    expect(row.className).toMatch(/to_right,#000_calc\(100%-1\.5rem\),transparent/);
  });

  it("fades the left edge once scrolled to the end", () => {
    const { row } = renderRow({ scrollWidth: 356, clientWidth: 342, scrollLeft: 14 });
    expect(row.className).toMatch(/to_right,transparent,#000_1\.5rem\)/);
  });

  it("fades both edges mid-scroll", () => {
    const { row } = renderRow({ scrollWidth: 500, clientWidth: 300, scrollLeft: 100 });
    expect(row.className).toMatch(/transparent,#000_1\.5rem,#000_calc\(100%-1\.5rem\),transparent/);
  });

  it("still renders every preset, including Custom", () => {
    renderRow();
    for (const label of ["7D", "14D", "30D", "90D", "1Y", "All", "Custom"]) {
      expect(screen.getByRole("tab", { name: label })).toBeTruthy();
    }
  });
});

import { act } from "@testing-library/react";
import { setUserFormatPreferences, clearUserFormatPreferences } from "@/lib/utils";
it("keeps mounted custom range wire values while updating their faces", () => {
  setUserFormatPreferences({ country: "GB", timezone: "UTC" });
  try {
    const onChange = vi.fn();
    render(<TimeRangeChips value={{ preset: "custom", start: "2024-02-29", end: "2026-06-22" }} onChange={onChange} />);
    expect(screen.getByText("29/02/2024")).toBeTruthy();
    act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }));
    expect(screen.getByText("02/29/2024")).toBeTruthy(); expect(onChange).not.toHaveBeenCalled();
  } finally { act(clearUserFormatPreferences); }
});

describe("the fresh custom range", () => {
  afterEach(() => vi.useRealTimers());
  const pick = (anchor?: string) => {
    vi.useFakeTimers({ now: new Date("2026-06-20T12:00:00Z"), toFake: ["Date"] });
    const onChange = vi.fn();
    render(<TimeRangeChips value={{ preset: "30d" }} onChange={onChange} anchor={anchor} />);
    fireEvent.click(screen.getByRole("tab", { name: "Custom" }));
    return onChange;
  };
  it("is the last two weeks up to today", () => {
    expect(pick()).toHaveBeenCalledWith({ preset: "custom", start: "2026-06-06", end: "2026-06-20" });
  });
  it("ends on the caller's anchor when it gives one", () => {
    expect(pick("2026-03-05")).toHaveBeenCalledWith({ preset: "custom", start: "2026-02-19", end: "2026-03-05" });
  });
});
