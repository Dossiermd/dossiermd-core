// The sparse-series domain (the sparse-measurements design, rule 2a and its amendment). A chart holding fewer than SPARSE_READINGS points used to shrink its
// x-axis to the data extent: one reading 32 days old drew as a dot in a ±12-hour void. With the
// caller's FETCHED window as `domain` it now spans that window instead. Callers that pass no
// domain (Sleep, Labs, Nutrition, the report, …) must render exactly as before.
import type { Measurement } from "@/lib/types";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { MeasurementChart } from "./MeasurementChart";
import type { BucketPoint } from "@/lib/rollup";
import type { RegimenLane } from "@/lib/regimenOverlay";
import { civilNoonIso, formatDate, formatDateTime, setUserTimeZone } from "@/lib/utils";
import { fmtDuration } from "@/lib/sleep";
import { PER_POINT_RANGES_SPOKEN } from "@/lib/labs";

const DAY = 86_400_000;
const END = Date.parse("2026-08-10T12:00:00Z");
// jsdom never fires the ResizeObserver, so the chart keeps its initial 600px width; the plot's
// right edge is W - PAD.right.
const PLOT_RIGHT = 600 - 16;

function mood(at: number, value = 4, i = 0): BucketPoint {
  return {
    id: `r${i}`,
    member_id: "m1",
    metric_type: "other",
    custom_metric: "mood",
    unit: null,
    measured_at: new Date(at).toISOString(),
    value,
    value2: null,
    notes: null,
    source: "manual",
  };
}

const series = (ats: number[]) => ats.map((at, i) => mood(at, 3 + (i % 3), i));
const short = (t: number) => formatDate(t, { month: "short", day: "numeric" });

it("renders sleep duration ticks with the caller's formatter", () => {
  const { container } = render(<MeasurementChart
    data={[mood(END - DAY, 7), mood(END, 8, 1)]} showControls={false}
    yDomain={[7, 8]} refLow={null} refHigh={null}
    formatValue={(h) => fmtDuration(Math.round(h * 60))}
  />);
  const ticks = [...container.querySelectorAll("text.tabular-nums")].map((t) => t.textContent);
  expect(ticks).toContain("7h 30m");
  expect(ticks).not.toContain("7.5");
});

it("retains arbitrary non-lab tick callbacks", () => {
  const { container } = render(<MeasurementChart
    data={[mood(END - DAY, 0), mood(END, 100, 1)]} showControls={false}
    yDomain={[0, 100]} formatValue={(v) => `${v}% of goal`}
  />);
  expect([...container.querySelectorAll("text.tabular-nums")].map((t) => t.textContent)).toContain("50% of goal");
});

// The X-axis end labels sit on their own baseline (H - PAD.bottom + 16); the Y tick labels are
// also end-anchored, so the row is what tells them apart.
const AXIS_START = 'text[y="180"][text-anchor="start"]';
const AXIS_END = 'text[y="180"][text-anchor="end"]';

/** The plot's left edge — every horizontal gridline starts on it. (Not the X-axis start label:
 *  on a sparse chart that sits at the unpadded window's first date, inside the plot.) */
function padLeft(container: HTMLElement): number {
  return Number(container.querySelector('line[class="stroke-border"]')?.getAttribute("x1"));
}
function axisEnds(container: HTMLElement): [string, string] {
  return [
    container.querySelector(AXIS_START)?.textContent ?? "",
    container.querySelector(AXIS_END)?.textContent ?? "",
  ];
}
/** The reading markers — each carries its own `<title>` (the hover crosshair's dot has none). */
function markers(container: HTMLElement): Element[] {
  return [...container.querySelectorAll("svg circle")].filter((c) => c.querySelector("title"));
}
/** Horizontal position of the latest-point marker as a fraction of the plot width. */
function markerFraction(container: HTMLElement): number {
  const left = padLeft(container);
  const cx = Number(container.querySelector("svg circle")?.getAttribute("cx"));
  return (cx - left) / (PLOT_RIGHT - left);
}

describe("MeasurementChart sparse domain", () => {
  it("draws one reading at its date across the fetched window, padded 3% each side", () => {
    const t = END - 32 * DAY;
    const { container } = render(
      <MeasurementChart
        data={[mood(t)]}
        showControls={false}
        range={{ preset: "90d" }}
        domain={{ startMs: END - 90 * DAY, endMs: END }}
      />,
    );
    const pad = 90 * DAY * 0.03;
    const tMin = END - 90 * DAY - pad;
    const tMax = END + pad;
    // The plot is padded…
    expect(markerFraction(container)).toBeCloseTo((t - tMin) / (tMax - tMin), 3);
    // …but the labels name the window itself, as the Android/iOS charts do.
    expect(axisEnds(container)).toEqual([short(END - 90 * DAY), short(END)]);
    expect(
      screen.getByRole("img", {
        // The y-axis is untouched: min == max still gets ±1 then 10% padding. One point has no
        // direction, so none is spoken.
        name: `Mood over time. 1 point, ${formatDate(END - 90 * DAY)} to ${formatDate(END)}, 2.8 to 5.2.`,
      }),
    ).toBeTruthy();
  });

  it("spans the window below SPARSE_READINGS points and keeps the data extent at it", () => {
    const domain = { startMs: END - 90 * DAY, endMs: END };
    const four = series([40, 39, 38, 37].map((d) => END - d * DAY));
    const { container, unmount } = render(
      <MeasurementChart data={four} showControls={false} range={{ preset: "90d" }} domain={domain} />,
    );
    expect(axisEnds(container)).toEqual([short(END - 90 * DAY), short(END)]);
    unmount();

    // Five is enough to be a trend: the axis fits the data again, exactly as with no domain.
    const five = series([40, 39, 38, 37, 36].map((d) => END - d * DAY));
    const { container: c5 } = render(
      <MeasurementChart data={five} showControls={false} range={{ preset: "90d" }} domain={domain} />,
    );
    expect(axisEnds(c5)).toEqual([short(END - 40 * DAY), short(END - 36 * DAY)]);
  });

  it("marks every reading of a sparse series, keeping the ordinary line", () => {
    // With three readings the markers ARE the data: a bare line with only the newest marked
    // reads as a trajectory and hides how few readings there are.
    const { container } = render(
      <MeasurementChart
        data={series([20, 12, 4].map((d) => END - d * DAY))}
        showControls={false}
        range={{ preset: "30d" }}
        domain={{ startMs: END - 30 * DAY, endMs: END }}
      />,
    );
    const titles = markers(container).map((c) => c.querySelector("title")?.textContent);
    expect(titles).toHaveLength(3);
    expect(new Set(titles).size).toBe(3);
    // Only the markers change: the line keeps its width and its soft area fill (unlike `discrete`).
    expect(container.querySelector('path[class="stroke-primary"]')?.getAttribute("stroke-width")).toBe("2");
    expect(container.querySelector('path[class="fill-primary/[0.08] stroke-none"]')).not.toBeNull();
  });

  it("starts an unbounded (All) domain at the first reading", () => {
    const { container } = render(
      <MeasurementChart
        data={series([END - 10 * DAY, END - 8 * DAY])}
        showControls={false}
        domain={{ startMs: null, endMs: END }}
      />,
    );
    expect(axisEnds(container)).toEqual([short(END - 10 * DAY), short(END)]);
  });

  it("widens a zero span to ±½ day before padding, and never ends before the last reading", () => {
    const t = END - 3 * DAY;
    const { container } = render(
      <MeasurementChart
        data={[mood(t)]}
        showControls={false}
        // endMs BEFORE the reading (a reading logged after the window was computed) and no
        // start: [first, max(end, last)] collapses to one instant.
        domain={{ startMs: null, endMs: t - 60_000 }}
      />,
    );
    expect(markerFraction(container)).toBeCloseTo(0.5, 3);
    // The ±½ day is the window; the 3 % pad is only drawn.
    const half = DAY / 2;
    expect(screen.getByRole("img", { name: /Mood over time\. 1 point, / }).getAttribute("aria-label")).toContain(
      `${formatDate(t - half)} to ${formatDate(t + half)}`,
    );
  });

  it("never hides a reading that sits just before the domain start", () => {
    // A fetch floor is a calendar DATE, so a reading from the morning of the first day can
    // precede a precise startMs. The caller handed it in; the chart must draw it.
    const start = END - 30 * DAY;
    render(
      <MeasurementChart
        data={[mood(start - 3 * 3_600_000)]}
        showControls={false}
        domain={{ startMs: start, endMs: END }}
      />,
    );
    expect(screen.getByRole("img", { name: /Mood over time\. 1 point, / })).toBeTruthy();
    expect(screen.queryByText("No readings in this range.")).toBeNull();
  });

  it("lets a drag-to-zoom win over the domain", () => {
    const { container } = render(
      <MeasurementChart
        data={[mood(END - 32 * DAY)]}
        showControls={false}
        range={{ preset: "90d" }}
        domain={{ startMs: END - 90 * DAY, endMs: END }}
      />,
    );
    const left = padLeft(container);
    const svg = screen.getByRole("img", { name: /Mood over time/ });
    svg.getBoundingClientRect = () =>
      ({ left: 0, top: 0, right: 600, bottom: 208, width: 600, height: 208, x: 0, y: 0 }) as DOMRect;
    // Zoom into the empty first tenth of the window — the reading is at ~64% of it.
    fireEvent.mouseDown(svg, { clientX: left + 10 });
    fireEvent.mouseMove(svg, { clientX: left + 60 });
    fireEvent.mouseUp(svg, { clientX: left + 60 });
    expect(screen.getByText("No readings in this range.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Reset zoom" })).toBeTruthy();
  });

  it("decides regimen-lane detail from the widened window", () => {
    const lanes: RegimenLane[] = [
      {
        id: "sup:1",
        label: "Magnesium 400 mg",
        kind: "supplement",
        spans: [{ start: END - 10 * DAY, end: null }],
        marks: [],
        days: Array.from({ length: 11 }, (_, i) => ({ day: END - (10 - i) * DAY, level: "full" as const })),
        isPrivate: false,
        approximate: false,
      },
    ];
    const data = series([END - 2 * DAY, END - DAY, END]);
    const dayCells = (c: HTMLElement) =>
      [...c.querySelectorAll("rect")].filter((r) => r.getAttribute("class") === "fill-success/80");

    // Without a domain the three readings span two days — per-day adherence cells.
    const { container, unmount } = render(
      <MeasurementChart data={data} showControls={false} regimenLanes={lanes} />,
    );
    expect(dayCells(container).length).toBeGreaterThan(0);
    unmount();

    // A year-wide domain is past DOT_MAX_DAYS, so the cells give way to the density bar.
    const { container: wide } = render(
      <MeasurementChart
        data={data}
        showControls={false}
        regimenLanes={lanes}
        domain={{ startMs: END - 365 * DAY, endMs: END }}
      />,
    );
    expect(dayCells(wide)).toHaveLength(0);
  });

  it("never names a date after the window's end — the labels sit on the unpadded window", () => {
    // endMs is "now" on a live page: a label on the PADDED edge named a date ~3 % of the span in
    // the future (2.7 days at 90D). The x-axis labels name the unpadded window.
    const { container } = render(
      <MeasurementChart
        data={[mood(END - 32 * DAY)]}
        showControls={false}
        range={{ preset: "90d" }}
        domain={{ startMs: END - 90 * DAY, endMs: END }}
      />,
    );
    const [, endLabel] = axisEnds(container);
    expect(endLabel).toBe(short(END));
    expect(endLabel).not.toBe(short(END + 90 * DAY * 0.03));
    // Each label is drawn where its date sits on the padded scale, not on the plot edge.
    const left = padLeft(container);
    const at = (sel: string) => Number(container.querySelector(sel)?.getAttribute("x"));
    const frac = (x: number) => (x - left) / (PLOT_RIGHT - left);
    expect(frac(at(AXIS_START))).toBeCloseTo(0.03 / 1.06, 3);
    expect(frac(at(AXIS_END))).toBeCloseTo(1.03 / 1.06, 3);
  });

  it("gives a BUCKETED chart no sparse window — a few buckets can hold thousands of readings", () => {
    // Four days of CGM at 1Y: 4 day buckets × 288 readings, never promoted. The domain is
    // for a raw chart only, so these keep their data-extent axis instead of a year-wide one.
    const day = (d: number, i: number): BucketPoint => ({
      ...mood(END - d * DAY, 6, i),
      metric_type: "blood_glucose",
      custom_metric: null,
      unit: "mmol/L",
      bucketMin: 4,
      bucketMax: 9,
      bucketCount: 288,
      bucketTotal: 6 * 288,
    });
    const buckets = [4, 3, 2, 1].map(day);
    const without = render(
      <MeasurementChart data={buckets} grain="day" showControls={false} range={{ preset: "1y" }} />,
    );
    const html = without.container.innerHTML;
    expect(axisEnds(without.container)).toEqual([short(END - 4 * DAY), short(END - DAY)]);
    without.unmount();
    const withDomain = render(
      <MeasurementChart
        data={buckets}
        grain="day"
        showControls={false}
        range={{ preset: "1y" }}
        domain={{ startMs: END - 365 * DAY, endMs: END }}
      />,
    );
    expect(withDomain.container.innerHTML).toBe(html);
  });
});

describe("MeasurementChart spoken direction", () => {
  type Domain = { startMs: number | null; endMs: number } | undefined;
  const cases: [string, Domain][] = [
    ["without a domain", undefined],
    ["with a domain", { startMs: END - 30 * DAY, endMs: END }],
  ];
  const rising = (n: number) =>
    Array.from({ length: n }, (_, i) => mood(END - (n - i) * DAY, i < n / 2 ? 1 : 5, i));
  const label = () =>
    screen.getByRole("img", { name: /^Mood over time\./ }).getAttribute("aria-label");

  it.each(cases)("withholds a direction below SPARSE_READINGS points, %s", (_, domain) => {
    // Four rising readings: the visible trend pill and the analytics panel both wait for five
    // (and so do the Android/iOS trend captions), so the text alternative must not announce a
    // trend the rest of the UI withholds — nor call four rising points "steady".
    render(<MeasurementChart data={rising(4)} showControls={false} domain={domain} spokenTrend />);
    expect(label()).toMatch(/^Mood over time\. 4 points, /);
    expect(label()).not.toMatch(/trending|steady/);
  });

  it.each(cases)("speaks the direction from SPARSE_READINGS points, %s", (_, domain) => {
    render(<MeasurementChart data={rising(5)} showControls={false} domain={domain} spokenTrend />);
    expect(label()).toMatch(/^Mood over time\. 5 points, .*, trending up\.$/);
  });

  it.each(cases)("speaks no direction unless the caller opts in, %s", (_, domain) => {
    // A measurement chart's plotted payload may be decimated: the scoped summary owns any trend.
    render(<MeasurementChart data={rising(12)} showControls={false} domain={domain} />);
    expect(label()).not.toMatch(/trending|steady/);
  });
});

describe("MeasurementChart without a domain (every existing caller)", () => {
  it("keeps the data-extent axis for a sparse series", () => {
    const t = END - 32 * DAY;
    const { container } = render(
      <MeasurementChart data={[mood(t)]} showControls={false} range={{ preset: "90d" }} />,
    );
    // Today's degenerate handling: a zero span becomes ±½ day around the lone reading.
    expect(markerFraction(container)).toBeCloseTo(0.5, 3);
    expect(axisEnds(container)).toEqual([short(t - DAY / 2), short(t + DAY / 2)]);
  });

  it("marks only the latest reading, sparse or dense", () => {
    const three = series([20, 12, 4].map((d) => END - d * DAY));
    const { container, unmount } = render(<MeasurementChart data={three} showControls={false} />);
    expect(markers(container)).toHaveLength(1);
    unmount();

    // A dense series keeps the latest-only marker even with a domain: it isn't sparse.
    const dense = series(Array.from({ length: 20 }, (_, i) => END - (20 - i) * DAY));
    const { container: c20 } = render(
      <MeasurementChart
        data={dense}
        showControls={false}
        range={{ preset: "30d" }}
        domain={{ startMs: END - 30 * DAY, endMs: END }}
      />,
    );
    expect(markers(c20)).toHaveLength(1);
  });

  it("marks each reading of a discrete series exactly once", () => {
    // The latest reading used to get a second, stacked marker from the latest-only rule.
    const three = series([20, 12, 4].map((d) => END - d * DAY));
    const { container } = render(<MeasurementChart data={three} showControls={false} discrete />);
    expect(markers(container)).toHaveLength(3);
  });

  it("says '1 point', not '1 points'", () => {
    render(<MeasurementChart data={[mood(END)]} showControls={false} />);
    const name = screen.getByRole("img", { name: /Mood over time/ }).getAttribute("aria-label");
    expect(name).toMatch(/\. 1 point, /);
  });

  it("renders a dense series byte-identically whether or not a domain is passed", () => {
    const dense = series(Array.from({ length: 20 }, (_, i) => END - (20 - i) * DAY));
    const without = render(
      <MeasurementChart data={dense} showControls={false} range={{ preset: "30d" }} />,
    ).container.innerHTML;
    const withDomain = render(
      <MeasurementChart
        data={dense}
        showControls={false}
        range={{ preset: "30d" }}
        domain={{ startMs: END - 30 * DAY, endMs: END }}
      />,
    ).container.innerHTML;
    expect(withDomain).toBe(without);
  });
});

// A raw chart is fetched with max_points=1000, so a dense window ships a decimated
// payload; the legend/aria said "n = 1000" for the window's real (larger) reading count.
describe("MeasurementChart truthful reading count", () => {
  it("reports the true count when the raw payload is a decimated sample", () => {
    const pts = series(Array.from({ length: 1000 }, (_, i) => END - i * 60_000));
    const { container } = render(
      <MeasurementChart data={pts} grain="raw" readingCount={3948} range={{ preset: "14d" }} />,
    );
    const svg = container.querySelector('svg[role="img"]');
    expect(svg?.getAttribute("aria-label")).toContain("3948 readings (showing 1000)");
    expect(container.textContent).toContain("n = 3948 (showing 1000)");
  });
  it("keeps a plain count when the payload is the whole window", () => {
    const pts = series([END - DAY, END]);
    const { container } = render(
      <MeasurementChart data={pts} grain="raw" readingCount={2} range={{ preset: "14d" }} />,
    );
    expect(container.textContent).toContain("n = 2");
    expect(container.textContent).not.toContain("showing");
  });
  it("compares the count with the payload handed in, not the readings the window shows", () => {
    // The 14D window is anchored on the newest reading, while the fetch (and the summary that
    // counted it) start at a calendar midnight — one reading can sit in that sliver. The payload
    // is the whole window, so nothing is a sample.
    const pts = series([14 * DAY + 3_600_000, 5 * DAY, 4 * DAY, 3 * DAY, 2 * DAY, 0].map((d) => END - d));
    const { container } = render(
      <MeasurementChart data={pts} grain="raw" readingCount={6} range={{ preset: "14d" }} />,
    );
    expect(container.textContent).toContain("n = 5");
    expect(container.textContent).not.toContain("showing");
    expect(container.querySelector('svg[role="img"]')?.getAttribute("aria-label")).not.toContain("showing");
  });
  it("never calls a cumulative chart's day totals a sample", () => {
    const pts = series(Array.from({ length: 14 }, (_, i) => END - i * DAY));
    const { container } = render(
      <MeasurementChart data={pts} grain="raw" cumulative readingCount={3000} range={{ preset: "14d" }} />,
    );
    expect(container.textContent).not.toContain("showing");
    expect(container.querySelector('svg[role="img"]')?.getAttribute("aria-label")).not.toContain("showing");
  });
});

// A single blood-pressure reading is TWO data points (systolic + diastolic) — the sparse
// marker path drew only the systolic dot.
describe("MeasurementChart paired-series markers", () => {
  function bp(at: number, sys: number, dia: number, i = 0): BucketPoint {
    return {
      id: `bp${i}`,
      member_id: "m1",
      metric_type: "blood_pressure",
      custom_metric: null,
      unit: "mmHg",
      measured_at: new Date(at).toISOString(),
      value: sys,
      value2: dia,
      notes: null,
      source: "manual",
    };
  }
  it("draws both a systolic and a diastolic marker for one reading", () => {
    const { container } = render(
      <MeasurementChart
        data={[bp(END, 120, 80)]}
        grain="raw"
        range={{ preset: "14d" }}
        // A domain makes a <SPARSE_READINGS chart mark every reading (the sparse path).
        domain={{ startMs: END - 14 * DAY, endMs: END }}
      />,
    );
    // Two distinct fill classes: systolic (fill-primary) + diastolic (fill-muted-foreground).
    expect(container.querySelectorAll("circle.fill-primary").length).toBeGreaterThanOrEqual(1);
    expect(container.querySelectorAll("circle.fill-muted-foreground").length).toBeGreaterThanOrEqual(1);
  });
  it("marks hours that stand alone, on both lines, and only the latest of a joined run", () => {
    const HOUR = DAY / 24;
    const at = (hoursAgo: number[]) => hoursAgo.map((h) => bp(END - h * HOUR, 120, 80));
    const show = (hoursAgo: number[]) =>
      render(<MeasurementChart data={at(hoursAgo)} grain="hour" range={{ preset: "all" }} />).container;
    const apart = show([40, 30, 20, 10, 0]);
    expect(apart.querySelectorAll("circle.fill-primary")).toHaveLength(5);
    expect(apart.querySelectorAll("circle.fill-muted-foreground")).toHaveLength(5);
    const joined = show([4, 3, 2, 1, 0]);
    expect(joined.querySelectorAll("circle.fill-primary")).toHaveLength(1);
    expect(joined.querySelectorAll("circle.fill-muted-foreground")).toHaveLength(0);
  });
  it("names both series in the text alternative", () => {
    // The picture shows two lines; the description has to say so (Android/iOS say the same).
    const { container, unmount } = render(
      <MeasurementChart
        data={[bp(END - 2 * DAY, 118, 78, 0), bp(END - DAY, 122, 81, 1), bp(END, 120, 80, 2)]}
        showControls={false}
      />,
    );
    expect(container.querySelector('svg[role="img"]')?.getAttribute("aria-label")).toMatch(
      /^Blood pressure over time\. 3 points, systolic and diastolic, /,
    );
    unmount();
    const { container: single } = render(<MeasurementChart data={series([END - DAY, END])} showControls={false} />);
    expect(single.querySelector('svg[role="img"]')?.getAttribute("aria-label")).not.toContain("systolic");
  });
});

// One typo (260 kg among 82s) flattened every ordinary reading into a line along the
// floor. An opt-in toggle fits the Y axis to the usual readings; nothing is dropped — an off-axis
// reading is marked at the plot edge and counted in a caption and in the text alternative.
describe("MeasurementChart focus on usual readings", () => {
  function weight(at: number, value: number, i: number): BucketPoint {
    return { ...mood(at, value, i), metric_type: "weight", custom_metric: null, unit: "kg" };
  }
  function bp(at: number, sys: number, dia: number, i: number): BucketPoint {
    return { ...mood(at, sys, i), metric_type: "blood_pressure", custom_metric: null, unit: "mmHg", value2: dia };
  }
  const days = (values: number[]) => values.map((v, i) => weight(END - (values.length - 1 - i) * DAY, v, i));
  const extreme = () => days([82.0, 82.4, 82.6, 83.0, 260]);
  const toggle = () => screen.queryByRole("button", { name: "Focus on usual readings" });
  const tickValues = (c: HTMLElement) =>
    [...c.querySelectorAll("text.tabular-nums")].map((t) => Number((t.textContent ?? "").replace(/,/g, "")));
  const edgeMarkers = (c: HTMLElement) =>
    [...c.querySelectorAll("svg path")].filter((p) => /the axis$/.test(p.querySelector("title")?.textContent ?? ""));
  const ariaLabel = (c: HTMLElement) => c.querySelector('svg[role="img"]')?.getAttribute("aria-label") ?? "";

  it("offers the toggle, off, and leaves the axis unfitted until it is pressed", () => {
    const { container } = render(<MeasurementChart data={extreme()} range={{ preset: "14d" }} />);
    expect(toggle()?.getAttribute("aria-pressed")).toBe("false");
    expect(tickValues(container)).toContain(200);
    expect(screen.queryByText(/^Focused on usual readings/)).toBeNull();
    expect(container.querySelector("[clip-path]")).toBeNull();
    expect(edgeMarkers(container)).toHaveLength(0);
  });

  it("fits the axis to the usual readings and marks the one it leaves off", () => {
    const { container } = render(<MeasurementChart data={extreme()} range={{ preset: "14d" }} />);
    const unfitted = ariaLabel(container);
    fireEvent.click(toggle()!);
    expect(toggle()?.getAttribute("aria-pressed")).toBe("true");
    // The text alternative keeps the TRUE extent and only gains the off-axis sentence.
    expect(ariaLabel(container)).toBe(`${unfitted} Focused on usual readings: 1 reading above the axis.`);
    // Fitted to 82–83 (+10% pad), not 82–260.
    expect(Math.max(...tickValues(container))).toBeLessThanOrEqual(90);
    const edge = edgeMarkers(container);
    expect(edge).toHaveLength(1);
    const title = edge[0].querySelector("title")?.textContent ?? "";
    expect(title).toContain("260 kg");
    expect(title).toContain(formatDate(END));
    expect(title).toMatch(/above the axis$/);
    expect(screen.getByText("Focused on usual readings: 1 reading above the axis")).toBeTruthy();
    expect(ariaLabel(container)).toMatch(/\. Focused on usual readings: 1 reading above the axis\.$/);
    // The series is clipped to the plot so the off-axis stretch can't paint over the header.
    expect(container.querySelector("[clip-path]")).not.toBeNull();
    // …and pressing it again restores the unfitted axis.
    fireEvent.click(toggle()!);
    expect(toggle()?.getAttribute("aria-pressed")).toBe("false");
    expect(tickValues(container)).toContain(200);
  });

  it("never drops the point: the line still runs through all five readings", () => {
    const { container } = render(<MeasurementChart data={extreme()} range={{ preset: "14d" }} />);
    fireEvent.click(toggle()!);
    const d = container.querySelector('path[class="stroke-primary"]')?.getAttribute("d") ?? "";
    expect(d.match(/[ML] /g)).toHaveLength(5);
  });

  it("clamps the hover marker to the axis while the tooltip says the true value", () => {
    const { container } = render(<MeasurementChart data={extreme()} range={{ preset: "14d" }} />);
    fireEvent.click(toggle()!);
    const svg = container.querySelector('svg[role="img"]') as SVGSVGElement;
    svg.getBoundingClientRect = () =>
      ({ left: 0, top: 0, right: 600, bottom: 208, width: 600, height: 208, x: 0, y: 0 }) as DOMRect;
    fireEvent.mouseMove(svg, { clientX: PLOT_RIGHT });
    const dot = container.querySelector('circle[class="fill-primary stroke-background"]');
    // PAD.top — the top edge of the plot, not far above the chart.
    expect(Number(dot?.getAttribute("cy"))).toBe(16);
    expect([...container.querySelectorAll("svg text")].some((t) => t.textContent === "260 kg")).toBe(true);
  });

  it("is not offered where there is nothing to focus on", () => {
    const cases = [
      <MeasurementChart key="normal" data={days([82.0, 82.4, 82.6, 83.0, 84.0])} range={{ preset: "14d" }} />,
      // Fewer than SPARSE_READINGS readings: their quartiles are noise.
      <MeasurementChart key="four" data={days([82.4, 82.6, 83.0, 260])} range={{ preset: "14d" }} />,
      <MeasurementChart key="cumulative" data={extreme()} cumulative range={{ preset: "14d" }} />,
      // An instrument's own scale is the honest axis.
      <MeasurementChart key="ydomain" data={extreme()} yDomain={[0, 300]} range={{ preset: "14d" }} />,
      // Buckets: the min–max band exists to show excursions.
      <MeasurementChart key="bucket" data={extreme()} grain="day" range={{ preset: "14d" }} />,
    ];
    for (const chart of cases) {
      const { unmount } = render(chart);
      expect(toggle()).toBeNull();
      unmount();
    }
  });

  it("fences each blood-pressure series on its own", () => {
    // Pooled, systolic + diastolic are bimodal and hide the 240; per series, it is flagged.
    const sys = [118, 120, 122, 125, 240];
    const dia = [78, 80, 79, 81, 82];
    const data = sys.map((s, i) => bp(END - (4 - i) * DAY, s, dia[i], i));
    // The chart draws only the bands its caller passes (the delivered server policy).
    const { container } = render(
      <MeasurementChart data={data} range={{ preset: "14d" }} refLow={90} refHigh={120} ref2Low={60} ref2High={80} />,
    );
    fireEvent.click(toggle()!);
    expect(Math.max(...tickValues(container))).toBeLessThanOrEqual(131.5);
    // Both reference bands are still on the fitted axis.
    expect(container.querySelectorAll('rect[class="fill-success/10"]')).toHaveLength(2);
    const edge = edgeMarkers(container);
    expect(edge).toHaveLength(1);
    expect(edge[0].querySelector("title")?.textContent).toContain("240/82 mmHg");
  });

  it("starts every series unfitted, even when the chart is handed a new one", () => {
    const { rerender } = render(<MeasurementChart data={extreme()} range={{ preset: "14d" }} />);
    fireEvent.click(toggle()!);
    expect(toggle()?.getAttribute("aria-pressed")).toBe("true");
    const heart = extreme().map((m, i) => ({ ...m, metric_type: "heart_rate" as const, unit: "bpm", value: [60, 62, 61, 63, 190][i] }));
    rerender(<MeasurementChart data={heart} range={{ preset: "14d" }} />);
    expect(toggle()?.getAttribute("aria-pressed")).toBe("false");
  });

  it("counts points, not readings, when the payload is a decimated sample", () => {
    render(<MeasurementChart data={extreme()} readingCount={5000} range={{ preset: "14d" }} />);
    fireEvent.click(toggle()!);
    expect(screen.getByText("Focused on usual readings: 1 point above the axis")).toBeTruthy();
  });
});

// The chart's window ends on the newest reading, so a note dated "now" — or any time
// after the newest reading — fell outside it and was never drawn. `annotationsUntil` (the END of
// the window the caller fetched) lets the right edge reach the latest note at or before it.
describe("MeasurementChart chart notes after the newest reading", () => {
  const HOUR = 3_600_000;
  const iso = (t: number) => new Date(t).toISOString();
  // A browser-LOCAL calendar date, as the custom-range picker produces.
  const ymd = (t: number) => {
    const d = new Date(t);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  };
  // Six readings, END-10d … END-5d: not sparse, so the window is the data's own.
  const six = () => series([10, 9, 8, 7, 6, 5].map((d) => END - d * DAY));
  const note = (at: number, text = "Started insulin", id = "n1") => ({ id, at: iso(at), note: text });
  const noteTitle = (c: HTMLElement) => c.querySelector("g.cursor-pointer > title")?.textContent ?? null;
  const ariaLabel = (c: HTMLElement) => c.querySelector('svg[role="img"]')?.getAttribute("aria-label") ?? "";

  it("stretches a preset window's right edge to a note after the newest reading", () => {
    const { container } = render(
      <MeasurementChart
        data={six()}
        range={{ preset: "14d" }}
        annotations={[note(END)]}
        annotationsUntil={END + 6 * HOUR}
      />,
    );
    expect(noteTitle(container)).toContain("Started insulin");
    expect(axisEnds(container)[1]).toBe(short(END));
    expect(ariaLabel(container)).toContain(`to ${formatDate(END)}`);
  });

  it("leaves every caller that passes no annotationsUntil unchanged", () => {
    const { container } = render(
      <MeasurementChart data={six()} range={{ preset: "14d" }} annotations={[note(END)]} />,
    );
    expect(noteTitle(container)).toBeNull();
    expect(axisEnds(container)[1]).toBe(short(END - 5 * DAY));
  });

  it("never reaches a future-dated note past annotationsUntil", () => {
    const { container } = render(
      <MeasurementChart
        data={six()}
        range={{ preset: "14d" }}
        annotations={[note(END + 3 * DAY, "Surgery")]}
        annotationsUntil={END + 6 * HOUR}
      />,
    );
    expect(noteTitle(container)).toBeNull();
    expect(axisEnds(container)[1]).toBe(short(END - 5 * DAY));
  });

  it("moves nothing for a note before the newest reading", () => {
    const { container } = render(
      <MeasurementChart
        data={six()}
        range={{ preset: "14d" }}
        annotations={[note(END - 7 * DAY)]}
        annotationsUntil={END + 6 * HOUR}
      />,
    );
    expect(noteTitle(container)).toContain("Started insulin");
    expect(axisEnds(container)[1]).toBe(short(END - 5 * DAY));
    // The left edge never moves either: it is still the first reading.
    expect(axisEnds(container)[0]).toBe(short(END - 10 * DAY));
  });

  it("reaches the note in an 'all' window too", () => {
    const { container } = render(
      <MeasurementChart
        data={six()}
        showControls={false}
        annotations={[note(END)]}
        annotationsUntil={END + 6 * HOUR}
      />,
    );
    expect(noteTitle(container)).toContain("Started insulin");
    expect(axisEnds(container)[1]).toBe(short(END));
  });

  it("reaches a note inside a custom range, never one after it", () => {
    const customEnd = new Date(`${ymd(END)}T23:59:59`).getTime();
    const range = { preset: "custom", start: ymd(END - 10 * DAY), end: ymd(END) };
    const { container, unmount } = render(
      <MeasurementChart data={six()} range={range} annotations={[note(END)]} annotationsUntil={customEnd} />,
    );
    expect(noteTitle(container)).toContain("Started insulin");
    expect(axisEnds(container)[1]).toBe(short(END));
    unmount();

    const { container: after } = render(
      <MeasurementChart
        data={six()}
        range={range}
        annotations={[note(END + 2 * DAY, "Later")]}
        annotationsUntil={customEnd}
      />,
    );
    expect(noteTitle(after)).toBeNull();
    expect(axisEnds(after)[1]).toBe(short(END - 5 * DAY));
  });

  it("lets a drag-to-zoom win over the note", () => {
    const { container } = render(
      <MeasurementChart
        data={six()}
        range={{ preset: "14d" }}
        annotations={[note(END)]}
        annotationsUntil={END + 6 * HOUR}
      />,
    );
    expect(noteTitle(container)).toContain("Started insulin");
    const left = padLeft(container);
    const svg = screen.getByRole("img", { name: /Mood over time/ });
    svg.getBoundingClientRect = () =>
      ({ left: 0, top: 0, right: 600, bottom: 208, width: 600, height: 208, x: 0, y: 0 }) as DOMRect;
    // Zoom into the left third — readings, but not the note at the right edge.
    const third = left + (PLOT_RIGHT - left) / 3;
    fireEvent.mouseDown(svg, { clientX: left + 2 });
    fireEvent.mouseMove(svg, { clientX: third });
    fireEvent.mouseUp(svg, { clientX: third });
    expect(screen.getByRole("button", { name: "Reset zoom" })).toBeTruthy();
    expect(container.querySelector('svg[role="img"]')).not.toBeNull();
    expect(noteTitle(container)).toBeNull();
  });

  it("reaches a note past a sparse window's fetch end", () => {
    const { container } = render(
      <MeasurementChart
        data={series([END - 5 * DAY, END - 4 * DAY])}
        showControls={false}
        // Ends two days before the note — further than the 3% pad reaches.
        domain={{ startMs: END - 30 * DAY, endMs: END - 2 * DAY }}
        annotations={[note(END)]}
        annotationsUntil={END + 6 * HOUR}
      />,
    );
    expect(noteTitle(container)).toContain("Started insulin");
    // The axis label names the note's date — the unpadded window's new right edge.
    expect(axisEnds(container)[1]).toBe(short(END));
  });

  it("renders byte-identically when no note qualifies", () => {
    const dense = series(Array.from({ length: 20 }, (_, i) => END - (20 - i) * DAY));
    const without = render(
      <MeasurementChart data={dense} showControls={false} range={{ preset: "30d" }} annotations={[]} />,
    ).container.innerHTML;
    const withUntil = render(
      <MeasurementChart
        data={dense}
        showControls={false}
        range={{ preset: "30d" }}
        annotations={[]}
        annotationsUntil={END + 6 * HOUR}
      />,
    ).container.innerHTML;
    expect(withUntil).toBe(without);
  });
});

it("nullable_bucket_gap_breaks_the_line_and_exact_range_ribbon", () => {
  const data = [1,3,4,5].map((day, i) => ({...mood(END - (6-day)*DAY, 5+i, i), bucketMin: 4+i, bucketMax: 6+i, bucketCount: 2, bucketTotal: 10+2*i}));
  const {container} = render(<MeasurementChart data={data} grain="day" showControls={false} range={{preset:"1y"}} />);
  const bands = [...container.querySelectorAll("path")].filter(p => p.classList.contains("fill-primary/20"));
  expect(bands).toHaveLength(2);
  const line = container.querySelector('path.stroke-primary[fill="none"]');
  expect(line?.getAttribute("d")?.match(/M /g)).toHaveLength(2);
});

it("synthetic_nonmeasurement_chart_points_still_render", () => {
  const {container}=render(<MeasurementChart data={[mood(END,4)]} />);
  expect(markers(container)).toHaveLength(1);
});

import {measurementFetchBounds} from "@/lib/timeRange";
it.each([
  ["autumn", "2026-10-25T23:30:00Z", "2026-10-11T23:00:00Z", "2026-10-11T23:05:00Z"],
  ["spring", "2026-03-29T22:30:00Z", "2026-03-16T00:00:00Z", "2026-03-16T00:05:00Z"],
])("keeps the resolved first day in a dense London 14D chart across %s DST", (_, last, start, first) => {
  const win = measurementFetchBounds({preset: "14d"}, "Europe/London", Date.parse(last));
  const points = series([Date.parse(first), ...[3, 2, 1].map(d => Date.parse(last) - d * DAY), Date.parse(last)]);
  const changed = vi.fn();
  const {container} = render(
    <MeasurementChart data={points} range={{preset: "14d"}} showControls={false}
      measurementWindow={win} domain={{startMs: win.startMs, endMs: win.endExclusiveMs}} onRangeChange={changed} />,
  );
  // The resolved midnight is the floor, so the first-day reading stays; the axis starts at it.
  expect(Date.parse(first)).toBeGreaterThanOrEqual(win.startMs);
  expect(win.startMs).toBe(Date.parse(start));
  expect(changed).toHaveBeenLastCalledWith(new Date(first), new Date(last));
  expect(screen.getByRole("img", {name: /^Mood over time\. 5 points,/})).toBeTruthy();
  const svg = screen.getByRole("img", {name: /Mood over time/});
  svg.getBoundingClientRect = () =>
    ({left: 0, top: 0, right: 600, bottom: 208, width: 600, height: 208, x: 0, y: 0}) as DOMRect;
  fireEvent.mouseMove(svg, {clientX: padLeft(container)});
  expect([...container.querySelectorAll("svg text")].some(t => t.textContent === formatDateTime(first))).toBe(true);
});

it("starts and ends a dense custom account window at its readings, like the presets (chartWindow twin)", () => {
  const range = {preset: "custom", start: "2026-10-02", end: "2026-10-16"};
  const win = measurementFetchBounds(range, "Asia/Kathmandu");
  const first = win.startMs + 3 * DAY;
  const last = win.endExclusiveMs - 2 * DAY;
  const changed = vi.fn();
  render(
    <MeasurementChart data={series([first, first + DAY, first + 2 * DAY, first + 3 * DAY, last])} range={range}
      showControls={false} measurementWindow={win} domain={{startMs: win.startMs, endMs: win.endExclusiveMs}}
      onRangeChange={changed} />,
  );
  // Android/iOS chartWindow pin the same window: max(start, first) to min(end, last).
  expect(changed).toHaveBeenLastCalledWith(new Date(first), new Date(last));
});

it("bounds a generic custom chart by the days shown, with a New York account on a UTC device", () => {
  vi.stubEnv("TZ", "UTC");
  setUserTimeZone("America/New_York");
  try {
    // Whole-day points are noon in the display zone, so the bounds must be that zone's days too.
    const start = Date.parse("2026-10-02T04:00:00Z");
    const end = Date.parse("2026-10-17T03:59:59Z");
    const changed = vi.fn();
    const {container} = render(
      <MeasurementChart data={series([start, start + DAY, end, end + 500])} discrete
        seriesLabel="Lab result" showControls={false}
        range={{preset: "custom", start: "2026-10-02", end: "2026-10-16"}} onRangeChange={changed} />,
    );
    expect(changed).toHaveBeenLastCalledWith(new Date(start), new Date(end));
    expect(screen.getByRole("img", {name: /^Lab result over time\. 3 points,/})).toBeTruthy();
    expect(markers(container)).toHaveLength(3);
  } finally {setUserTimeZone(undefined); vi.unstubAllEnvs();}
});

it.each([
  {preset: "custom", start: "2026-10-02", end: "2026-10-16"},
  {preset: "14d"},
])("labels the included final account day of a sparse $preset chart", range => {
  setUserTimeZone("Asia/Kathmandu");
  try {
    const win = measurementFetchBounds(range, "Asia/Kathmandu", Date.parse("2026-10-16T12:00:00Z"));
    const changed = vi.fn();
    const {container} = render(
      <MeasurementChart data={[mood(Date.parse("2026-10-16T12:00:00Z"))]} range={range} showControls={false}
        measurementWindow={win} domain={{startMs: win.startMs, endMs: win.endExclusiveMs}} onRangeChange={changed} />,
    );
    expect(axisEnds(container)[1]).toBe(short(Date.parse("2026-10-16T12:00:00Z")));
    expect(screen.getByRole("img", {name: /Mood over time/}).getAttribute("aria-label"))
      .toContain(`to ${formatDate("2026-10-16")},`);
    // The label changes, while the exclusive drawing edge and its 3% pad stay in place.
    expect(changed).toHaveBeenLastCalledWith(
      new Date(win.startMs - (win.endExclusiveMs - win.startMs) * 0.03),
      new Date(win.endExclusiveMs + (win.endExclusiveMs - win.startMs) * 0.03),
    );
  } finally {setUserTimeZone(undefined);}
});

it("hard-filters account dates before sparse padding and tooltip inspection", () => {
  const win = measurementFetchBounds({preset: "custom", start: "2026-10-16", end: "2026-10-16"}, "Asia/Kathmandu");
  const last = {...mood(win.endExclusiveMs - 1, 4), measured_at: "2026-10-16T18:14:59.999999Z"};
  const {container} = render(<MeasurementChart data={[last, mood(win.endExclusiveMs, 999)]} showControls={false} range={{preset: "custom", start: "2026-10-16", end: "2026-10-16"}} measurementWindow={win} domain={{startMs: win.startMs, endMs: win.endExclusiveMs}} />);
  expect(markers(container)).toHaveLength(1);
  const svg = screen.getByRole("img", {name: /Mood over time/});
  expect(svg.getAttribute("aria-label")).toContain("1 point");
  fireEvent.mouseMove(svg, {clientX: PLOT_RIGHT});
  expect(container.textContent).not.toContain("999");
  expect(markers(container)[0].querySelector("title")?.textContent).toContain("4");
});

it("keeps cumulative readings on their account day before collapsing", () => {
  const win = measurementFetchBounds({preset: "custom", start: "2026-10-16", end: "2026-10-16"}, "Asia/Kathmandu");
  const {container} = render(<MeasurementChart data={[mood(win.startMs + 60_000, 250), mood(win.endExclusiveMs, 999)]} cumulative measurementWindow={win} range={{preset: "custom", start: "2026-10-16", end: "2026-10-16"}} showControls={false} />);
  expect(container.textContent).not.toContain("No readings in this range");
  expect(container.querySelector("svg title")?.textContent).toContain("250");
  expect(container.textContent).not.toContain("999");
});

it("draws one source per day when a phone and a cloud wearable both report it", () => {
  const win = measurementFetchBounds({preset: "custom", start: "2026-10-16", end: "2026-10-16"}, "Asia/Kathmandu");
  const at = win.startMs + 3_600_000;
  const phone = {...mood(at, 9000), id: "phone", source: "health_app"} as Measurement;
  const ring = {...mood(at + 60_000, 8000), id: "ring", source: "device", source_app: "Oura"} as Measurement;
  const {container} = render(<MeasurementChart data={[phone, ring]} cumulative measurementWindow={win} range={{preset: "custom", start: "2026-10-16", end: "2026-10-16"}} showControls={false} />);
  expect(container.querySelector("svg title")?.textContent).toContain("8,000");
  expect(container.textContent).not.toContain("17000");
});

it("draws a cloud day total on its own day in New Zealand, beside the phone's next day", () => {
  const range = {preset: "custom", start: "2026-10-08", end: "2026-10-09"};
  const win = measurementFetchBounds(range, "Pacific/Auckland");
  const ring = {...mood(Date.parse("2026-10-08T10:00:00Z"), 8000), id: "ring", source: "device", source_app: "Oura"} as Measurement;
  const phone = {...mood(Date.parse("2026-10-08T23:00:00Z"), 9000), id: "phone", source: "health_app"} as Measurement;
  setUserTimeZone("Pacific/Auckland");
  try {
    const {container} = render(<MeasurementChart data={[ring, phone]} cumulative measurementWindow={win} range={range} showControls={false} />);
    const titles = [...container.querySelectorAll("svg title")].map(t => t.textContent ?? "");
    expect(titles.find(t => t.includes("8,000"))).toContain(formatDate("2026-10-08"));
    expect(titles.find(t => t.includes("9,000"))).toContain(formatDate("2026-10-09"));
  } finally {setUserTimeZone(undefined);}
});

// The legend's band and target print like a reading — whole numbers as is,
// else one decimal — so a °F band reads "97.0–99.0" and a lb target "154.3", on the same rule as
// the tiles and the card (the legend used Math.round(v*10)/10, which dropped the ".0").
describe("MeasurementChart legend band text", () => {
  it("prints a converted band and target like a reading", () => {
    const pts = series([END - 2 * DAY, END - DAY, END]).map((p) => ({ ...p, unit: "°F" }));
    const { container } = render(
      <MeasurementChart data={pts} showControls={false} refLow={96.97999999999999} refHigh={98.96}
        target={154.3235835294143} yLabel="Temperature (°F)" />,
    );
    expect(container.textContent).toContain("your range 97.0–99.0");
    expect(container.textContent).toContain("target 154.3");
    expect(container.textContent).not.toMatch(/96\.97|154\.32/);
  });

  it("keeps a canonical band and target exactly as before", () => {
    const { container } = render(
      <MeasurementChart data={series([END - 2 * DAY, END - DAY, END])} showControls={false}
        refLow={3.9} refHigh={7.8} target={70} />,
    );
    expect(container.textContent).toContain("your range 3.9–7.8");
    expect(container.textContent).toContain("target 70");
  });
});

// A lab trend whose results carry different ranges draws each result's own
// range at that result, instead of one band across every result.
describe("MeasurementChart per-result ranges", () => {
  const two = [mood(END - 10 * DAY, 4, 0), mood(END, 5, 1)];
  const whiskers = (container: HTMLElement) => [...container.querySelectorAll('[data-testid="point-range"]')];
  const midX = (line: Element) => (Number(line.getAttribute("x1")) + Number(line.getAttribute("x2"))) / 2;
  const ys = (g: Element) => [...g.querySelectorAll("line")].flatMap((l) => [Number(l.getAttribute("y1")), Number(l.getAttribute("y2"))]);

  it("draws a whisker at each reading, marks every reading, and drops the band", () => {
    const { container } = render(
      <MeasurementChart data={two} showControls={false}
        pointRanges={{ r0: { low: 3, high: 6, suggested: false }, r1: { low: 3.5, high: 40, suggested: false } }} />,
    );
    const groups = whiskers(container);
    expect(groups).toHaveLength(2);
    for (const g of groups) expect(g.getAttribute("aria-hidden")).toBe("true");
    const markerXs = markers(container).map((c) => Number(c.getAttribute("cx")));
    expect(markerXs).toHaveLength(2);
    groups.forEach((g, i) => {
      for (const line of g.querySelectorAll("line")) expect(midX(line)).toBeCloseTo(markerXs[i], 6);
      // The stem plus a cap at each bound.
      expect(g.querySelectorAll("line")).toHaveLength(3);
    });
    expect(container.querySelectorAll('rect[class="fill-success/10"]')).toHaveLength(0);
    const label = screen.getByRole("img", { name: /Mood over time/ }).getAttribute("aria-label") ?? "";
    expect(label.endsWith(` ${PER_POINT_RANGES_SPOKEN}`)).toBe(true);
    // A bound far above the readings joins the Y scale, so its cap sits inside the plot.
    for (const y of groups.flatMap(ys)) {
      expect(y).toBeGreaterThanOrEqual(16);
      expect(y).toBeLessThanOrEqual(208 - 44);
    }
  });

  it("draws only the cap of a one-sided range", () => {
    const { container } = render(
      <MeasurementChart data={two} showControls={false}
        pointRanges={{ r0: { low: null, high: 5, suggested: false }, r1: { low: null, high: null, suggested: false } }} />,
    );
    const groups = whiskers(container);
    expect(groups).toHaveLength(1);
    const lines = groups[0].querySelectorAll("line");
    expect(lines).toHaveLength(1);
    expect(lines[0].getAttribute("y1")).toBe(lines[0].getAttribute("y2"));
    expect(midX(lines[0])).toBeCloseTo(Number(markers(container)[0].getAttribute("cx")), 6);
  });

  it("leaves a chart with no range on any reading exactly as it was", () => {
    const { container } = render(
      <MeasurementChart data={two} showControls={false}
        pointRanges={{ r0: { low: null, high: null, suggested: false } }} />,
    );
    expect(whiskers(container)).toHaveLength(0);
    expect(markers(container)).toHaveLength(1);
    expect(screen.getByRole("img").getAttribute("aria-label")).not.toContain(PER_POINT_RANGES_SPOKEN);
  });
});

import { act } from "@testing-library/react";
import { setUserFormatPreferences, clearUserFormatPreferences } from "@/lib/utils";
it("invalidates mounted chart dates and its cached accessible description", () => {
  setUserFormatPreferences({ country: "GB", timezone: "UTC" });
  try {
    const { container } = render(<MeasurementChart data={series([Date.parse("2026-06-22T08:05:00Z")])} showControls={false} />);
    expect(container.querySelector("svg[role=img]")?.getAttribute("aria-label")).toContain("22/06/2026");
    act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }));
    expect(container.querySelector("svg[role=img]")?.getAttribute("aria-label")).toContain("06/22/2026");
  } finally { act(clearUserFormatPreferences); }
});

it("shows no readings, and does not crash, for a custom range with a mistyped year", () => {
  render(<MeasurementChart data={series([Date.parse("2026-10-02T12:00:00Z"), Date.parse("2026-10-03T12:00:00Z")])}
    showControls={false} range={{preset: "custom", start: "2026-10-01", end: "20261-10-16"}} />);
  expect(screen.getByText(/No readings/)).toBeTruthy();
});

// TWIN: Android a_lab_trend_point_is_its_own_collection_day_in_every_zone ↔ iOS.
it("keeps a whole-day point exactly fourteen days back when the clocks changed in between", () => {
  setUserTimeZone("America/New_York");
  try {
    const days = ["2026-10-25", "2026-10-28", "2026-10-31", "2026-11-03", "2026-11-06", "2026-11-08"];
    render(<MeasurementChart dateOnly showControls={false} range={{ preset: "14d" }}
      data={series(days.map((day) => Date.parse(civilNoonIso(day))))} />);
    expect(screen.getByRole("img").getAttribute("aria-label")).toContain("6 points");
  } finally { setUserTimeZone(undefined); }
});
