#!/usr/bin/env node
// Checks that docs/adr/index.md matches the records:
//   - every record names an area from src/sidebar/adrSidebarItems.ts in its front matter
//   - each area's table in the index lists exactly that area's records, in number order
//   - the full list names every record once, in number order
//
// Usage: node scripts/check-adr-index.mjs   (from devdocs/, or `npm run check:adr`)

import { readFileSync, readdirSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const adrDir = join(root, "docs", "adr");
const ALL = "All records in number order";

// The areas are declared once, in the sidebar code.
const source = readFileSync(join(root, "src", "sidebar", "adrSidebarItems.ts"), "utf8");
const areas = [...source.match(/ADR_AREAS = \[([^\]]*)\]/)[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]);

const problems = [];
const expected = new Map([...areas, ALL].map((area) => [area, []]));
for (const name of readdirSync(adrDir).filter((n) => /^\d{4}-.*\.md$/.test(n)).sort()) {
  const number = name.slice(0, 4);
  const area = readFileSync(join(adrDir, name), "utf8").match(/^ {2}area: "([^"]+)"$/m)?.[1];
  if (!areas.includes(area)) problems.push(`${name}: area must be one of: ${areas.join(", ")}`);
  else expected.get(area).push(number);
  expected.get(ALL).push(number);
}

const listed = new Map();
let heading = null;
for (const line of readFileSync(join(adrDir, "index.md"), "utf8").split("\n")) {
  const h = line.match(/^### (.+)$/);
  if (h) heading = h[1];
  const row = line.match(/^\| (\d{4}) \|/);
  if (row && heading) listed.set(heading, [...(listed.get(heading) ?? []), row[1]]);
}

for (const [area, numbers] of expected) {
  const found = (listed.get(area) ?? []).join(", ");
  if (found !== numbers.join(", ")) {
    problems.push(`index.md "${area}" lists [${found}], expected [${numbers.join(", ")}]`);
  }
}
for (const area of listed.keys()) {
  if (!expected.has(area)) problems.push(`index.md has a table for unknown area "${area}"`);
}

if (problems.length) {
  console.error(problems.join("\n"));
  process.exit(1);
}
console.log(`ADR index matches ${expected.get(ALL).length} records in ${areas.length} areas.`);
