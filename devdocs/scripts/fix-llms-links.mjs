#!/usr/bin/env node
// Makes the links in build/llms-full.txt absolute. docusaurus-plugin-llms copies each page's
// Markdown source, so it keeps our `gh:` source links (src/remark/sourceLinks.mjs rewrites
// those only in the HTML) and relative links to other pages (`../reference/cli.md`).
//
// Each page in the file starts with "## <title>". The doc metadata Docusaurus writes during
// the build (.docusaurus/docusaurus-plugin-content-docs/default/*.json) maps each title to
// its source file and permalink, which is what a relative link is resolved against.
//
// Usage: node scripts/fix-llms-links.mjs   (after `docusaurus build`; part of `npm run build`)

import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { dirname, join, posix } from "node:path";
import { fileURLToPath } from "node:url";
import { sourceUrl } from "../src/remark/sourceLinks.mjs";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const metaDir = join(root, ".docusaurus", "docusaurus-plugin-content-docs", "default");
const file = join(root, "build", "llms-full.txt");
const config = readFileSync(join(root, "docusaurus.config.ts"), "utf8");
const siteUrl = config.match(/^\s*url:\s*"([^"]+)"/m)[1];

const byTitle = new Map();
const bySource = new Map();
for (const name of readdirSync(metaDir)) {
  if (!name.startsWith("site-docs-") || !name.endsWith(".json")) continue;
  const doc = JSON.parse(readFileSync(join(metaDir, name), "utf8"));
  const source = doc.source.replace(/^@site\/docs\//, "");
  byTitle.set(doc.title, source);
  bySource.set(source, doc.permalink);
}

let current = null;
let unresolved = 0;
const lines = readFileSync(file, "utf8").split("\n");
const out = lines.map((line) => {
  const heading = line.match(/^## (.+)$/);
  if (heading && byTitle.has(heading[1])) current = byTitle.get(heading[1]);
  // Odd-numbered pieces are inline code (examples in the style guide pages); leave them.
  return line
    .split("`")
    .map((piece, i) => (i % 2 ? piece : rewrite(piece)))
    .join("`");
});

function rewrite(text) {
  return text.replace(/\]\(([^)\s]+)\)/g, (whole, target) => {
    if (target.startsWith("gh:")) return `](${sourceUrl(target)})`;
    if (/^[a-z]+:|^#|^\//.test(target) || !current) return whole;
    const [path, anchor] = target.split("#");
    if (!/\.mdx?$/.test(path)) return whole;
    const permalink = bySource.get(posix.normalize(posix.join(posix.dirname(current), path)));
    if (!permalink) {
      unresolved += 1;
      return whole;
    }
    return `](${siteUrl}${permalink}${anchor ? `#${anchor}` : ""})`;
  });
}

writeFileSync(file, out.join("\n"));
console.log(`llms-full.txt: links made absolute, ${unresolved} unresolved.`);
if (unresolved) process.exit(1);
