/**
 * The web app's feature registries vs. the offline archive viewer — **Gate C**.
 *
 * Every archive a user exports ships the offline viewer (`viewer/`, built into the committed
 * `app/export/viewer_assets/`). That build stamps `viewer-manifest.json` with the feature keys
 * it renders (`features`) and the ones it deliberately cannot (`features_na`, each with the
 * sentence the reader is shown). This test is what stops THIS app growing a page the viewer
 * has never heard of: add a nav item or a hideable feature here and forget the viewer, and the
 * archive silently omits that data with no explanation anywhere.
 *
 * It runs inside web's blocking `npm run test:coverage` job, so the check rides every PR that
 * touches the SPA — the viewer's own `src/registry.test.ts` only runs in the viewer CI job.
 *
 * **This reads the COMMITTED manifest, and is only sound because CI rebuilds it.** Gate B is
 * the `.github/workflows/viewer-gate.yml` step *"Committed viewer dist is fresh
 * (rebuild-and-diff)"*: it rebuilds the viewer and fails if `app/export/viewer_assets/` moves.
 * Without that step a stale manifest would answer for a bundle that says something else — do
 * not delete it believing this file covers it. Gate A (`tests/test_viewer_assets.py`) holds the
 * same manifest against the BACKEND's archived datasets + `KNOWN_FLAGS`.
 */
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { HIDEABLE_FEATURES } from "./features";
import { NAV_GROUPS } from "./nav";

// Resolved from this file, not from `process.cwd()`, so it holds wherever vitest is invoked
// from. NB `new URL(…, import.meta.url)` cannot be used: Vite rewrites that pattern into an
// asset URL (`http://localhost/@fs/…`), which is not a readable path.
const MANIFEST_PATH = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../../../app/export/viewer_assets/viewer-manifest.json",
);

const manifest = JSON.parse(readFileSync(MANIFEST_PATH, "utf8")) as {
  features: string[];
  features_na: Record<string, string>;
};

/** What the committed viewer build has an opinion about: rendered, or explained away. */
const CLASSIFIED = [...manifest.features, ...Object.keys(manifest.features_na)];

/** Every feature key this app knows: nav flags (hub children included) + the user-hideable
 *  registry. A key with no flag (Me, People, Measurements, Calendar, Settings, …) is core and
 *  appears in neither — the viewer renders those unconditionally. */
const APP_FLAGS = [
  ...new Set([
    ...NAV_GROUPS.flatMap((group) =>
      group.items.flatMap((item) => [
        ...(item.flag ? [item.flag] : []),
        ...(item.hub ?? []).map((child) => child.flag),
      ]),
    ),
    ...HIDEABLE_FEATURES.map((feature) => feature.key),
  ]),
];

/**
 * Keys the viewer legitimately adds that this app has no flag for — its own shell capabilities
 * and one operator-flag-only surface. Anything NOT here has to be a web feature key, or the
 * manifest is describing a page this app doesn't have.
 */
const VIEWER_ONLY_FEATURES: Record<string, string> = {
  overview: "the viewer's landing page (this app's dashboard is core, so it carries no flag)",
  member_scope: "the viewer's whose-data-am-I-looking-at picker — a shell control, not a page",
  search: "the viewer's local search over the archive (web's search is core, no flag)",
  family_tree: "the relationships graph the viewer draws (web renders it inside flagged pages)",
  voice: "an operator-flagged header assist here, deliberately not a nav item nor hideable",
};

const fixHere = (keys: string[]) =>
  `Give ${keys.join(", ")} a section flag (or a NAV_NA / FEATURES_NA reason) in ` +
  "viewer/src/registry.tsx + viewer/src/coverage.ts, then run `npm run build:viewer` and " +
  "commit app/export/viewer_assets/.";

describe("the offline archive viewer knows every feature this app has", () => {
  it("classifies every nav flag and hideable feature", () => {
    const unclassified = APP_FLAGS.filter((key) => !CLASSIFIED.includes(key));
    expect(unclassified, fixHere(unclassified)).toEqual([]);
  });

  it("names no feature this app doesn't have", () => {
    const unknown = CLASSIFIED.filter(
      (key) => !APP_FLAGS.includes(key) && !(key in VIEWER_ONLY_FEATURES),
    );
    expect(
      unknown,
      `viewer-manifest names feature(s) ${unknown.join(", ")} that web neither flags nor hides ` +
        "— either the key is stale (remove it from viewer/src/coverage.ts and rebuild) or it is " +
        "a viewer-only capability, in which case declare it in VIEWER_ONLY_FEATURES with why.",
    ).toEqual([]);
  });

  it("keeps the viewer-only allowlist honest", () => {
    const stale = Object.keys(VIEWER_ONLY_FEATURES).filter((key) => !CLASSIFIED.includes(key));
    expect(
      stale,
      `VIEWER_ONLY_FEATURES excuses ${stale.join(", ")}, which the viewer no longer names — ` +
        "drop the entry so the allowlist can't quietly hide a real gap.",
    ).toEqual([]);
  });
});
