// Finds the line a named definition starts on, so the docs can link to code by name and never
// hold a line number. Used by the `gh:` links (src/remark/sourceLinks.mjs), the Tier lab's
// citations and `npm run check:links`.
//
//   findSymbol("app/security/boundary.py", "open_family_cipher")
//   findSymbol("app/security/envelope.py", "FamilyCipher.encrypt")   // inside that class
//
// A top-level definition wins over one of the same name inside a class or function. It throws
// when the file has no such definition, or several at the same depth.

import { existsSync, readFileSync } from "node:fs";
import { dirname, extname, join } from "node:path";
import { fileURLToPath } from "node:url";

const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), "..", "..");

const MODIFIERS =
  "(?:@\\w+(?:\\([^)]*\\))?|export|default|public|private|internal|fileprivate|protected|static|final|override|suspend|async|const|data|sealed|inline|abstract|nonisolated|mutating)";
const KEYWORDS = "(?:fun|func|function|class|struct|object|interface|protocol|enum(?: class)?|type|val|var|let|const)";

// `name` starts a definition at any depth; `value` is an assignment, which counts only at the
// top level of the file or of the class named before the dot (never a local variable).
const RULES = {
  ".py": (name) => ({
    definition: new RegExp(`^(\\s*)(?:async\\s+)?(?:def|class)\\s+${name}\\b`),
    value: new RegExp(`^(\\s*)${name}\\s*(?::[^=]+)?(?:=(?!=)|:\\s*\\S+\\s*$)`),
  }),
  default: (name) => ({
    definition: new RegExp(`^(\\s*)(?:${MODIFIERS}\\s+)*${KEYWORDS}\\s+(?:<[^>]*>\\s*)?${name}\\b`),
  }),
};

const files = new Map();

/** The file's lines, or null when the repository has no such file. */
function linesOf(path) {
  if (!files.has(path)) {
    const full = join(REPO_ROOT, path);
    files.set(path, existsSync(full) ? readFileSync(full, "utf8").split("\n") : null);
  }
  return files.get(path);
}

const indentOf = (line) => line.length - line.trimStart().length;
// A closing bracket or a multi-line string can sit at the margin without ending the block.
const ends = (line, indent) => line.trim() !== "" && indentOf(line) <= indent && !/^\s*[)\]}"'#/*]/.test(line);

/** One past the last line of the block that starts on `start` (0-based). */
function blockEnd(lines, start) {
  const indent = indentOf(lines[start]);
  let i = start + 1;
  while (i < lines.length && !ends(lines[i], indent)) i += 1;
  return i;
}

/** `{ line, end }` of the definition, 1-based and inclusive. */
export function findSymbol(path, symbol) {
  const lines = linesOf(path);
  if (!lines) throw new Error(`${path}: no such file`);
  const rules = RULES[extname(path)] ?? RULES.default;
  let from = 0;
  let to = lines.length;
  let margin = 0;
  for (const [depth, name] of symbol.split(".").entries()) {
    if (depth) from += 1;
    if (!/^\w+$/.test(name)) throw new Error(`${path}#${symbol}: not a name`);
    const { definition, value } = rules(name);
    const all = [];
    for (let i = from; i < to; i += 1) {
      if (lines[i - 1]?.trim() === "@overload") continue;
      if (definition.test(lines[i]) || (value?.test(lines[i]) && indentOf(lines[i]) === margin)) all.push(i);
    }
    const shallowest = Math.min(...all.map((i) => indentOf(lines[i])));
    const found = all.filter((i) => indentOf(lines[i]) === shallowest);
    if (found.length !== 1) {
      const hint = found.length ? `${found.length} definitions, write Outer.${name}` : "no such definition";
      throw new Error(`${path}#${symbol}: ${hint}`);
    }
    from = found[0];
    to = blockEnd(lines, from);
    margin = indentOf(lines[from]) + 4;
  }
  return { line: from + 1, end: to, text: lines.slice(from, to).join("\n") };
}

/**
 * The 1-based line of the quoted code: inside the named definition, or anywhere in the file.
 * It throws unless the code is there exactly once.
 * @param {{ path: string, symbol?: string, contains: string }} cite
 */
export function findCite({ path, symbol, contains }) {
  const block = symbol ? findSymbol(path, symbol) : { line: 1, text: (linesOf(path) ?? []).join("\n") };
  const [before, ...after] = block.text.split(contains);
  if (after.length !== 1) {
    const where = `${path}${symbol ? `#${symbol}` : ""}`;
    throw new Error(`${where}: contains ${contains} ${after.length} times, expected once`);
  }
  return block.line + before.split("\n").length - 1;
}

/** The line a `gh:` link's anchor points at: `name`, or `name:code` for code inside a long one. */
export function findAnchor(path, anchor) {
  const [, symbol, contains] = /^([^:]*)(?::(.+))?$/.exec(anchor);
  return contains ? findCite({ path, symbol, contains }) : findSymbol(path, symbol).line;
}
