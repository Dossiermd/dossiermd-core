import { existsSync, readFileSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

/**
 * File-based health-data import has exactly ONE home on web: the /import-data page.
 *
 * It used to have three. `ImportMeasurementsDialog` was mounted by `HealthSourcesCard`, by the
 * /integrations "Import from a file" card, and again by /integrations' LibreView-history button —
 * three surfaces, three copies of the format list, and a format list that drifted 4-vs-7 twice.
 * The canonical-component rule (root CLAUDE.md) says one concept gets one component; here the
 * concept collapsed into a page, so the component is gone rather than consolidated.
 *
 * This is a source-level guard rather than a render test on purpose: the failure it prevents is
 * someone re-introducing a *second* importer surface, which no render test on the one surviving
 * page could ever see.
 */
const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "..");

/**
 * Tests and stories are excluded from the scan, and that exclusion is essential, not tidiness:
 * a test asserting a string is ABSENT necessarily contains that string. This file does (below),
 * and so does `pages/ImportDataPage.test.tsx` (`queryByText("Never synced")`). Scanning them would
 * make every retired-copy guard permanently red. The guard is about SOURCE surfaces — the files a
 * user's browser actually renders.
 */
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

const FILES = sourceFiles(SRC);

/** Repo-relative paths of every web source file mentioning `needle`. */
function filesContaining(needle: string): string[] {
  return FILES.filter((f) => readFileSync(f, "utf8").includes(needle)).map((f) =>
    f.slice(SRC.length + 1),
  );
}

describe("file import has exactly one home on web", () => {
  it("has no ImportMeasurementsDialog anywhere", () => {
    expect(existsSync(join(SRC, "components/ImportMeasurementsDialog.tsx"))).toBe(false);
    expect(filesContaining("ImportMeasurementsDialog")).toEqual([]);
  });

  it("has no HealthSourcesCard anywhere", () => {
    expect(existsSync(join(SRC, "components/HealthSourcesCard.tsx"))).toBe(false);
    expect(filesContaining("HealthSourcesCard")).toEqual([]);
  });
});

describe("retired source-inventory copy stays retired", () => {
  // Both strings lived on HealthSourcesCard, since deleted. "Never synced" (`:97`) was
  // rendered against a FILE import, where it is meaningless — a one-off file has no sync schedule
  // to be late for; provenance is now stamped at commit time so the source carries a real reading
  // count and import date. The "connect the mobile app…" sentence (`:121`) outlived the Android
  // and iOS apps shipping.
  //
  // Both needles are quoted as they appeared on ONE physical source line. That is deliberate:
  // the full sentence "connect the mobile app when it's available" straddled a JSX line wrap
  // (`…when it's` / `available.`), so a needle spanning the wrap would match nothing even while
  // the copy was live — a guard that can never fail ratchets nothing.
  it("has no 'Never synced' badge anywhere", () => {
    expect(filesContaining("Never synced")).toEqual([]);
  });

  it("no longer offers a mobile app that has already shipped", () => {
    expect(filesContaining("connect the mobile app when it's")).toEqual([]);
  });
});
