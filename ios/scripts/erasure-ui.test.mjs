import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

const source = new URL("../DossierMD/", import.meta.url);

test("top-level types with module visibility have one declaration", () => {
  const declarations = new Map();
  function walk(directory) {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      const path = join(directory, entry.name);
      if (entry.isDirectory()) walk(path);
      else if (path.endsWith(".swift")) {
        const text = readFileSync(path, "utf8");
        for (const match of text.matchAll(/^((?:(?:@\w+(?:\([^\n]*\))?|private|fileprivate|public|internal|final|indirect|open|nonisolated)\s+)*)(?:struct|class|enum|protocol|typealias)\s+(\w+)/gm)) {
          const items = declarations.get(match[2]) ?? [];
          items.push({ path, private: /\b(?:private|fileprivate)\b/.test(match[1]) });
          declarations.set(match[2], items);
        }
      }
    }
  }
  walk(source.pathname);
  assert.ok(declarations.has("OfflineState"), "scan declarations with inline @MainActor");
  assert.ok(declarations.has("ExplanationDefaultFalse"), "scan inline @propertyWrapper declarations");
  const duplicates = [...declarations].filter(([, items]) => items.length > 1 && items.some((item) => !item.private));
  assert.deepEqual(duplicates, []);
});

test("completion announces the completed status to VoiceOver", () => {
  const text = readFileSync(new URL("UI/ErasureStatus.swift", source), "utf8");
  assert.match(text, /if erasureDone\(status\)\s*\{\s*UIAccessibility\.post\(notification: \.announcement, argument: ErasureCopy\.deleted\)/);
});
