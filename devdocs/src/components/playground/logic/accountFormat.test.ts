/**
 * The dates-and-times widget against the real code. Every row of the shared fixture
 * tests/fixtures/account_format_v1.json (the one the web, Android, iOS and server suites read) is
 * rendered through the widget's glue and the `@/lib` formatters, the widget's opening values are
 * checked to be fixture rows, and every value the page's prose states is recomputed and looked
 * for in the page. A changed fixture changes the widget; a changed formatter fails here.
 */
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { beforeAll, describe, expect, it } from "vitest";
import { formatDate, formatTime, resolveFormatContext, validZone } from "@/lib/utils";
import { DATE_STYLES, FIXTURE_ZONES, KINDS, PINNED, ROWS, TIME_STYLES, kindOf, preferencesOf, render, renderRow, row, runtimeOf } from "./accountFormatModel";
import { ACCOUNT_FORMAT } from "./accountFormatSources";

const REPO_ROOT = path.resolve(__dirname, "../../../../..");
const PAGE = path.join(REPO_ROOT, "devdocs/docs/playground/logic-lab.mdx");

describe("account formatting, through the docs alias (account_format_v1.json)", () => {
  it("renders every row the widget can render as the fixture expects", () => {
    const rendered = ROWS.filter((r) => kindOf(r) !== null);
    // Only the live-clock `today` row is left out.
    expect(ROWS.length - rendered.length).toBe(ROWS.filter((r) => r.kind === "today").length);
    for (const r of rendered) {
      const context = resolveFormatContext(preferencesOf(r), runtimeOf(r));
      expect([context.dateOrder, context.hourCycle], r.id).toEqual([r.date_order, r.hour_cycle]);
      expect(renderRow(r), r.id).toBe(r.expected);
    }
  });

  it("reads every style the fixture uses, so none is silently dropped to Not set", () => {
    for (const r of ROWS) {
      const p = preferencesOf(r);
      expect(p.date_style ?? null, r.id).toBe(r.preferences.date_style);
      expect(p.time_style ?? null, r.id).toBe(r.preferences.time_style);
    }
    expect(new Set(ROWS.map((r) => r.preferences.date_style).filter(Boolean))).toEqual(new Set(DATE_STYLES));
    expect(new Set(ROWS.map((r) => r.preferences.time_style).filter(Boolean))).toEqual(new Set(TIME_STYLES));
  });

  it("offers the hand-written vectors as pinned cases, each a kind the widget renders", () => {
    expect(PINNED.length).toBeGreaterThan(0);
    for (const id of ["kathmandu", "gb-auto-date", "gb-auto-clock", "invalid-nonleap", "invalid-clock-suffix", "auckland-current-year"]) {
      expect(PINNED.some((r) => r.id === id), id).toBe(true);
    }
    for (const r of PINNED) expect(KINDS).toContain(kindOf(r));
  });

  it("compares zones the fixture pins, all of them real", () => {
    expect(FIXTURE_ZONES.length).toBeGreaterThan(1);
    for (const z of FIXTURE_ZONES) expect(validZone(z), z).toBe(z);
  });

  it("moves an instant with the zone and never a civil date or a wall clock", () => {
    const k = row("kathmandu");
    const prefs = preferencesOf(k);
    const runtime = runtimeOf(k);
    const at = (zone: string) => resolveFormatContext({ ...prefs, timezone: zone }, runtime);
    const instants = new Set(FIXTURE_ZONES.map((z) => render("dateTime", k.value ?? "", at(z), k.now)));
    const dates = new Set(FIXTURE_ZONES.map((z) => render("date", row("gb-auto-date").value ?? "", at(z), k.now)));
    const clocks = new Set(FIXTURE_ZONES.map((z) => render("clock", row("gb-auto-clock").value ?? "", at(z), k.now)));
    expect(instants.size).toBeGreaterThan(1);
    expect(dates.size).toBe(1);
    expect(clocks.size).toBe(1);
  });

  it("links only to files that exist", () => {
    for (const p of Object.values(ACCOUNT_FORMAT).flat()) expect(existsSync(path.join(REPO_ROOT, p)), p).toBe(true);
  });
});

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

describe("the page's prose about dates and times", () => {
  let prose = "";
  beforeAll(() => {
    prose = section("Dates and times");
  });
  const kathmandu = row("kathmandu");
  const nonLeap = row("invalid-nonleap");
  const clock = row("gb-auto-clock");
  const utc = resolveFormatContext({ ...preferencesOf(kathmandu), timezone: "UTC" }, runtimeOf(kathmandu));
  // Every value the prose states, computed by the formatter that produces it.
  const pinned = [
    renderRow(kathmandu) ?? "(none)",
    formatTime(kathmandu.value, utc),
    formatDate(kathmandu.value, { day: "numeric", month: "long", year: "numeric" }, utc),
    renderRow(clock) ?? "(none)",
    renderRow(nonLeap) ?? "(none)",
    renderRow(row("invalid-clock-suffix")) ?? "(none)",
  ];

  it("opens on the row it describes", () => {
    expect(renderRow(kathmandu)).toBe(kathmandu.expected);
    expect(kathmandu.preferences.timezone).toBe("Asia/Kathmandu");
  });

  it("states only what the formatters return", () => {
    for (const p of pinned) expect(prose, p).toContain(p);
    // The refused value is quoted as code, so it is checked against the fixture directly.
    expect(prose).toContain(`\`${nonLeap.value}\``);
  });

  it("has no number that is not pinned above", () => {
    const allowed = new Set(pinned.flatMap(numbersIn));
    for (const n of numbersIn(proseOf(prose))) expect(allowed.has(n), `unpinned number "${n}" in the Dates and times prose`).toBe(true);
  });
});
