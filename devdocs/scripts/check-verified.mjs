#!/usr/bin/env node
// Checks every `verified` stamp in devdocs/docs (src/remark/verifiedStamp.mjs renders it):
//   - the stamp is a well-formed date, not in the future
// It also lists, as a warning, the source files a stamped page links to (`gh:` links) that have
// changed since the stamped date, so a reader of the output can see which stamps are ageing.
// Those warnings do not fail the check: the stamp only ever claims the day it names.
//
// In a shallow clone the history may not reach the date; the list is then left out.
//
// Usage: node scripts/check-verified.mjs   (from devdocs/)

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, dirname, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";
import matter from "gray-matter";
import { readStamp } from "../src/remark/verifiedStamp.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const docsDir = join(here, "..", "docs");
const repoRoot = join(here, "..", "..");

function* pages(dir) {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) yield* pages(full);
    else if (/\.mdx?$/.test(name)) yield full;
  }
}

function git(...args) {
  return execFileSync("git", args, { cwd: repoRoot, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
}

const shallow = git("rev-parse", "--is-shallow-repository") === "true";
const today = new Date().toISOString().slice(0, 10);
const problems = [];
const warnings = [];
let stamped = 0;

for (const file of pages(docsDir)) {
  const where = relative(docsDir, file);
  const { data, content } = matter(readFileSync(file, "utf8"));
  let stamp;
  try {
    stamp = readStamp(data, where);
  } catch (err) {
    problems.push(err.message);
    continue;
  }
  if (!stamp) continue;
  stamped += 1;
  const { date } = stamp;
  if (date > today) problems.push(`${where}: verified on ${date}, which is in the future`);

  const paths = [...new Set([...content.matchAll(/\]\(gh:([^)#\s]+)/g)].map((m) => m[1]))];
  if (paths.length && !shallow) {
    const changed = [
      ...new Set(git("log", `--since=${date}T23:59:59Z`, "--format=", "--name-only", "--", ...paths).split("\n").filter(Boolean)),
    ].sort();
    if (changed.length) {
      warnings.push(`${where}: linked code changed since ${date}:\n      ${changed.join("\n      ")}`);
    }
  }
}

if (warnings.length) console.warn(`${warnings.length} stamp warning(s):\n  ${warnings.join("\n  ")}`);
if (problems.length) {
  console.error(`${problems.length} stamp problem(s):\n  ${problems.join("\n  ")}`);
  process.exit(1);
}
console.log(`${stamped} verified stamp(s) checked.`);
