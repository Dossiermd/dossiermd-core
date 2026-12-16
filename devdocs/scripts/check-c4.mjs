#!/usr/bin/env node
// Checks the C4 model (c4/model.mjs) against the repository: docker-compose.yml, the source
// tree and the paths the model cites. The rules are listed at the top of scripts/c4-model.mjs.
// The site build runs the same code, so a model that fails here cannot be published.
//
// Usage: node scripts/check-c4.mjs   (from devdocs/)

import { buildC4 } from "./c4-model.mjs";

const { model, problems } = await buildC4();
if (problems.length) {
  console.error(`check:c4: the C4 model no longer matches the repository (${problems.length}):\n`);
  for (const problem of problems) console.error(`  - ${problem}`);
  console.error("\nFix devdocs/c4/model.mjs. Its header says what belongs there.");
  process.exit(1);
}
const count = Object.keys(model.elements).length;
const edges = model.views.reduce((n, view) => n + view.edges.length, 0);
console.log(`check:c4: ${count} elements and ${edges} drawn relations match the repository.`);
