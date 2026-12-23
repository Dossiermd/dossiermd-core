#!/usr/bin/env node
// Checks every `gh:` source link in devdocs/docs: the path must exist in the repository,
// and a definition after the `#` must be defined there exactly once. A line number is not
// accepted: it goes stale with the next edit above it. Docusaurus already fails the build on
// broken links between pages; this covers links into the code.
//
// Usage: node scripts/check-links.mjs   (from devdocs/, or `npm run check:links`)

import { readFileSync, readdirSync, statSync, existsSync } from "node:fs";
import { join, dirname, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { findAnchor } from "./source-symbols.mjs";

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
const problems = [];
let checked = 0;

for (const file of markdownFiles(docsDir)) {
  const text = readFileSync(file, "utf8");
  for (const match of text.matchAll(LINK)) {
    checked += 1;
    const ref = match[1];
    const [path, symbol] = ref.slice(3).split("#");
    const where = `${relative(docsDir, file)}: ${ref}`;
    const target = join(repoRoot, path);
    if (!existsSync(target)) {
      problems.push(`${where}  (no such path)`);
      continue;
    }
    if (!symbol) continue;
    try {
      findAnchor(path, symbol);
    } catch (err) {
      problems.push(`${where}  (${err.message})`);
    }
  }
}

if (problems.length) {
  console.error(`${problems.length} broken source link(s):\n  ${problems.join("\n  ")}`);
  process.exit(1);
}
console.log(`All ${checked} source links point at real files and definitions.`);
