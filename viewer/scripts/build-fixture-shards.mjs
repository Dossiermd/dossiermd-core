#!/usr/bin/env node
/**
 * Turn `fixtures/` into a fake unzipped archive under `dev-data/`, so `npm run dev` opens
 * the viewer on real-shaped data.
 *
 *     dev-data/viewer/data/boot.js         the boot payload (manifest, context, index)
 *     dev-data/viewer/data/<key>-000.js    one shard per non-empty dataset
 *     dev-data/viewer/previews/<id>.png    document preview images
 *     dev-data/photos/<member id>.png              profile photos
 *     dev-data/documents/<member id>/<id>.<ext>    the raw files documents.json points at
 *
 * `vite.config.ts` serves `dev-data/` as the dev server's public directory, so those paths
 * resolve exactly as they do from `file://` inside a real archive. It is never part of a
 * build (`build.copyPublicDir` is off) — the committed bundle must stay byte-identical.
 *
 * Only the viewer's OWN half of an archive is written here: dev serves the app, and the app
 * reads nothing but `viewer/` and the files the rows point at. The full archive layout
 * (`index.html`, `data/`, the committed bundle) is `assemble-fixture-archive.mjs`, which
 * shares every byte of the emitting logic with this via `./fixture-archive.mjs`.
 */
import { rmSync } from "node:fs";
import { join } from "node:path";
import {
  buildBoot,
  buildDatasets,
  copyArchiveFiles,
  readFixtures,
  ROOT,
  summarise,
  writeViewerData,
} from "./fixture-archive.mjs";

const OUT = join(ROOT, "dev-data");

rmSync(OUT, { recursive: true, force: true });

const { rowsByKey, manifest, previews } = readFixtures();
const datasets = buildDatasets(rowsByKey);
const { boot } = buildBoot({ rowsByKey, manifest, previews, datasets });

writeViewerData(OUT, { rowsByKey, datasets, boot });
copyArchiveFiles(OUT, { rowsByKey, previews });

console.log(`dev-data: ${summarise(datasets)}`);
