// How much code a browser downloads before the first page shows: the entry script, plus the
// scripts and styles it loads at once, gzipped. Run after `vite build`.
// When growth is wanted, raise LIMIT_KB and say in the pull request what it buys. A much smaller
// download fails too, so the saving is written down and a later change cannot quietly spend it.
import { readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";

if (process.env.DM_CLIENT_EXTENSION) {
  console.log("Skipped: the limit is the core's, and this build carries an extension's pages.");
  process.exit(0);
}

const LIMIT_KB = 640;

const read = (path) => readFileSync(new URL(`../dist/${path}`, import.meta.url));
const assets = (text) => text.match(/assets\/[\w.-]+\.(?:js|css)/g) ?? [];

const entry = assets(read("index.html").toString());
const files = [...new Set([...entry, ...entry.flatMap((path) => assets(read(path).toString()))])];
const sizes = files.map((path) => [path, gzipSync(read(path)).length / 1000]);
const total = sizes.reduce((sum, [, kb]) => sum + kb, 0);

for (const [path, kb] of sizes) console.log(`${kb.toFixed(1).padStart(7)} kB  ${path}`);
console.log(`${total.toFixed(1).padStart(7)} kB  before the first page shows (limit ${LIMIT_KB} kB)`);

const setLimit = `LIMIT_KB in web/scripts/check-first-load.mjs to ${Math.ceil(total * 1.03)}`;
if (total > LIMIT_KB) {
  console.error("The web app's first download grew past its limit. Load the new code only on the page that needs it.");
  console.error(`If it is needed at once, set ${setLimit} and say why in the pull request.`);
  process.exit(1);
}
if (total < LIMIT_KB * 0.9) {
  console.error(`The first download is much smaller now. Set ${setLimit} to keep it that way.`);
  process.exit(1);
}
