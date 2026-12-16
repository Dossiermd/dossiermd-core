/**
 * The guard that makes `coverage.ts` safe to maintain by hand.
 *
 * `coverage.ts` has to stay dependency-free (the Vite config imports it at build time), so
 * it cannot derive itself from the registry — it is copied across by a human. This test is
 * the other half of that bargain: register a section and forget its datasets, its flag or an
 * NA reason, and the suite fails here rather than shipping a `viewer-manifest.json` that
 * lies to the exporter about what the viewer can show.
 *
 * It also enforces TOTAL coverage: every archive dataset
 * has a page, every one of web's nav routes is either fulfilled or explained, and every
 * feature key the app knows is either present or explained. Nothing may be merely absent.
 */
import { describe, expect, it } from "vitest";
import { COVERAGE } from "~/coverage";
import { ARCHIVE_DATASET_KEYS, VIEWER_DATASET_KEYS } from "~/data/contract";
import {
  DATASET_TILES,
  FEATURES_NA,
  NAV_NA,
  SECTIONS,
  sectionForDataset,
  sectionForRoute,
  tileFor,
} from "~/registry";
import { HIDEABLE_FEATURES } from "@/lib/features";
import { NAV_GROUPS, navItemRoutes } from "@/lib/nav";

const sorted = (values: readonly string[]) => [...values].sort();

/** Every route web's nav can take you to, hub children flattened. */
const NAV_ROUTES = [...new Set(NAV_GROUPS.flatMap((g) => g.items.flatMap(navItemRoutes)))];

/** Every feature key the app knows about: its nav flags (hub children included) and its
 *  user-hideable registry. */
const APP_FLAG_KEYS = [
  ...new Set([
    ...NAV_GROUPS.flatMap((g) =>
      g.items.flatMap((item) => [
        ...(item.flag ? [item.flag] : []),
        ...(item.hub ?? []).map((child) => child.flag),
      ]),
    ),
    ...HIDEABLE_FEATURES.map((f) => f.key),
  ]),
];

describe("the section registry", () => {
  it("has a unique id, path and label per section", () => {
    expect(sorted(SECTIONS.map((s) => s.id))).toEqual(sorted([...new Set(SECTIONS.map((s) => s.id))]));
    expect(sorted(SECTIONS.map((s) => s.path))).toEqual(
      sorted([...new Set(SECTIONS.map((s) => s.path))]),
    );
    for (const section of SECTIONS) {
      expect(section.path.startsWith("/")).toBe(true);
      expect(section.label.trim()).not.toBe("");
      // Every section names what it renders. `about` is the one page whose subject is the
      // ARCHIVE itself (the boot manifest) rather than a dataset — declared, not forgotten.
      if (section.id === "about") expect(section.datasets).toEqual([]);
      else expect(section.datasets.length).toBeGreaterThan(0);
    }
  });

  it("registers exactly one index route", () => {
    expect(SECTIONS.filter((s) => s.path === "/")).toHaveLength(1);
  });

  it("maps a nav route to its section", () => {
    expect(sectionForRoute("/")?.id).toBe("overview");
    expect(sectionForRoute("/measurements")?.id).toBe("measurements");
    // A section whose own address differs from the app's nav route is found by that route.
    expect(sectionForRoute("/reports")?.id).toBe("report");
    // A route this viewer will never have stays unfulfilled.
    expect(sectionForRoute("/assistant")).toBeUndefined();
  });

  it("maps a dataset to the section that renders it", () => {
    expect(sectionForDataset("members")?.id).toBe("overview");
    expect(sectionForDataset("lab_panels")?.id).toBe("people");
    expect(sectionForDataset("journal_entries")?.id).toBe("journal");
    expect(sectionForDataset("not_a_dataset")).toBeUndefined();
  });
});

describe("Overview's count tiles", () => {
  // The manifest counts one entry per archive dataset, plus the photos it wrote.
  const counted = [...ARCHIVE_DATASET_KEYS, "photos"];

  it("labels every resource the manifest counts", () => {
    expect(sorted(Object.keys(DATASET_TILES))).toEqual(sorted(counted));
    for (const [key, tile] of Object.entries(DATASET_TILES)) {
      expect(tile.label.trim(), key).not.toBe("");
    }
  });

  it("sends every tile to a section that exists and has a fixed address", () => {
    for (const [key, tile] of Object.entries(DATASET_TILES)) {
      const section = SECTIONS.find((s) => s.id === tile.section);
      expect(section, `${key} names an unknown section`).toBeDefined();
      // A parameterised route has no address of its own to link to.
      expect(section?.path.includes(":"), key).toBe(false);
    }
  });

  it("falls back rather than dropping a tile the map doesn't name", () => {
    // `tileFor` is what Overview calls; an unmapped key must still render a label.
    expect(tileFor("photos", SECTIONS).section?.id).toBe("people");
    expect(tileFor("something_new", SECTIONS)).toEqual({ label: "something_new", section: undefined });
  });
});

describe("coverage.ts mirrors the registry", () => {
  const rendered = [...new Set(SECTIONS.flatMap((s) => s.datasets as string[]))];

  it("lists every archive dataset a section renders, and nothing else", () => {
    const archive = rendered.filter((key) => (ARCHIVE_DATASET_KEYS as readonly string[]).includes(key));
    expect(sorted(COVERAGE.datasets)).toEqual(sorted(archive));
  });

  it("lists every viewer-derived dataset a section renders, and nothing else", () => {
    const derived = rendered.filter((key) => (VIEWER_DATASET_KEYS as readonly string[]).includes(key));
    expect(sorted(COVERAGE.viewer_data_keys)).toEqual(sorted(derived));
  });

  it("never both renders and excludes a dataset", () => {
    for (const key of Object.keys(COVERAGE.datasets_excluded)) {
      expect(COVERAGE.datasets).not.toContain(key);
    }
  });

  it("names every section flag as a feature", () => {
    for (const section of SECTIONS) {
      if (section.flag) expect(COVERAGE.features).toContain(section.flag);
    }
  });

  it("carries a real reason for every not-applicable nav route", () => {
    for (const [route, reason] of Object.entries(NAV_NA)) {
      expect(route.startsWith("/")).toBe(true);
      expect(reason.trim().length).toBeGreaterThan(0);
      // An NA route is a claim that the viewer will never have this page.
      expect(sectionForRoute(route)).toBeUndefined();
      // …and a claim about a route the app actually has.
      expect(NAV_ROUTES).toContain(route);
    }
  });

  it("mirrors every flagged NA route and app-only feature into features_na", () => {
    const flagFor = new Map<string, string>();
    for (const group of NAV_GROUPS) {
      for (const item of group.items) if (item.flag) flagFor.set(item.to, item.flag);
    }
    const expected: Record<string, string> = {};
    for (const [route, reason] of Object.entries(NAV_NA)) {
      const flag = flagFor.get(route);
      if (flag) expected[flag] = reason;
    }
    expect(COVERAGE.features_na).toEqual({ ...expected, ...FEATURES_NA });
  });
});

/**
 * The completeness gate. Anything the app has that this build neither renders nor explains is
 * a silent omission — the exporter would tell the user nothing about it, and the reader would
 * simply never find their data.
 */
describe("nothing is left unclassified", () => {
  it("renders every dataset an archive carries", () => {
    expect(sorted(COVERAGE.datasets)).toEqual(sorted(ARCHIVE_DATASET_KEYS));
    expect(COVERAGE.datasets_excluded).toEqual({});
  });

  it("classifies every one of the app's nav routes", () => {
    const unclassified = NAV_ROUTES.filter(
      (route) => !sectionForRoute(route) && !(route in NAV_NA),
    );
    expect(unclassified).toEqual([]);
  });

  it("classifies every feature key the app knows", () => {
    const unclassified = APP_FLAG_KEYS.filter(
      (key) => !COVERAGE.features.includes(key) && !(key in COVERAGE.features_na),
    );
    expect(unclassified).toEqual([]);
  });

  it("never both offers and excuses a feature", () => {
    for (const key of Object.keys(COVERAGE.features_na)) {
      expect(COVERAGE.features).not.toContain(key);
    }
  });
});
