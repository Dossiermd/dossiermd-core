import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { InsulinChart } from "@/components/InsulinChart";
import { CarbsTrendChart } from "@/components/CarbsTrendChart";
import { OrthostaticSummaryView } from "@/components/OrthostaticSummaryView";
import type { CompareData, SeriesData } from "@/lib/hubTypes";
import { OverlayChart } from "./OverlayChart";
import { CompareBars } from "./CompareBars";

afterEach(cleanup);
const dates = ["2026-06-01", "2026-09-01"];
it("static rich charts show the entire resolved period, without another date selector", () => {
  const doses = dates.map((date, i) => ({ id: String(i), member_id: "m", kind: "insulin", taken_at: `${date}T12:00:00Z`, amount: 5, unit: "units" }));
  render(<><InsulinChart doses={doses as never} /><CarbsTrendChart days={dates.map((day) => ({ day, carbs_g: 60 }))} memberId="m" caption="Daily carbs" /><OrthostaticSummaryView memberId="m" summary={{ count: 2, threshold: 30, trend: dates.map((date) => ({ date, peak_delta: 32 })) } as never} /></>);
  expect(document.body.innerHTML).not.toContain("Date unavailable");
  const charts = screen.getAllByRole("img");
  expect(charts).toHaveLength(3);
  charts.forEach((chart) => expect(chart.getAttribute("aria-label")).toContain("2 points"));
  expect(screen.queryByRole("tab", { name: "14D" })).toBeNull();
});
it("renders every isolated bucket and its exact range even above 60 points", () => {
  const start = Date.parse("2026-01-01T00:00:00Z");
  const data = { series: [{ label: "Weight", unit: "kg", grain: "day", cumulative: false, points: Array.from({ length: 70 }, (_, i) => ({ t: new Date(start + i * 2 * 86400000).toISOString(), v: 70, lo: 65, hi: 75 })) }] } as unknown as SeriesData;
  const { container } = render(<OverlayChart data={data} windowStartMs={start} windowEndMs={start + 365 * 86400000} description="Sparse weight" />);
  expect(container.querySelectorAll("circle")).toHaveLength(70);
  const bands = container.querySelectorAll('line[data-band="0"]');
  expect(bands).toHaveLength(70);
  bands.forEach((band) => expect(band.getAttribute("y1")).not.toBe(band.getAttribute("y2")));
});
it.each([[-2, 4], [-4, -2]])("compares signed values %s and %s around zero", (a, b) => {
  const data = { stat: "mean", window_a: { start: dates[0], end: dates[0] }, window_b: { start: dates[1], end: dates[1] }, rows: [{ label: "Change", a, b, a_n: 10, b_n: 10 }] } as unknown as CompareData;
  const { container } = render(<CompareBars data={data} description="Comparison" />);
  const bars = [...container.querySelectorAll("rect")];
  bars.forEach((bar) => {
    expect(Number(bar.getAttribute("width"))).toBeGreaterThan(0);
    expect(Number(bar.getAttribute("width"))).toBeLessThanOrEqual(200);
  });
  const zero = Number(container.querySelector("line[data-zero]")?.getAttribute("x1"));
  expect(zero).toBeGreaterThan(62);
  expect(Number(bars[0].getAttribute("x"))).toBeLessThan(zero);
  if (b > 0) expect(Number(bars[1].getAttribute("x"))).toBe(zero);
  else expect(Number(bars[1].getAttribute("x"))).toBeLessThan(zero);
});
