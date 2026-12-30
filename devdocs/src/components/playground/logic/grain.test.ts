/**
 * The chart-grain widget against the real code. Every function it shows is imported through the
 * same `@/lib` alias the page uses, a few of web/src/lib/rollup.test.ts's own vectors are re-run
 * here, the widget's cases are run through the real functions, and every number and quoted string
 * the page's prose states is recomputed and looked for in the page. A renamed export, a moved
 * threshold or a reworded note fails the docs tests, not only the web tests.
 */
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { beforeAll, describe, expect, it } from "vitest";
import {
  BUCKET_MAX_DAYS,
  HOUR_MAX_DAYS,
  RAW_ANALYTICS_DAYS,
  RAW_MAX_DAYS,
  RAW_PROMOTE_MAX_READINGS,
  SPARSE_READINGS,
  canRenderBuckets,
  fallbackIsRecoverable,
  fallbackNote,
  fallbackReason,
  grainAdjective,
  grainForRange,
  grainForSpan,
  grainLabel,
  grainNoun,
  shouldPromoteToRaw,
  sparseNudge,
} from "@/lib/rollup";
import { TIME_RANGE_PRESETS } from "@/lib/timeRange";
import { GRAIN_CASES } from "./grainCases";
import { LAB_NOW, coverageOf, lastDays, routeChart, type CoverageState, type GrainRoute } from "./grainModel";
import { CHART_GRAIN } from "./grainSources";

const REPO_ROOT = path.resolve(__dirname, "../../../../..");
const PAGE = path.join(REPO_ROOT, "devdocs/docs/playground/logic-lab.mdx");

const route = (r: GrainRoute | string): GrainRoute => {
  if (typeof r === "string") throw new Error(r);
  return r;
};
const complete = { coverage: "complete" as const, fetchFailed: false, mixedUnits: false, total: null };

describe("rollup.ts, through the docs alias (vectors from rollup.test.ts)", () => {
  it("routes a span by the thresholds", () => {
    expect(grainForSpan(RAW_MAX_DAYS)).toBe("raw");
    expect(grainForSpan(RAW_MAX_DAYS + 1)).toBe("hour");
    expect(grainForSpan(HOUR_MAX_DAYS)).toBe("hour");
    expect(grainForSpan(HOUR_MAX_DAYS + 1)).toBe("day");
    expect(grainForSpan(Infinity)).toBe("day");
  });

  it("names each grain", () => {
    expect(grainLabel("day")).toBe("daily mean, shaded daily range");
    expect(grainLabel("hour")).toBe("hourly mean, shaded hourly range");
    expect(grainLabel("raw")).toBe("");
    expect(grainNoun("hour")).toBe("hour");
    expect(grainNoun("day")).toBe("day");
    expect(grainAdjective("raw")).toBe("");
  });

  it("gates buckets on coverage and names the fallback", () => {
    expect(canRenderBuckets(coverageOf("complete"))).toBe(true);
    expect(canRenderBuckets(coverageOf("rebuilding"))).toBe(false);
    expect(canRenderBuckets(coverageOf("not-built"))).toBe(false);
    expect(canRenderBuckets(null)).toBe(false);
    expect(fallbackReason({ coverage: coverageOf("rebuilding"), isError: false, mixedUnits: false })).toBe("rebuilding");
    expect(fallbackReason({ coverage: coverageOf("not-built"), isError: false, mixedUnits: false })).toBe("not-built");
    expect(fallbackReason({ coverage: coverageOf("not-built"), isError: true, mixedUnits: false })).toBe("error");
    expect(fallbackReason({ coverage: coverageOf("complete"), isError: false, mixedUnits: true })).toBe("mixed-units");
    expect(fallbackNote("not-built", RAW_ANALYTICS_DAYS)).not.toMatch(/rebuild/i);
    expect(fallbackNote("rebuilding", RAW_ANALYTICS_DAYS)).toMatch(/^Preparing your full history\./);
    expect(fallbackIsRecoverable("not-built")).toBe(true);
    expect(fallbackIsRecoverable("error")).toBe(true);
    expect(fallbackIsRecoverable("rebuilding")).toBe(false);
    expect(fallbackIsRecoverable("mixed-units")).toBe(false);
  });

  it("promotes a sparse bucketed window and nudges a sparse series", () => {
    expect(shouldPromoteToRaw([{ count: 1 }])).toBe(true);
    expect(shouldPromoteToRaw([{ count: 600 }, { count: 400 }])).toBe(true);
    expect(shouldPromoteToRaw([{ count: 600 }, { count: 401 }])).toBe(false);
    expect(shouldPromoteToRaw([])).toBe(false);
    expect(sparseNudge(null)).toBeNull();
    expect(sparseNudge(1)).toBe("1 reading so far · log another to start a trend");
    expect(sparseNudge(SPARSE_READINGS - 1)).toBe(`${SPARSE_READINGS - 1} readings so far · statistics and patterns appear at ${SPARSE_READINGS}`);
    expect(sparseNudge(SPARSE_READINGS)).toBeNull();
  });
});

describe("the widget's glue (grainModel.ts)", () => {
  it("decides 'usable' exactly as useMeasurementSeries spells it out", () => {
    const states: CoverageState[] = ["complete", "rebuilding", "not-built"];
    for (const coverage of states) {
      for (const fetchFailed of [false, true]) {
        for (const mixedUnits of [false, true]) {
          const r = route(routeChart({ sel: { preset: "1y" }, coverage, fetchFailed, mixedUnits, readings: 5000, total: null }));
          const hookUsable = !fetchFailed && canRenderBuckets(fetchFailed ? null : coverageOf(coverage)) && !mixedUnits;
          expect(r.usable, `${coverage} ${fetchFailed} ${mixedUnits}`).toBe(hookUsable);
          expect(r.grain).toBe(hookUsable ? "day" : "raw");
        }
      }
    }
  });

  it("routes the app's presets as grainForRange does (rollup.test.ts vectors)", () => {
    const expected: Record<string, string> = { "7d": "raw", "14d": "raw", "30d": "hour", "90d": "hour", "1y": "day", all: "day" };
    for (const p of TIME_RANGE_PRESETS) {
      const r = route(routeChart({ ...complete, sel: { preset: p.key }, readings: 50_000 }));
      expect(r.asked, p.key).toBe(expected[p.key]);
      // grainForRange measures elapsed time, routeChart calendar days: both must agree at every preset.
      expect(r.asked, p.key).toBe(grainForRange({ preset: p.key }, LAB_NOW));
      if (p.days != null) expect(r.win.calendarDays, p.key).toBe(p.days);
    }
    expect(route(routeChart({ ...complete, sel: { preset: "all" }, readings: 1 })).spanDays).toBe(Infinity);
  });

  it("builds a typed window of exactly that many days, and reports a window it cannot build", () => {
    expect(route(routeChart({ ...complete, sel: lastDays(RAW_MAX_DAYS + 1), readings: 0 })).win.calendarDays).toBe(RAW_MAX_DAYS + 1);
    expect(route(routeChart({ ...complete, sel: lastDays(RAW_MAX_DAYS + 1), readings: 0 })).asked).toBe("hour");
    expect(typeof routeChart({ ...complete, sel: lastDays(10_000_000), readings: 0 })).toBe("string");
  });

  it("clamps the bucket fetch and the raw fallback with the real clamp", () => {
    const all = route(routeChart({ ...complete, coverage: "not-built", sel: { preset: "all" }, readings: 1 }));
    expect(all.bucketWindow?.calendarDays).toBe(BUCKET_MAX_DAYS);
    expect(all.fallbackWindow?.calendarDays).toBe(RAW_ANALYTICS_DAYS);
    expect(all.note).toBe(fallbackNote("not-built", RAW_ANALYTICS_DAYS));
  });

  it("runs every pinned case to the result it is there to show", () => {
    expect(GRAIN_CASES.length).toBeGreaterThan(0);
    for (const c of GRAIN_CASES) {
      const r = route(routeChart(c.inputs));
      expect({ grain: r.grain, reason: r.reason, promoted: r.promoted }, c.label).toEqual(c.shows);
    }
    // The opening case is the regression the promotion rule fixed.
    const first = route(routeChart(GRAIN_CASES[0].inputs));
    expect(first.asked).toBe("hour");
    expect(first.promoted).toBe(true);
    // The boundary case sits one reading past the promotion limit.
    expect(GRAIN_CASES.some((c) => c.inputs.readings === RAW_PROMOTE_MAX_READINGS + 1)).toBe(true);
  });

  it("links only to files that exist", () => {
    for (const p of Object.values(CHART_GRAIN).flat()) expect(existsSync(path.join(REPO_ROOT, p)), p).toBe(true);
  });
});

/** The page's "## Chart grain" section, as written. */
function section(heading: string): string {
  const text = readFileSync(PAGE, "utf8");
  const start = text.indexOf(`\n## ${heading}\n`);
  if (start === -1) throw new Error(`logic-lab.mdx has no "## ${heading}" section`);
  const end = text.indexOf("\n## ", start + 4);
  return text.slice(start, end === -1 ? undefined : end);
}
/** Prose with inline code, link targets and JSX removed: what a reader reads as plain text. */
const proseOf = (s: string) => s.replace(/`[^`]*`/g, "").replace(/\]\([^)]*\)/g, "]").replace(/<[^>]+>/g, "");
const numbersIn = (s: string) => s.match(/\d[\d/:.,]*\d|\d/g) ?? [];

describe("the page's prose about chart grain", () => {
  let prose = "";
  beforeAll(() => {
    prose = section("Chart grain");
  });
  const opening = route(routeChart(GRAIN_CASES[0].inputs));
  // Every value the prose states, computed by the code that produces it.
  const pinned = [`${opening.win.calendarDays}-day`, grainLabel("hour"), sparseNudge(1) ?? "(no nudge)"];

  it("states only what the code returns", () => {
    for (const p of pinned) expect(prose, p).toContain(p);
  });

  it("names the constants instead of repeating their values", () => {
    for (const name of ["RAW_MAX_DAYS", "HOUR_MAX_DAYS", "RAW_ANALYTICS_DAYS", "RAW_PROMOTE_MAX_READINGS", "SPARSE_READINGS"]) {
      expect(prose, name).toContain(`\`${name}\``);
    }
  });

  it("has no number that is not pinned above", () => {
    const allowed = new Set(pinned.flatMap(numbersIn));
    for (const n of numbersIn(proseOf(prose))) expect(allowed.has(n), `unpinned number "${n}" in the Chart grain prose`).toBe(true);
  });
});
