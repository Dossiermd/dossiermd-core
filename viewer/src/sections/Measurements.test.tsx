/**
 * Measurements, against a real fixture archive.
 *
 * The assertions that matter are about HONESTY, not layout: the chart must say what grain it
 * is drawing, draw the bucket band when it is aggregated, drop it when it isn't, and label
 * both axes. Those are binding conventions (CLAUDE.md), and
 * they are what a reader trusts years after the export.
 */
import { formatDate, setUserTimeZone } from "@/lib/utils";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DatasetRows, MeasurementDailyBucket } from "~/data/datasets";
import { bootOrNull, ingest } from "~/data/loader";
import type { ViewerContext } from "~/data/contract";
import { canonicalFixtureMeasurement, deliverCanonicalFixtureArchive as deliverFixtureArchive, canonicalFixtureBoot as fixtureBoot, resetArchive } from "~/test/archive";
import { expectNoAxeViolations } from "~/test/axe";
import { FIXTURES } from "~/test/fixtures";
import { renderSection as renderArchiveSection, showMember } from "~/test/render";
import { MeasurementDetail, MeasurementsIndex } from "./Measurements";
import registry from "../../../tests/fixtures/measurement_registry_v1.json";
import { clinicalAppPolicy, clinicalPolicyMetadata } from "~/test/clinical";

type Reading = DatasetRows["measurements"];

const MAYA = "11111111-1111-4111-8111-111111111111";
const THEO = "22222222-2222-4222-8222-222222222222";

it("shows retained originals and unavailable offline verdicts for unsupported registry metadata", () => {
  const boot = fixtureBoot();
  ingest(["boot", 0, { ...boot, manifest: { ...boot.manifest, schema_version: 4,
    measurement_units: { ...registry, registry_version: 99 }, measurement_policy_version: 99 } }]);
  showMember(MAYA);
  showDetail("blood_glucose");
  expect(screen.getByText(/Unsupported measurement registry/)).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Original readings" })).toBeTruthy();
  expect(screen.getAllByText(/mmol\/L/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/Unit needs review — excluded from calculations/).length).toBeGreaterThan(0);
  expect(screen.queryByText("In range")).toBeNull();
});

// renderSection installs the archive's own account format (the fixture's Zurich); these
// cases pin their zone after it, so each reads in the zone it names.
let zone = "UTC";
function renderSection(...args: Parameters<typeof renderArchiveSection>) {
  // The first render must already read in the pinned zone (a window drawn in Zurich would
  // request raw shards these cases forbid), so the archive's own context names it too.
  const boot = bootOrNull();
  if (boot?.viewer_context) {
    (boot as { viewer_context: ViewerContext }).viewer_context = {
      ...boot.viewer_context, user: { ...boot.viewer_context.user, timezone: zone },
    };
  }
  const result = renderArchiveSection(...args);
  act(() => setUserTimeZone(zone));
  return result;
}

beforeEach(() => {
  resetArchive();
  zone = "UTC";
  setUserTimeZone("UTC");
  localStorage.clear();
  deliverFixtureArchive();
});
afterEach(() => {
  setUserTimeZone(undefined);
  cleanup();
  resetArchive();
});

/** Did anything inject a shard script for this dataset? The loader appends one per file it
 *  wants, so this answers "was this dataset asked for at all?". */
function requested(key: string): boolean {
  return document.head.querySelector(`script[src^='viewer/data/${key}-']`) != null;
}

/** The chart legend's "n = …" chip. Read from the DOM because React splits it across text
 *  nodes, which a text matcher can't see through. */
function legendCount(container: HTMLElement): string | undefined {
  return [...container.querySelectorAll("span")]
    .map((el) => el.textContent ?? "")
    .find((text) => text.startsWith("n = "));
}

function showDetail(key: string) {
  return renderSection(<MeasurementDetail />, {
    route: `/measurements/${key}`,
    path: "/measurements/:metric",
  });
}

/** One of Maya's readings, for a series the shared fixtures don't carry. */
function reading(
  over: Pick<Reading, "metric_type" | "measured_at" | "value"> & Partial<Reading>,
): Reading {
  return {
    id: `extra-${over.metric_type}-${over.custom_metric ?? ""}-${over.measured_at}`,
    member_id: MAYA,
    custom_metric: null,
    unit: null,
    value2: null,
    notes: null,
    source: "manual",
    source_app: null,
    source_id: null,
    source_label: null,
    ...over,
  };
}

/**
 * Deliver one more series as a SECOND shard part — its readings and their exact UTC-day
 * roll-up (a port of `daily_buckets` in `app/export/viewer.py`, as the archive always carries
 * both) — so a case gets a shape the shared fixtures lack without every other suite that reads
 * them seeing it too. Readings must be passed in time order.
 */
function deliverSeries(readings: Reading[]): void {
  const buckets = new Map<string, MeasurementDailyBucket & { total: number; min: number; max: number }>();
  for (const m of readings) {
    const day = m.measured_at.slice(0, 10);
    const key = [m.member_id, m.metric_type, m.custom_metric ?? "", m.unit ?? "", day].join("|");
    const b = buckets.get(key);
    if (b) {
      b.count += 1;
      b.total += m.value;
      b.min = Math.min(b.min, m.value);
      b.max = Math.max(b.max, m.value);
      b.last = m.value;
    } else {
      buckets.set(key, {
        member_id: m.member_id,
        metric_type: m.metric_type,
        custom_metric: m.custom_metric ?? null,
        unit: m.unit ?? null,
        day,
        count: 1,
        total: m.value,
        min: m.value,
        max: m.value,
        first: m.value,
        last: m.value,
      });
    }
  }
  ingest(["measurements", 1, { rows: readings.map(canonicalFixtureMeasurement) }]);
  ingest(["measurements_daily", 1, { rows: [...buckets.values()] }]);
}

/** A dense heart-rate trace: 60 readings a day for 20 days (1,200) — too many to promote. */
function deliverDenseSeries(extra: Reading[] = []): void {
  const rows: Reading[] = [];
  for (let d = 0; d < 20; d += 1) {
    for (let k = 0; k < 60; k += 1) {
      rows.push(
        reading({
          metric_type: "heart_rate",
          unit: "bpm",
          measured_at: new Date(Date.UTC(2026, 6, 1 + d, 0, 10 + k * 20)).toISOString(),
          value: 60 + ((d + k) % 20),
        }),
      );
    }
  }
  deliverSeries([...rows, ...extra]);
}

/** The chart's reading markers (each carries its own `<title>`). */
function markers(chart: HTMLElement): Element[] {
  return [...chart.querySelectorAll("circle")].filter((c) => c.querySelector("title"));
}

it("keeps local October 10 in a seven-day Kiritimati preset ending on the final observation's October 16", async () => {
  zone = "Pacific/Kiritimati"; setUserTimeZone(zone);
  deliverSeries([
    reading({ metric_type: "heart_rate", unit: "bpm", measured_at: "2026-10-09T20:00:00Z", value: 60 }),
    reading({ metric_type: "heart_rate", unit: "bpm", measured_at: "2026-10-16T00:00:00Z", value: 70 }),
  ]);
  const { container } = showDetail("heart_rate");
  await screen.findByRole("tab", { name: "7D" });
  fireEvent.click(screen.getByRole("tab", { name: "7D" }));
  await screen.findByRole("img", { name: /Heart rate/ });
  expect(legendCount(container)).toBe("n = 2");
});

it("links an original reading to its document, only when this archive carries it", () => {
  const document = FIXTURES.documents[0];
  deliverSeries([
    reading({ metric_type: "heart_rate", unit: "bpm", measured_at: "2026-07-20T08:00:00Z", value: 61, source: "lab_import", document_id: document.id }),
    reading({ metric_type: "heart_rate", unit: "bpm", measured_at: "2026-07-20T09:00:00Z", value: 62, source: "lab_import", document_id: "not-in-this-archive" }),
    reading({ metric_type: "heart_rate", unit: "bpm", measured_at: "2026-07-20T10:00:00Z", value: 63 }),
  ]);
  showDetail("heart_rate");
  const links = screen.getAllByRole("link", { name: /^From / });
  expect(links.map((a) => [a.textContent, a.getAttribute("href")])).toEqual([
    [`From ${document.filename}`, `/documents/${document.id}`],
  ]);
});

describe("the measurements index", () => {
  it("shows one tile per series, with its latest reading", () => {
    renderSection(<MeasurementsIndex />, { route: "/measurements" });
    const weight = screen.getByRole("link", { name: /Weight/ });
    expect(weight.getAttribute("href")).toBe("/measurements/weight");
    expect(weight.textContent).toContain("20 readings");
    expect(screen.getByRole("link", { name: /Blood glucose/ }).textContent).toContain(
      "20 readings",
    );
  });

  it("sends a search result straight to that series' chart", () => {
    renderSection(<MeasurementsIndex />, {
      route: "/measurements?member=x&metric=other%3Ahydration",
      path: "/measurements",
    });
    expect(screen.getByTestId("route").textContent).toBe("/measurements/other%3Ahydration");
  });

  it("lists the person's stand tests and daily check-ins", () => {
    renderSection(<MeasurementsIndex />, { route: "/measurements" });
    expect(screen.getByRole("heading", { name: "Stand tests" })).toBeTruthy();
    expect(screen.getByText("1m 88 · 3m 94 · 5m 91")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Daily check-ins" })).toBeTruthy();
    expect(screen.getByText("poor sleep, skipped meal")).toBeTruthy();
  });

  it("never asks for a readings shard — the tiles come from the day buckets", () => {
    renderSection(<MeasurementsIndex />, { route: "/measurements" });
    // The probe is the injected <script>, not the store: the test harness delivers every
    // dataset up front, so only "did this page ASK for the file?" is a faithful question.
    // The index is the page a reader opens first; pulling a decade of CGM here would undo
    // the whole shard economy.
    expect(requested("measurements")).toBe(false);
    expect(requested("measurements_daily")).toBe(true);
  });

  it("has no accessibility violations", async () => {
    const { container } = renderSection(<MeasurementsIndex />, { route: "/measurements" });
    await expectNoAxeViolations(container);
  });
});

describe("the grain a window is drawn at", () => {
  it("draws day buckets — labelled, with the exact min–max band — over a dense wide window", () => {
    // 1,200 heart-rate readings over 20 days: the default 30-day window is wider than the raw
    // threshold AND holds more readings than promotion allows, so it must aggregate.
    deliverDenseSeries();
    const { container } = showDetail("heart_rate");
    const chart = screen.getByRole("img", {
      // The accessible name says the GRAIN as well as the series, so a screen-reader user
      // learns they are hearing daily means rather than readings. It then goes on to give
      // the period, extent and direction, hence the prefix match.
      name: /^Heart rate over time — daily mean, shaded daily range\./,
    });
    expect(chart).toBeTruthy();
    // The richer half of the label — a chart that only said "Heart rate over time" conveyed
    // nothing about what the picture shows.
    expect(chart.getAttribute("aria-label")).toMatch(/\d+ points, .+ to .+, .+ to .+\.$/);
    // A measurement chart never speaks a sampled trend.
    expect(chart.getAttribute("aria-label")).not.toMatch(/trending|steady/);
    expect(screen.getByText("daily range (min–max)")).toBeTruthy();
    // The band itself: one filled polygon per contiguous run, decorative so aria-hidden.
    expect(container.querySelectorAll('path[aria-hidden="true"]').length).toBeGreaterThan(0);
    // Counts say what they count — days, not readings.
    expect(legendCount(container)).toBe("n = 20 days");
    // And the readings it decided not to draw stay on disk.
    expect(requested("measurements")).toBe(false);
  });

  it("keeps a dense wide window bucketed off UTC, with its partial last day read exactly", async () => {
    // Kathmandu: the account day never starts at a UTC midnight, so the window's first and last
    // UTC days are partial. They are read from their readings; every whole day stays a bucket —
    // never a whole-window raw read of the archive.
    zone = "Asia/Kathmandu"; setUserTimeZone(zone);
    deliverDenseSeries([reading({ metric_type: "heart_rate", unit: "bpm", measured_at: "2026-07-21T05:00:00Z", value: 99 })]);
    const { container } = showDetail("heart_rate");
    const chart = await screen.findByRole("img", { name: /^Heart rate over time — daily mean, shaded daily range\./ });
    expect(chart).toBeTruthy();
    // 20 whole July days plus the 21st's slice up to its 18:15Z account midnight.
    expect(legendCount(container)).toBe("n = 21 days");
  });

  it("hides reading-level statistics when the window is bucketed", () => {
    deliverDenseSeries();
    showDetail("heart_rate");
    expect(
      screen.getByText(/Summary unavailable — offline measurement policy/),
    ).toBeTruthy();
    expect(screen.getByRole("img", { name: /daily mean, shaded daily range\. 20 points/ })).toBeTruthy();
  });

  it("draws a few DENSE day buckets over their own days, not stretched across the preset", () => {
    // 600 heart-rate readings on 1 July and 600 on 21 July. 30D is past the raw threshold
    // and 1,200 readings are too many to promote, so the window stays bucketed — and two
    // buckets of 600 readings are not a sparse series (only a RAW chart takes
    // the sparse domain). Handed the 30-day domain, the chart opened on ten days of empty
    // axis before the first bucket, under a regimen strip that started on 1 July.
    const rows: Reading[] = [];
    for (const day of [1, 21]) {
      for (let k = 0; k < 600; k += 1) {
        rows.push(
          reading({
            metric_type: "heart_rate",
            unit: "bpm",
            measured_at: new Date(Date.UTC(2026, 6, day, 0, k * 2)).toISOString(),
            value: 60 + (k % 20),
          }),
        );
      }
    }
    deliverSeries(rows);
    showDetail("heart_rate");
    const chart = screen.getByRole("img", {
      name: /^Heart rate over time — daily mean, shaded daily range\. 2 points, /,
    });
    // A day bucket is plotted at its midday, and a dense chart spans exactly its data.
    const noon = (day: number) => Date.UTC(2026, 6, day, 12);
    expect(chart.getAttribute("aria-label")).toContain(
      `${formatDate(noon(1))} to ${formatDate(noon(21))}`,
    );
  });

  it("promotes a wide window holding few readings to raw", () => {
    // Weight: 20 readings over 20 days. The 30-day default is past the raw threshold, but
    // buckets only earn their keep on dense data — 20 readings are drawn as themselves, and
    // the panel counts readings, not days.
    const { container } = showDetail("weight");
    const chart = screen.getByRole("img", { name: /^Weight over time\. 20 points, / });
    expect(chart.getAttribute("aria-label")).not.toMatch(/daily mean/);
    expect(screen.queryByText("daily range (min–max)")).toBeNull();
    expect(container.querySelectorAll('path[aria-hidden="true"]')).toHaveLength(0);
    expect(legendCount(container)).toBe("n = 20");
    expect(screen.getByText(/20 eligible readings · 0 excluded/)).toBeTruthy();
    expect(requested("measurements")).toBe(true);
  });

  it("drops to raw readings once the window is narrow enough", () => {
    const { container } = showDetail("weight");
    fireEvent.click(screen.getByRole("tab", { name: "7D" }));
    // No grain clause now — a raw window is not aggregated, and saying so would be a lie.
    const raw = screen.getByRole("img", { name: /^Weight over time\. \d+ points, / });
    expect(raw.getAttribute("aria-label")).not.toMatch(/daily mean/);
    expect(screen.queryByText("daily range (min–max)")).toBeNull();
    expect(container.querySelectorAll('path[aria-hidden="true"]')).toHaveLength(0);
    // Counted in readings now, not days — the legend's own words for a raw window.
    expect(legendCount(container)).toBe("n = 7");
  });

  it("keeps a short series raw at every window", () => {
    // Blood glucose spans 10 days — under the raw threshold even for "All".
    showDetail("blood_glucose");
    const chart = screen.getByRole("img", { name: /^Blood glucose over time\. / });
    expect(chart.getAttribute("aria-label")).not.toMatch(/daily mean/);
  });

  it("plots every reading on the window's first and last days", () => {
    // The first reading is 06:30Z on its day and the last 20:45Z on its day. A window stamped
    // at midday on each end dropped both and drew 18 of 20.
    showDetail("blood_glucose");
    expect(screen.getByRole("img", { name: /^Blood glucose over time\. 20 points, / })).toBeTruthy();
  });
});

describe("a promoted window while its readings load", () => {
  /**
   * Boot and every dataset EXCEPT the readings — the first paint of a real archive, where the
   * readings shard is a `<script>` that runs in a later task. jsdom never runs an injected
   * script, so holding the shard back reproduces that paint exactly (the load stays in
   * flight until the test delivers the shard, or fails it).
   */
  function deliverAllButReadings(): void {
    resetArchive();
    ingest(["boot", 0, fixtureBoot()]);
    for (const [key, rows] of Object.entries(FIXTURES)) {
      if (key !== "measurements" && rows.length) ingest([key, 0, { rows }]);
    }
  }
  const shard = () => document.head.querySelector("script[src^='viewer/data/measurements-']");

  it("draws the day buckets it was counted from until the readings arrive", () => {
    // Weight at 30D is promoted (20 readings). Its day buckets are already in memory and are
    // an exact picture of the same readings — "No readings in this range." over a series the
    // index just counted 20 readings for is what web's useMeasurementSeries guards against.
    deliverAllButReadings();
    const { container } = showDetail("weight");
    expect(shard()).not.toBeNull();
    expect(screen.queryByText("No readings in this range.")).toBeNull();
    expect(
      screen.getByRole("img", {
        name: /^Weight over time — daily mean, shaded daily range\. 20 points, /,
      }),
    ).toBeTruthy();

    act(() => ingest(["measurements", 0, { rows: FIXTURES.measurements.map(canonicalFixtureMeasurement) }]));
    const chart = screen.getByRole("img", { name: /^Weight over time\. 20 points, / });
    expect(chart.getAttribute("aria-label")).not.toMatch(/daily mean/);
    expect(legendCount(container)).toBe("n = 20");
  });

  it("keeps the day buckets on screen when the readings can't be read", () => {
    deliverAllButReadings();
    showDetail("weight");
    act(() => {
      shard()!.dispatchEvent(new Event("error"));
    });
    expect(screen.queryByText("No readings in this range.")).toBeNull();
    expect(screen.getByRole("img", { name: /^Weight over time — daily mean, / })).toBeTruthy();
  });

  it("has no bucket picture for a window that is raw by its span alone", () => {
    // 7D is raw whatever it holds — the live app has no buckets to show there either.
    deliverAllButReadings();
    showDetail("weight");
    fireEvent.click(screen.getByRole("tab", { name: "7D" }));
    expect(screen.queryByRole("img", { name: /daily mean/ })).toBeNull();
    // Settle the load so its timeout can't outlive the case.
    act(() => ingest(["measurements", 0, { rows: FIXTURES.measurements.map(canonicalFixtureMeasurement) }]));
  });
});

describe("a sparse series", () => {
  function deliverOneMoodReading(): void {
    deliverSeries([
      reading({
        metric_type: "other",
        custom_metric: "mood",
        measured_at: "2026-07-19T07:12:00.000Z",
        value: 4,
      }),
    ]);
  }

  it("draws a single reading at its date across the window, with no analytics panel", () => {
    // The headline case: the index tile said "1 reading" while the chart said "No readings in
    // this range" — the one-day extent was a zero-width window the reading fell outside.
    deliverOneMoodReading();
    showDetail("other%3Amood");
    expect(screen.queryByText("No readings in this range.")).toBeNull();
    const chart = screen.getByRole("img", { name: /^Mood over time\. 1 point, / });
    // At 30D the axis is the whole 30 days ending on the reading's day, so the reading sits
    // at the right-hand end — not centred in the ±12-hour void a one-point extent gives.
    const width = Number(chart.getAttribute("viewBox")?.split(" ")[2]);
    const dots = markers(chart);
    expect(dots.length).toBeGreaterThan(0);
    for (const dot of dots) expect(Number(dot.getAttribute("cx"))).toBeGreaterThan(width * 0.75);
    // One reading has no average, spread or trend to report.
    expect(screen.queryByText("Analytics")).toBeNull();
  });

  it("keeps sparse counts exact while withholding offline policy analytics", () => {
    // Theo's weight: three readings a year apart. "All" is a year-wide window holding three
    // readings, so it is promoted to raw — and three readings get the sparse panel.
    showMember(THEO);
    showDetail("weight");
    fireEvent.click(screen.getByRole("tab", { name: "All" }));
    expect(screen.getByRole("img", { name: /^Weight over time\. 3 points, / })).toBeTruthy();
    expect(screen.getByText(/3 eligible readings · 0 excluded/)).toBeTruthy();
    expect(screen.getByText(/Summary unavailable — offline measurement policy/)).toBeTruthy();
    expect(screen.queryByText("More statistics")).toBeNull();
  });

  it("spreads the regimen strip over the window the chart shows, not just the reading's day", () => {
    // Every fixture lane is ongoing, so over the 30 days the sparse chart spans each daily
    // lane has a month of adherence cells. Built over the data's own one-day window instead,
    // a lane could hold at most one — a month of axis with a single day of regimen on it.
    deliverOneMoodReading();
    const { container } = showDetail("other%3Amood");
    const strip = container.querySelector("svg[aria-label^='Regimen overlay']");
    expect(strip).toBeTruthy();
    const lanes = strip!.querySelectorAll(":scope > g");
    const cells = strip!.querySelectorAll(
      "rect[class*='fill-success'], rect[class*='fill-destructive']",
    );
    expect(cells.length).toBeGreaterThan(lanes.length);
  });
});

describe("a metric's chart", () => {
  it("titles both axes", () => {
    showDetail("weight");
    expect(screen.getByText("Weight (kg)")).toBeTruthy();
    expect(screen.getByText("Date")).toBeTruthy();
  });

  it("charts a mixed-unit glucose series in the unit the archive's country reads", () => {
    // Maya's CGM logs mmol/L; add one fingerprick in mg/dL. A US account reads mg/dL whatever
    // its metric/imperial toggle says — the fixture's "CH" would read mmol/L.
    const ctx = fixtureBoot().viewer_context!;
    resetArchive();
    deliverFixtureArchive({ viewer_context: { ...ctx, user: { ...ctx.user, country: "US" } } });
    deliverSeries([
      reading({
        metric_type: "blood_glucose",
        unit: "mg/dL",
        measured_at: "2026-07-20T21:30:00.000Z",
        value: 110,
      }),
    ]);
    showDetail("blood_glucose");
    expect(screen.getByText("Blood glucose (mg/dL)")).toBeTruthy();
  });

  // A band is the server-resolved policy; the archive carries none until the exporter writes
  // it, so no band is drawn — never a local override/default resolution.
  it("draws no band from the archive's raw range rows", () => {
    // The fixture overrides blood glucose to 3.9–7.8 with a 5.5 target.
    showDetail("blood_glucose");
    expect(screen.queryByText(/your range 3.9–7.8/)).toBeNull();
    expect(screen.queryByText(/your range \d/)).toBeNull();
    expect(screen.queryByText(/target 5.5/)).toBeNull();
  });

  it("marks the metric's chart notes on the timeline", () => {
    const { container } = showDetail("blood_glucose");
    expect(container.querySelector("title")?.textContent).toContain("Started metformin");
  });

  it("draws a note written later on the newest reading's day", () => {
    // Five morning mood readings (not sparse, so the chart's own window ends on the newest one,
    // 07:12) and a note that evening. The viewer's window runs to the end of that day, and the
    // chart's right edge now reaches a note inside it — it used to stop at 07:12.
    deliverSeries(
      [15, 16, 17, 18, 19].map((day, i) =>
        reading({
          metric_type: "other",
          custom_metric: "mood",
          measured_at: `2026-07-${day}T07:12:00.000Z`,
          value: 3 + (i % 3),
        }),
      ),
    );
    ingest([
      "annotations",
      1,
      {
        rows: [
          {
            id: "0a0b0000-0000-4000-8000-000000000099",
            member_id: MAYA,
            metric_type: "other",
            custom_metric: "mood",
            at: "2026-07-19T20:00:00+00:00",
            note: "Felt much better tonight",
          },
        ],
      },
    ]);
    const { container } = showDetail("other%3Amood");
    expect(screen.getByRole("img", { name: /^Mood over time\. 5 points, / })).toBeTruthy();
    expect(container.querySelector("g.cursor-pointer > title")?.textContent).toContain(
      "Felt much better tonight",
    );
  });

  it("draws no diastolic band from the archive's raw range rows either", () => {
    // The archive carries the override's diastolic half; the chart used to fall back to the
    // built-in 60–80 because the viewer never passed it on.
    deliverSeries(
      [15, 16, 17, 18, 19].map((day, i) =>
        reading({
          metric_type: "blood_pressure",
          unit: "mmHg",
          measured_at: `2026-07-${day}T07:12:00.000Z`,
          value: 118 + i,
          value2: 78 + (i % 3),
        }),
      ),
    );
    ingest([
      "metric_ranges",
      1,
      {
        rows: [
          {
            id: "0a0b0001-0000-4000-8000-000000000099",
            member_id: MAYA,
            metric_type: "blood_pressure",
            custom_metric: null,
            unit: "mmHg",
            low: 95,
            high: 125,
            target: null,
            value2_low: 65,
            value2_high: 85,
          },
        ],
      },
    ]);
    showDetail("blood_pressure");
    expect(screen.queryByText(/your range \(systolic\) 95–125 mmHg/)).toBeNull();
    expect(screen.queryByText(/range \(diastolic\)/)).toBeNull();
    expect(screen.getByText(/Summary unavailable — offline measurement policy/)).toBeTruthy();
  });

  it("shows the weight goal under the weight chart, and nowhere else", () => {
    const { unmount } = showDetail("weight");
    expect(screen.getByRole("heading", { name: "Weight goal" })).toBeTruthy();
    unmount();
    showDetail("blood_glucose");
    expect(screen.queryByRole("heading", { name: "Weight goal" })).toBeNull();
  });

  it("says so plainly when the archive holds no readings for the series", () => {
    render(<div />); // keep the harness honest about what is on screen
    cleanup();
    showDetail("steps");
    expect(screen.getByText("No readings for this series")).toBeTruthy();
  });
});

describe("the regimen overlay", () => {
  it("draws a lane strip naming what was being taken", () => {
    const { container } = showDetail("blood_glucose");
    const strip = container.querySelector("svg[aria-label^='Regimen overlay']");
    expect(strip).toBeTruthy();
    expect(strip?.getAttribute("aria-label")).toContain("Metformin");
  });

  it("names each lane in the legend, since the strip's marks are silent inside role=img", () => {
    showDetail("blood_glucose");
    expect(screen.getByText(/Metformin 500 mg/)).toBeTruthy();
  });

  it("marks a lane approximate when the archive predates the span history", () => {
    // These fixture rows carry no `spans`, so the period is inferred from the single
    // started_on/ended_on pair — which cannot represent a stop-then-restart. The UI has to
    // say so rather than present an inferred band as recorded fact.
    const { container } = showDetail("blood_glucose");
    const strip = container.querySelector("svg[aria-label^='Regimen overlay']");
    expect(strip?.getAttribute("aria-label")).toContain("period approximate");
  });

  it("SHOWS a 'Keep private' medication — a copy of record must not quietly omit one", () => {
    // Deliberately the opposite of the live app's default, and the same stance Regimen.tsx
    // already takes: an archive that dropped someone's contraception would be lying about
    // their regimen. Only viewer/src/data/report.ts filters.
    const { container } = showDetail("blood_glucose");
    const strip = container.querySelector("svg[aria-label^='Regimen overlay']");
    expect(strip?.getAttribute("aria-label")).toContain("Combined oral contraceptive");
  });

  it("stays accessible with the strip rendered", async () => {
    const { container } = showDetail("blood_glucose");
    await expectNoAxeViolations(container);
  });
});

it("keeps incompatible custom units as accessible independent subseries",()=>{
  deliverSeries([
    reading({metric_type:"other",custom_metric:"Hydration test",unit:"cups",value:2,measured_at:"2026-07-01T09:00:00Z"}),
    reading({metric_type:"other",custom_metric:"Hydration test",unit:"mL",value:500,measured_at:"2026-07-02T09:00:00Z"}),
  ]);
  showDetail("other:Hydration%20test");
  expect(screen.getByRole("button",{name:"cups"})).toBeTruthy();
  expect(screen.getByRole("button",{name:"mL"})).toBeTruthy();
  fireEvent.click(screen.getByRole("button",{name:"cups"}));
  expect(screen.getByText("Hydration test (cups)")).toBeTruthy();
  fireEvent.click(screen.getByRole("button",{name:"mL"}));
  expect(screen.getByText("Hydration test (mL)")).toBeTruthy();
});

it("retains an excluded-only schema4 series with visible review status", () => {
  resetArchive();
  deliverFixtureArchive({}, ["measurements", "measurements_daily"]);
  ingest(["measurements_daily", 0, { rows: [{
    member_id: MAYA, metric_type: "weight", custom_metric: null, unit: "kg", day: "2026-10-16",
    count: 0, n_total: 1, excluded_unconvertible: 1,
    total: null, min: null, max: null, first: null, last: null,
    unavailable_reason: "no_convertible_values",
  }] }]);
  showMember(MAYA);
  renderSection(<MeasurementsIndex />, { route: "/measurements" });
  expect(screen.getByRole("link", { name: /Weight.*Unavailable/ })).toBeTruthy();
  expect(screen.getByText(/Unit needs review — excluded from calculations/)).toBeTruthy();
});


describe("exact account days while raw shards arrive", () => {
  function deliverBoundaryBuckets(): Reading[] {
    resetArchive();
    zone = "Asia/Kathmandu"; setUserTimeZone(zone);
    const boot = fixtureBoot();
    const start = Date.parse("2026-10-15T18:15:00Z");
    const rows = [reading({ metric_type: "heart_rate", unit: "bpm", measured_at: "2026-10-15T18:14:59.999999Z", value: 999 }),
      ...Array.from({ length: 1198 }, (_, i) => reading({ metric_type: "heart_rate", unit: "bpm", measured_at: new Date(start + i * 60_000).toISOString(), value: 60 + i % 2 })),
      reading({ metric_type: "heart_rate", unit: "bpm", measured_at: "2026-10-16T18:14:59.999999Z", value: 62 }),
      reading({ metric_type: "heart_rate", unit: "bpm", measured_at: "2026-10-16T18:15:00Z", value: 400 })];
    const daily = [15, 16].map(day => {
      const onDay = rows.filter(row => row.measured_at.slice(0, 10) === `2026-10-${day}`);
      return { member_id: MAYA, metric_type: "heart_rate" as const, custom_metric: null, unit: "bpm", day: `2026-10-${day}`,
        count: onDay.length, total: onDay.reduce((sum, row) => sum + row.value, 0), min: Math.min(...onDay.map(row => row.value)), max: Math.max(...onDay.map(row => row.value)), first: onDay[0].value, last: onDay[onDay.length - 1].value };
    });
    ingest(["boot", 0, { ...boot, datasets: boot.datasets.map(entry => entry.key === "measurements" ? {
      ...entry, rows: rows.length, files: ["measurements-000.js", "measurements-001.js"],
      spans: [{ file: "measurements-000.js", start: rows[0].measured_at, end: rows[599].measured_at },
        { file: "measurements-001.js", start: rows[600].measured_at, end: rows[rows.length - 1].measured_at }],
    } : entry) }]);
    for (const [key, values] of Object.entries(FIXTURES)) {
      if (key !== "measurements" && key !== "measurements_daily" && values.length) ingest([key, 0, { rows: values }]);
    }
    ingest(["measurements_daily", 0, { rows: daily }]);
    return rows.map(canonicalFixtureMeasurement);
  }

  it("never flashes partial buckets or partial raw points, then excludes the next midnight", () => {
    const rows = deliverBoundaryBuckets();
    const { container } = showDetail("heart_rate");
    expect(screen.queryByText("daily range (min–max)")).toBeNull();
    expect(screen.queryByRole("img", { name: /^Heart rate over time/ })).toBeNull();
    expect(screen.getByText("Loading readings…")).toBeTruthy();
    expect(requested("measurements")).toBe(true);
    fireEvent.click(screen.getByRole("tab", { name: "Custom" }));
    fireEvent.change(screen.getByLabelText("From date"), { target: { value: "2026-10-16" } });
    fireEvent.change(screen.getByLabelText("To date"), { target: { value: "2026-10-16" } });
    act(() => ingest(["measurements", 0, { rows: rows.slice(0, 600) }]));
    expect(screen.queryByRole("img", { name: /^Heart rate over time/ })).toBeNull();
    expect(screen.getByText("Loading readings…")).toBeTruthy();
    act(() => ingest(["measurements", 1, { rows: rows.slice(600) }]));
    const chart = screen.getByRole("img", { name: /^Heart rate over time\. 1199 points,/ });
    expect(chart.getAttribute("aria-label")).not.toMatch(/999|400/);
    expect(legendCount(container)).toBe("n = 1199");
    expect(screen.queryByText("daily range (min–max)")).toBeNull();
    expect(screen.queryByText("999")).toBeNull();
    expect(screen.queryByText("400")).toBeNull();
  });

  it("never seeds a custom range that ends before the last reading while readings load", () => {
    deliverBoundaryBuckets();
    showDetail("heart_rate");
    expect(screen.getByText("Loading readings…")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Custom" }));
    // The last reading, 18:15 UTC on the 16th, is already the 17th in the account's zone.
    expect((screen.getByLabelText("To date") as HTMLInputElement).value).toBe("2026-10-17");
  });

  it("loads a newly selected range after an earlier raw load finishes", () => {
    const rows = deliverBoundaryBuckets();
    const old = canonicalFixtureMeasurement(reading({ metric_type: "heart_rate", unit: "bpm", measured_at: "2026-09-15T12:00:00Z", value: 70 }));
    const boot = fixtureBoot();
    ingest(["boot", 0, { ...boot, datasets: boot.datasets.map(entry => entry.key === "measurements" ? {
      ...entry, rows: rows.length + 1, files: ["measurements-000.js", "measurements-001.js", "measurements-002.js"],
      spans: [{ file: "measurements-000.js", start: old.measured_at, end: old.measured_at },
        { file: "measurements-001.js", start: rows[0].measured_at, end: rows[599].measured_at },
        { file: "measurements-002.js", start: rows[600].measured_at, end: rows[rows.length - 1].measured_at }],
    } : entry) }]);
    ingest(["measurements_daily", 1, { rows: [{ member_id: MAYA, metric_type: "heart_rate", custom_metric: null, unit: "bpm", day: "2026-09-15", count: 1, total: 70, min: 70, max: 70, first: 70, last: 70 }] }]);
    showDetail("heart_rate");
    expect(document.head.querySelector("script[src$='measurements-000.js']")).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "Custom" }));
    fireEvent.change(screen.getByLabelText("From date"), { target: { value: "2026-09-15" } });
    fireEvent.change(screen.getByLabelText("To date"), { target: { value: "2026-09-15" } });
    act(() => {
      ingest(["measurements", 1, { rows: rows.slice(0, 600) }]);
      ingest(["measurements", 2, { rows: rows.slice(600) }]);
    });
    expect(document.head.querySelector("script[src$='measurements-000.js']")).not.toBeNull();
    expect(screen.getByText("Loading readings…")).toBeTruthy();
    act(() => ingest(["measurements", 0, { rows: [old] }]));
    expect(screen.getByRole("img", { name: /^Heart rate over time\. 1 point,/ })).toBeTruthy();
  });

  it("reports a failed raw boundary shard without exposing partial readings or buckets", () => {
    const rows = deliverBoundaryBuckets();
    showDetail("heart_rate");
    act(() => ingest(["measurements", 0, { rows: rows.slice(0, 600) }]));
    act(() => document.head.querySelector("script[src$='measurements-001.js']")!.dispatchEvent(new Event("error")));
    expect(screen.getByText("Couldn’t load readings")).toBeTruthy();
    expect(screen.queryByRole("img", { name: /^Heart rate over time/ })).toBeNull();
    expect(screen.queryByText("daily range (min–max)")).toBeNull();
    expect(screen.queryByText("No readings in this range.")).toBeNull();
  });
});


it("groups cumulative readings by the selected account day across UTC midnight", () => {
  zone = "Asia/Kathmandu"; setUserTimeZone(zone);
  deliverSeries([
    reading({ metric_type: "steps", unit: "steps", measured_at: "2026-10-15T19:00:00Z", value: 10 }),
    reading({ metric_type: "steps", unit: "steps", measured_at: "2026-10-16T17:00:00Z", value: 20 }),
    reading({ metric_type: "steps", unit: "steps", measured_at: "2026-10-16T18:15:00Z", value: 999 }),
  ]);
  const { container } = showDetail("steps");
  fireEvent.click(screen.getByRole("tab", { name: "Custom" }));
  fireEvent.change(screen.getByLabelText("From date"), { target: { value: "2026-10-16" } });
  fireEvent.change(screen.getByLabelText("To date"), { target: { value: "2026-10-16" } });
  const chart = screen.getByRole("img", { name: /^Steps over time\. 1 point,/ });
  expect([...chart.querySelectorAll("title")].some(title => title.textContent?.startsWith("30 steps ·"))).toBe(true);
  expect(legendCount(container)).toBe("n = 1");
});


it("keeps editable dates visible and suspends readings while a custom date is blank", () => {
  showDetail("weight");
  fireEvent.click(screen.getByRole("tab", { name: "Custom" }));
  fireEvent.change(screen.getByLabelText("From date"), { target: { value: "" } });
  expect(screen.getByText("Choose valid measurement dates")).toBeTruthy();
  expect(screen.getByLabelText("From date")).toBeTruthy();
  expect(screen.getByLabelText("To date")).toBeTruthy();
  expect(screen.queryByRole("img", { name: /^Weight over time/ })).toBeNull();
  fireEvent.change(screen.getByLabelText("From date"), { target: { value: "2026-07-01" } });
  fireEvent.change(screen.getByLabelText("To date"), { target: { value: "2026-07-20" } });
  expect(screen.getByRole("img", { name: /^Weight over time\. 20 points,/ })).toBeTruthy();
});

// The exporter's resolved `app` policy supplies the band and the complete
// summary; the viewer never resolves a target itself and never summarises a partial window.
describe("the exported resolved policy", () => {
  function weightPolicy(memberId: string, low = 60, high = 70) {
    const base = clinicalAppPolicy();
    const states = { low: "available", high: "available", target: "absent", value2_low: "absent", value2_high: "absent" } as const;
    const policy = { ...base, consensus_bands: {}, prompts: [], suppressed: [], resolved_range: {
      ...base.resolved_range, unit: "kg", low, high, label: "Personal target", states,
      sources: { low: "personal", high: "personal", target: "none", value2_low: "none", value2_high: "none" } } };
    return { measurement_policy_version: 1, resolved_measurement_ranges: { policy_version: 1, generated_at: "2026-07-21T09:15:00Z",
      app: [{ member_id: memberId, metric_type: "weight", custom_metric: null, unit: "kg", policy }], report: [] } };
  }

  it("summarises the whole window against the person's exported target", async () => {
    deliverFixtureArchive(weightPolicy(MAYA));
    showMember(MAYA);
    showDetail("weight");
    expect(await screen.findByText("20 readings")).toBeTruthy();
    expect(screen.getAllByText(/your range 60–70 kg/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Summary unavailable — offline measurement policy/)).toBeNull();
  });

  it("waits for every shard of the window, then summarises it", async () => {
    // Two shard parts: part 0 holds every reading but Maya's newest weight; part 1 holds that
    // last reading and an excluded one. Part 0 alone must not be summarised as the window.
    const all = FIXTURES.measurements.map(canonicalFixtureMeasurement);
    const isMayaWeight = (m: Reading) => m.member_id === MAYA && m.metric_type === "weight";
    const last = all.filter(isMayaWeight).sort((a, b) => a.measured_at.localeCompare(b.measured_at)).pop()!;
    const excluded = { ...last, id: "weight-unit-review", measured_at: "2026-07-20T08:00:00+00:00",
      canonical_status: "unconvertible" as const, canonical_value: null, canonical_unit: null };
    resetArchive();
    const boot = fixtureBoot(weightPolicy(MAYA));
    ingest(["boot", 0, { ...boot, datasets: boot.datasets.map((d) => d.key === "measurements"
      ? { ...d, rows: all.length + 1, files: ["measurements-000.js", "measurements-001.js"] } : d) }]);
    for (const [key, rows] of Object.entries(FIXTURES)) {
      if (key !== "measurements" && rows.length) ingest([key, 0, { rows }]);
    }
    act(() => ingest(["measurements", 0, { rows: all.filter((m) => m.id !== last.id) }]));
    showMember(MAYA);
    showDetail("weight");
    expect(screen.getByText("Loading the complete measurement window…")).toBeTruthy();
    expect(screen.queryByText("20 readings")).toBeNull();
    act(() => ingest(["measurements", 1, { rows: [last, excluded] }]));
    expect(await screen.findByText("20 readings")).toBeTruthy();
    expect(screen.getAllByText(/your range 60–70 kg/).length).toBeGreaterThan(0);
  });

  it("has no band or summary for another person's policy", () => {
    deliverFixtureArchive(weightPolicy(THEO));
    showMember(MAYA);
    showDetail("weight");
    expect(screen.getByText(/Summary unavailable — offline measurement policy/)).toBeTruthy();
  });
});

describe("a child's BMI", () => {
  // Theo was born 2019-06-01, so he is 7 when the archive was written (2026-07-21).
  const NOTE = "Adult BMI bands don't apply under 18 — see Growth for centiles";
  function deliverTheoBmi(flags?: Record<string, boolean>): void {
    resetArchive();
    const base = clinicalAppPolicy();
    const states = { low: "absent", high: "absent", target: "absent", value2_low: "absent", value2_high: "absent" } as const;
    const policy = { ...base, consensus_bands: {}, prompts: [], suppressed: [], resolved_range: {
      ...base.resolved_range, unit: "kg/m²", low: null, high: null, states,
      sources: { low: "none", high: "none", target: "none", value2_low: "none", value2_high: "none" } } };
    const ctx = fixtureBoot().viewer_context ?? null;
    deliverFixtureArchive({
      measurement_policy_version: 1,
      resolved_measurement_ranges: { policy_version: 1, generated_at: "2026-07-21T09:15:00Z",
        app: [{ member_id: THEO, metric_type: "bmi", custom_metric: null, unit: "kg/m²", policy }], report: [] },
      ...(flags && ctx ? { viewer_context: { ...ctx, flags: { ...ctx.flags, ...flags } } } : {}),
    } as Parameters<typeof deliverFixtureArchive>[0]);
    deliverSeries([15.8, 16.0, 16.1, 15.9, 16.0, 16.0].map((value, i) => reading({
      member_id: THEO, metric_type: "bmi", unit: "kg/m²", value,
      measured_at: `2026-07-${String(10 + i).padStart(2, "0")}T08:00:00.000Z`,
    })));
  }

  it("shows the Growth note, linked to the archive's Growth section, instead of an adult category", async () => {
    deliverTheoBmi();
    showMember(THEO);
    showDetail("bmi");
    const link = await screen.findByRole("link", { name: NOTE });
    expect(link.getAttribute("href")).toBe("/growth");
    expect(screen.queryByText("Underweight")).toBeNull();
    expect(screen.queryByText("Category")).toBeNull();
  });

  it("keeps the note as plain text when the exporter had Growth switched off", async () => {
    deliverTheoBmi({ growth: false });
    showMember(THEO);
    showDetail("bmi");
    expect(await screen.findByText(NOTE)).toBeTruthy();
    expect(screen.queryByRole("link", { name: NOTE })).toBeNull();
    expect(screen.queryByText("Underweight")).toBeNull();
  });
});

describe("the glucose view", () => {
  const showGlucose = () => {
    showMember(MAYA);
    return showDetail("blood_glucose");
  };

  it("shows time in range, the A1c estimate and the daily pattern, as the app does", async () => {
    deliverFixtureArchive(clinicalPolicyMetadata(MAYA));
    const { container } = showGlucose();
    expect(await screen.findByRole("heading", { name: "Glucose analytics" })).toBeTruthy();
    expect(screen.getByText(/in target/).textContent).toBe("100% in target");
    expect(screen.getByText("est. A1c")).toBeTruthy();
    // Readings at 06:30 and 20:45 only, so the pattern is two half-hour slots.
    const pattern = screen.getByRole("img", { name: /^Daily pattern: every day in this window/ });
    expect(pattern.textContent).toContain("Time of day");
    expect(pattern.textContent).toContain("Glucose (mmol/L)");
    // The generic panel's figures are not repeated beside it.
    expect(screen.queryByText("Distribution & patterns")).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("keeps an urgent latest reading on the page", async () => {
    deliverFixtureArchive(clinicalPolicyMetadata(MAYA));
    deliverSeries([canonicalFixtureMeasurement(
      reading({ metric_type: "blood_glucose", unit: "mmol/L", measured_at: "2026-07-20T21:30:00+00:00", value: 2.4 }))]);
    showGlucose();
    expect((await screen.findByText(/^Latest .*2\.4 mmol\/L$/)).className).toContain("text-ochre");
  });

  it("leaves every other metric on the generic panel", () => {
    showMember(MAYA);
    showDetail("weight");
    expect(screen.queryByRole("heading", { name: "Glucose analytics" })).toBeNull();
  });
});

it("starts a custom range at the archive's last reading, not at today", () => {
  // The fixtures end on 2026-07-20; the reader opens them 60 days later.
  vi.useFakeTimers({ now: new Date("2026-09-18T12:00:00Z"), toFake: ["Date"] });
  try {
    showMember(MAYA);
    showDetail("weight");
    fireEvent.click(screen.getByRole("tab", { name: "Custom" }));
    expect((screen.getByLabelText("From date") as HTMLInputElement).value).toBe("2026-07-06");
    expect((screen.getByLabelText("To date") as HTMLInputElement).value).toBe("2026-07-20");
    expect(screen.getByRole("img", { name: /^Weight over time\. \d+ points,/ })).toBeTruthy();
  } finally {
    vi.useRealTimers();
  }
});
