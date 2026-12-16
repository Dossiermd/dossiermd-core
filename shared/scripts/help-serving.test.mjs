import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";
import { readHelpSlugs, renderHelpRules } from "./generate-help-serving.mjs";

const shared = resolve(dirname(fileURLToPath(import.meta.url)), "..");
function fixture(t, index = 'import { articles as a } from "./a"; export const ARTICLES = [...a];') {
  const root = mkdtempSync(join(tmpdir(), "help-generator-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(join(root, "src/help/content"), { recursive: true });
  mkdirSync(join(root, "scripts"));
  writeFileSync(join(root, "src/help/content/index.ts"), index);
  writeFileSync(join(root, "src/help/content/a.tsx"), 'export const articles = [{slug: "welcome", Body: () => <p>Never executed</p>}, {slug: "genetics"}];');
  writeFileSync(join(root, "src/help/content/unreferenced.tsx"), 'throw Error("never imported"); export const articles = [{slug: "unreferenced"}];');
  cpSync(join(shared, "scripts/generate-help-serving.mjs"), join(root, "scripts/generate-help-serving.mjs"));
  symlinkSync(join(shared, "node_modules"), join(root, "node_modules"), "dir");
  return root;
}
const cli = (root, mode) => spawnSync(process.execPath, [join(root, "scripts/generate-help-serving.mjs"), mode], { encoding: "utf8" });

// A separate site build, where the tree has one, wires the same plugin.
const apps = [["web", "patient"], ...(existsSync(resolve(shared, "../site")) ? [["site", "site"]] : [])];
for (const [app, surface] of apps) {
  test(`${app} Vite help plugin builds from source without ignored build output`, async (t) => {
    const root = mkdtempSync(join(tmpdir(), "help-source-only-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));
    const copy = join(root, "shared");
    // Deliberately omit build/ and dist/: a checkout cannot rely on ignored local output.
    for (const dir of ["scripts", "help", "generated", "src/help/content"]) {
      cpSync(join(shared, dir), join(copy, dir), { recursive: true });
    }
    symlinkSync(join(shared, "node_modules"), join(copy, "node_modules"), "dir");
    const config = readFileSync(resolve(shared, `../${app}/vite.config.ts`), "utf8");
    const imported = config.match(/import\s+\{\s*helpServingPlugin\s*\}\s+from\s+["']([^"']+)["']/);
    assert.ok(imported, `${app} must wire the shared help plugin`);
    const entry = resolve(root, app, imported[1]);
    assert.ok(existsSync(entry), `Vite help plugin is absent from source-only checkout: ${imported[1]}`);
    assert.ok(existsSync(entry.replace(/\.mjs$/, ".d.mts")), "Vite needs the plugin's declarations");
    const { helpServingPlugin } = await import(pathToFileURL(entry).href);
    const plugin = helpServingPlugin({ surface });
    plugin.configResolved({ root: join(root, app), build: { outDir: "dist" } });
    plugin.buildStart();
    const assets = {};
    plugin.generateBundle.call({ emitFile: ({ fileName, source }) => { assets[fileName] = source; } });
    assert.equal(assets["help-slugs.json"], readFileSync(join(copy, "generated/help-slugs.json"), "utf8"));
    assert.equal(assets["help-404.html"], readFileSync(join(copy, "help/article-not-found.html"), "utf8"));
  });
}

test("reads only canonical named-import spreads, sorts and does not execute TSX", (t) => {
  const root = fixture(t);
  assert.deepEqual(readHelpSlugs(root), ["genetics", "welcome"]);
  writeFileSync(join(root, "src/help/content/index.ts"),
    'import { articles as a } from "./a"; import { articles as ignored } from "./unreferenced"; export const ARTICLES = [...a];');
  assert.deepEqual(readHelpSlugs(root), ["genetics", "welcome"]);
});

for (const source of [
  'export const articles = [{slug: "same"}, {slug: "same"}];',
  'export const articles = [{slug: "BAD"}];',
  'export const articles = [{slug: "a/b"}];',
  'export const articles = [{slug: variable}];',
  'export const articles = [{slug: `welcome`}];',
  'export const articles = [{slug: "welcome", ...other}];',
  'export const articles = [{["slug"]: "welcome"}];',
  'export const articles = [{slug: "welcome", slug: "other"}];',
  'export const articles = [other];',
  'export const articles = [...other];',
  'export const articles = makeArticles();',
  'export let articles = [{slug: "welcome"}];',
  'const articles = [{slug: "welcome"}];',
  'export const articles = [{slug: "welcome"}]; articles.push({slug: "late"});',
  'export const articles = [{slug: "welcome"}', // Parse error, never partial output.
]) {
  test(`rejects unsupported article declarations: ${source}`, (t) => {
    const root = fixture(t);
    writeFileSync(join(root, "src/help/content/a.tsx"), source);
    assert.throws(() => readHelpSlugs(root));
  });
}

for (const index of [
  'import { articles as a } from "./a"; export const ARTICLES = a;',
  'import { articles as a } from "./a"; export const ARTICLES = [...a.filter(Boolean)];',
  'import { articles as a } from "./a"; export const ARTICLES = [...a, {slug: "inline"}];',
  'import { articles as a } from "./a"; export const ARTICLES = [...a, ...a];',
  'import { other as a } from "./a"; export const ARTICLES = [...a];',
  'import a from "./a"; export const ARTICLES = [...a];',
  'import { articles as a } from "../escape"; export const ARTICLES = [...a];',
  'import { articles as a } from "external"; export const ARTICLES = [...a];',
  'import { articles as a } from "./a"; a.push({slug: "late"}); export const ARTICLES = [...a];',
  'import { articles as a } from "./a"; export const ARTICLES = [...a]; ARTICLES.push({slug: "late"});',
]) {
  test(`rejects unsupported aggregation: ${index}`, (t) => {
    assert.throws(() => readHelpSlugs(fixture(t, index)));
  });
}

test("rejects a symlink that escapes the canonical content directory", (t) => {
  const root = fixture(t);
  writeFileSync(join(root, "outside.tsx"), 'export const articles = [{slug: "outside"}];');
  rmSync(join(root, "src/help/content/a.tsx"));
  symlinkSync(join(root, "outside.tsx"), join(root, "src/help/content/a.tsx"));
  assert.throws(() => readHelpSlugs(root));
});

test("CLI writes deterministically; check refuses absent, changed and stale output", (t) => {
  const root = fixture(t);
  assert.notEqual(cli(root, "--check").status, 0);
  assert.equal(cli(root, "--write").status, 0);
  const files = ["help-slugs.json", "help-paths.caddy"];
  const before = files.map((file) => readFileSync(join(root, "generated", file), "utf8"));
  assert.equal(cli(root, "--write").status, 0);
  assert.deepEqual(files.map((file) => readFileSync(join(root, "generated", file), "utf8")), before);
  assert.equal(cli(root, "--check").status, 0);
  for (const slugs of [['genetics'], ['genetics', 'welcome', 'new-article']]) {
    writeFileSync(join(root, "src/help/content/a.tsx"), `export const articles = ${JSON.stringify(slugs.map((slug) => ({ slug })))};`);
    assert.notEqual(cli(root, "--check").status, 0);
  }
  assert.equal(cli(root, "--write").status, 0);
  writeFileSync(join(root, "generated/help-paths.caddy"), "stale");
  assert.notEqual(cli(root, "--check").status, 0);
  assert.notEqual(cli(root, "--unknown").status, 0);
});

test("committed artifacts come from the complete current registry, including hidden features", () => {
  const slugs = readHelpSlugs(shared);
  const manifest = readFileSync(join(shared, "generated/help-slugs.json"), "utf8");
  assert.deepEqual(JSON.parse(manifest), { schema_version: 1, slugs });
  assert.ok(slugs.includes("genetics"));
  assert.equal(readFileSync(join(shared, "generated/help-paths.caddy"), "utf8"), renderHelpRules(slugs));
});

test("generated Caddy snippet scopes raw-path decisions and owns recovery headers once", () => {
  const rules = renderHelpRules(["genetics", "welcome"]);
  assert.ok(rules.startsWith("# Generated"));
  assert.ok(rules.includes("(patient_help)"));
  assert.ok(rules.includes("{http.request.orig_uri}"));
  assert.ok(rules.includes("uri strip_suffix /"));
  assert.ok(rules.includes("redir {uri} 308"));
  assert.ok(rules.includes("rewrite * /help-404.html"));
  assert.ok(rules.includes("status 404"));
  assert.equal(rules.match(/import patient_html_headers/g).length, 2); // One per terminal branch.
  assert.equal(rules.match(/header Cache-Control "no-store"/g).length, 2);
  assert.ok(!rules.includes("index.html"));
  assert.ok(!rules.includes("+Cache-Control"));
});

test("generated raw-URI matchers admit only known single-decoded slugs", () => {
  const rules = renderHelpRules(["genetics", "welcome"]);
  const patterns = [...rules.matchAll(/\.matches\('([^']+)'\)/g)].map((match) => new RegExp(match[1]));
  const [redirect, known] = patterns;
  for (const target of ["/help/welcome", "/help/%77elcome", "/help/wel%63ome?from=%2f", "/help/genetics"]) {
    assert.equal(known.test(target), true, target);
    assert.equal(redirect.test(target), false, target);
  }
  for (const target of ["/help/", "/help/welcome/?from=%2f", "/help/genetics/"]) {
    assert.equal(redirect.test(target), true, target);
  }
  for (const target of ["/help/../welcome", "/help//welcome", "/help/%252Fwelcome", "/help/%77elcome/", "/help/%2Fwelcome", "/help/welcome/extra", "/help/no-such-article/", "/docs"]) {
    assert.equal(known.test(target), false, target);
    assert.equal(redirect.test(target), false, target);
  }
});
