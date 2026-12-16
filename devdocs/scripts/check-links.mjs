#!/usr/bin/env node
// Checks every `gh:` source link in devdocs/docs: the path must exist in the repository,
// and any line anchor (#L12 or #L12-L20) must fall inside the file. Docusaurus already
// fails the build on broken links between pages; this covers links into the code.
//
// Usage: node scripts/check-links.mjs   (from devdocs/, or `npm run check:links`)

import { readFileSync, readdirSync, statSync, existsSync } from "node:fs";
import { join, dirname, relative } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const docsDir = join(here, "..", "docs");
const repoRoot = join(here, "..", "..");

function* markdownFiles(dir) {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) yield* markdownFiles(full);
    else if (/\.mdx?$/.test(name)) yield full;
  }
}

const LINK = /\]\((gh:[^)\s]+)\)/g;
const lineCounts = new Map();
const problems = [];
let checked = 0;

for (const file of markdownFiles(docsDir)) {
  const text = readFileSync(file, "utf8");
  for (const match of text.matchAll(LINK)) {
    checked += 1;
    const ref = match[1];
    const [path, anchor] = ref.slice(3).split("#");
    const where = `${relative(docsDir, file)}: ${ref}`;
    const target = join(repoRoot, path);
    if (!existsSync(target)) {
      problems.push(`${where}  (no such path)`);
      continue;
    }
    if (!anchor) continue;
    const m = /^L(\d+)(?:-L(\d+))?$/.exec(anchor);
    if (!m) {
      problems.push(`${where}  (anchor must be #L<n> or #L<n>-L<m>)`);
      continue;
    }
    if (!lineCounts.has(target)) {
      lineCounts.set(target, readFileSync(target, "utf8").split("\n").length);
    }
    const lines = lineCounts.get(target);
    const last = Number(m[2] ?? m[1]);
    if (Number(m[1]) < 1 || last > lines || (m[2] && Number(m[2]) < Number(m[1]))) {
      problems.push(`${where}  (file has ${lines} lines)`);
    }
  }
}

if (problems.length) {
  console.error(`${problems.length} broken source link(s):\n  ${problems.join("\n  ")}`);
  process.exit(1);
}
console.log(`All ${checked} source links point at real files and lines.`);
