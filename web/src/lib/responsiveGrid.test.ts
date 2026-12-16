import { readFileSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

/**
 * Phone-width guards: `document.documentElement.scrollWidth` must not
 * exceed the viewport at 320px. jsdom has no layout engine, so these check the source for the
 * two patterns that caused the overflow on real pages.
 *
 * 1. Card grids written as `repeat(auto-fit, minmax(320px, 1fr))`. At 320px the page content
 *    box is 288px (16px gutters), and a card's inner box is about 250px. A bare minimum wider
 *    than that makes a single track overflow the screen. `minmax(min(100%, 320px), 1fr)` caps
 *    the minimum at the container's width and is identical whenever the container is wider
 *    (every desktop layout). FamilyHistoryPage uses this fix.
 * 2. The calendar's agenda column (SchedulePage). Grid items default to `min-width: auto`, so
 *    the agenda's one-line truncated subtitles set the width of the phone layout's single
 *    column. The month grid was then stretched to 7 x 100px (a 457-718px document at 320-390px).
 * 3. Rows that put text beside a control and never wrap: the Settings Row (the 224px Timezone
 *    picker, 377px at 320-360px) and the ConnectionCard header (a nowrap Disconnect button,
 *    356px at 320px). These now wrap; the guards below fail if the wrap class is removed.
 *
 * Tests and stories are not scanned: they describe layouts, they don't render the app's.
 */
const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "..");

const isSourceFile = (name: string) =>
  /\.(ts|tsx)$/.test(name) && !/\.(test|stories)\.tsx?$/.test(name);

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...sourceFiles(full));
    else if (isSourceFile(entry.name)) out.push(full);
  }
  return out;
}

/** The smallest bare minimum this guard rejects. A card's inner box at 320px is about 250px. */
const MIN_FLAGGED_PX = 260;

// `repeat(auto-fit|auto-fill, minmax(<N>px|<N>rem, …` where the minimum is a bare length (not
// `min(100%, …)`). Tailwind arbitrary values write spaces as `_`.
const BARE_MINIMUM =
  /repeat\([\s_]*auto-(?:fit|fill)[\s_]*,[\s_]*minmax\([\s_]*(\d+(?:\.\d+)?)(px|rem)\b/g;

/** `path:line  snippet` for every auto-fit/auto-fill grid whose bare minimum is >= the floor. */
function bareMinimumGrids(files: string[]): string[] {
  const hits: string[] = [];
  for (const file of files) {
    const text = readFileSync(file, "utf8");
    for (const m of text.matchAll(BARE_MINIMUM)) {
      const px = Number(m[1]) * (m[2] === "rem" ? 16 : 1);
      if (px < MIN_FLAGGED_PX) continue;
      const line = text.slice(0, m.index).split("\n").length;
      hits.push(`${file.slice(SRC.length + 1)}:${line}  ${m[0]}`);
    }
  }
  return hits;
}

describe("responsive grids fit a 320px screen", () => {
  // The samples leave off Tailwind's arbitrary-property wrapper (the square brackets around
  // grid-template-columns and its value) on purpose: web and the offline viewer scan every file
  // under web/src for class names, tests and comments included, so a full class here would ship
  // as CSS.
  it("the pattern check catches bare minimums and ignores ones capped at 100%", () => {
    const flagged = (s: string) => [...s.matchAll(BARE_MINIMUM)].map((m) => m[0]);
    expect(flagged("repeat(auto-fit,minmax(320px,1fr))")).toHaveLength(1);
    expect(flagged("repeat(auto-fill,_minmax(20rem,_1fr))")).toHaveLength(1);
    expect(flagged("repeat(auto-fit,minmax(min(100%,320px),1fr))")).toEqual([]);
  });

  it("no auto-fit/auto-fill grid has a bare minimum of 260px or more", () => {
    // Fix any hit by wrapping its minimum: minmax(320px,1fr) -> minmax(min(100%,320px),1fr).
    expect(bareMinimumGrids(sourceFiles(SRC))).toEqual([]);
  });
});

describe("the calendar fits a phone screen", () => {
  it("the agenda column next to the month grid can shrink below its one-line subtitles", () => {
    const text = readFileSync(join(SRC, "pages/SchedulePage.tsx"), "utf8");
    const grid = text.indexOf("lg:grid-cols-[1.6fr_1fr]");
    expect(grid, "the calendar + agenda grid moved; update this guard").toBeGreaterThan(-1);
    // The grid's two columns: the month-grid wrapper, then the agenda column (a flex column).
    const columns = [...text.slice(grid).matchAll(/<div className="([^"]*)">/g)].slice(0, 2);
    const [calendar, agenda] = columns.map((m) => m[1].split(/\s+/));
    expect(agenda, "the agenda column moved; update this guard").toContain("flex-col");
    expect(calendar).toContain("min-w-0");
    expect(agenda).toContain("min-w-0");
  });
});

/** The classes of the first `count` className="…" attributes after `anchor` in `file`. */
function classesAfter(file: string, anchor: string, count: number): string[][] {
  const text = readFileSync(join(SRC, file), "utf8");
  const at = text.indexOf(anchor);
  expect(at, `${anchor} moved in ${file}; update this guard`).toBeGreaterThan(-1);
  return [...text.slice(at).matchAll(/className="([^"]*)"/g)]
    .slice(0, count)
    .map((m) => m[1].split(/\s+/));
}

describe("text-and-control rows wrap on a phone", () => {
  it("a Settings row drops its control below the text when they can't share a line", () => {
    // Phone-only (max-sm:) so the rows at 640px and up keep their one-line layout.
    const [row, text] = classesAfter("pages/SettingsPage.tsx", "function Row(", 2);
    expect(row).toContain("max-sm:flex-wrap");
    // Basis 0 lets the text share the control's line whenever its longest word fits.
    expect(text).toContain("max-sm:flex-1");
  });

  it("a connection card's buttons drop below a long family name", () => {
    const [header] = classesAfter("components/ConnectionCard.tsx", "<CardContent", 1);
    expect(header, "the header row moved; update this guard").toContain("justify-between");
    expect(header).toContain("flex-wrap");
  });
});
