#!/usr/bin/env node
// Checks the pages under devdocs/docs against the mechanical parts of STYLE.md:
//   - public safety: hosted-service hostnames and git commit hashes
//   - voice: words and phrases the style guide bans
// Code blocks and inline code are skipped, so a page can still quote a command or a
// symbol that happens to match. A line can opt out with an HTML comment on the line
// before it: <!-- prose-check: allow -->
//
// Usage: node scripts/check-prose.mjs   (from devdocs/, or `npm run check:prose`)
//
// The generated API reference (./docs/reference/api/) is skipped: build-api-spec.mjs checks the
// text it is made from against the public-safety rules before the pages are generated.

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, dirname, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { SAFETY_RULES, VOICE_RULES } from "./prose-rules.mjs";

const docsDir = join(dirname(fileURLToPath(import.meta.url)), "..", "docs");
const generatedDir = join(docsDir, "reference", "api");

const RULES = [...SAFETY_RULES, ...VOICE_RULES];

function* pages(dir) {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (full === generatedDir) continue;
    if (statSync(full).isDirectory()) yield* pages(full);
    else if (/\.mdx?$/.test(name) && !name.startsWith("_")) yield full;
  }
}

const problems = [];
for (const file of pages(docsDir)) {
  const lines = readFileSync(file, "utf8").split("\n");
  let inFence = false;
  let inFrontMatter = false;
  lines.forEach((raw, i) => {
    if (i === 0 && raw === "---") return void (inFrontMatter = true);
    if (inFrontMatter) {
      if (raw === "---") inFrontMatter = false;
      return;
    }
    if (/^\s*(```|~~~)/.test(raw)) return void (inFence = !inFence);
    if (inFence) return;
    if (i > 0 && lines[i - 1].includes("prose-check: allow")) return;
    // With `future.v4`, Docusaurus no longer converts `:::note Title`; it renders as plain text.
    if (/^:::(?:note|tip|info|warning|danger|caution) \S/.test(raw)) {
      problems.push(`${relative(docsDir, file)}:${i + 1}  admonition title needs brackets: ":::type[Title]"`);
    }
    // Drop inline code, link targets, HTML comments and admonition markers before matching.
    const line = raw
      .replace(/`[^`]*`/g, "")
      .replace(/\]\([^)]*\)/g, "]")
      .replace(/<!--.*?-->/g, "")
      .replace(/^:::\w+.*$/, "");
    for (const [re, why] of RULES) {
      const m = re.exec(line);
      if (m) problems.push(`${relative(docsDir, file)}:${i + 1}  ${why}: "${m[0]}"`);
    }
  });
}

if (problems.length) {
  console.error(`${problems.length} prose problem(s):\n  ${problems.join("\n  ")}`);
  process.exit(1);
}
console.log("No prose problems found.");
