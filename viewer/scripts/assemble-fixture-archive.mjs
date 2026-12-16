#!/usr/bin/env node
/**
 * Assemble `.e2e-archive/` — a COMPLETE unzipped archive, laid out the way
 * `app/export/portable.py` lays one out, so the Playwright suite can open it over `file://`
 * exactly as a person who double-clicked `index.html` would.
 *
 *     .e2e-archive/index.html                    the committed page, titled for this family
 *     .e2e-archive/viewer/app.js                 the committed bundle
 *     .e2e-archive/viewer/app.css
 *     .e2e-archive/viewer/viewer-manifest.json
 *     .e2e-archive/viewer/data/boot.js           the boot payload (written LAST)
 *     .e2e-archive/viewer/data/<key>-000.js      one shard per non-empty dataset
 *     .e2e-archive/viewer/previews/<id>.png      pre-rendered document stills
 *     .e2e-archive/photos/<member id>.png        profile photos
 *     .e2e-archive/documents/<member id>/<id>.<ext>  the raw files documents.json points at
 *     .e2e-archive/data/members.json             the canonical, re-importable copy
 *
 * The point of running the suite against THIS rather than the dev server is that nothing here
 * is served: no base URL, no MIME negotiation, no module scripts, no rewriting of `/`. Every
 * path the viewer resolves — the bundle, the stylesheet, the shard scripts it injects, a
 * document's own `file_path`, a preview PNG — has to work as a relative reference from a
 * folder on someone's disk, which is the one thing a dev server can hide.
 *
 * `data/members.json` is here for a reason too: an archive's promise is that deleting
 * `viewer/` loses nothing, and a tree with no `data/` in it would quietly stop showing that.
 * One file is enough to keep the claim visible (a real export writes all 41).
 *
 * Everything that has an emitter to be faithful to is shared with the dev pipeline in
 * `./fixture-archive.mjs`; what is added here is the archive's OUTER layout, mirrored from
 * `portable.py build_portable_archive`.
 */
import { mkdirSync, readFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import {
  ASSETS,
  buildBoot,
  buildDatasets,
  copyArchiveFiles,
  readFixtures,
  ROOT,
  summarise,
  writeInto,
  writeViewerData,
} from "./fixture-archive.mjs";
// The archive title goes through the SAME text encoder as `portable.py render_index_html`
// (`markup_text`): the pure web twin, loaded by Node 24's built-in type stripping.
import { escapeMarkupText } from "../../web/src/lib/outputEncoding.ts";

const OUT = join(ROOT, ".e2e-archive");


/** Python's `json.dumps(value, indent=2)`: ASCII-only, two-space indent — what every
 *  `data/*.json` and `manifest.json` in a real archive is written with. */
function prettyJson(value) {
  return JSON.stringify(value, null, 2).replace(/[\u0080-\uffff]/g, (c) =>
    `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`,
  );
}

const asset = (name) => {
  try {
    return readFileSync(join(ASSETS, name));
  } catch {
    throw new Error(
      `the offline viewer bundle is incomplete (${name} is missing) — run \`npm run build\` ` +
        `in viewer/ and commit app/export/viewer_assets (see viewer/CLAUDE.md)`,
    );
  }
};

function assemble(out, fixture) {
  rmSync(out, { recursive: true, force: true });
  mkdirSync(out, { recursive: true });

  const { rowsByKey, manifest, previews } = fixture;
  const datasets = buildDatasets(rowsByKey);
  const { manifest: withCounts, boot } = buildBoot({ rowsByKey, manifest, previews, datasets });

  // The page, titled for this family — `viewer.py render_index_html`.
  const indexHtml = asset("index.html").toString("utf8");
  if (!indexHtml.includes("__TITLE__")) {
    throw new Error("the committed index.html has no __TITLE__ placeholder to fill");
  }
  writeInto(out, "index.html", indexHtml.replace("__TITLE__", escapeMarkupText(withCounts.family.name)));

  // The committed bundle, copied verbatim into viewer/ — `emit_viewer_payload`.
  for (const name of ["app.js", "app.css", "viewer-manifest.json", "THIRD-PARTY-LICENSES.txt"]) {
    writeInto(out, `viewer/${name}`, asset(name));
  }

  writeViewerData(out, { rowsByKey, datasets, boot });
  copyArchiveFiles(out, { rowsByKey, previews });

  // The canonical half. `data/` is the record; `viewer/` is only a way to read it.
  writeInto(out, "data/members.json", prettyJson(rowsByKey.members));

  console.log(`${out}: ${summarise(datasets)}`);
}

assemble(OUT, readFixtures());
assemble(join(OUT,"canonical"), readFixtures({ schemaVersion: 4, clinical: true }));
assemble(join(OUT,"legacy"), readFixtures({ schemaVersion: 3, clinical: true }));
