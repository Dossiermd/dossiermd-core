import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { EventEmitter } from "node:events";
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import http from "node:http";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";
import { helpPathDecision } from "../help/path-policy.mjs";
import { helpServingPlugin } from "./help-serving-plugin.mjs";

const shared = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const missing = [
  "/help/no-such-article", "/help/no-such-article/", "/help/welcome/extra",
  "/help/no%2Dsuch", "/help/%2Fwelcome", "/help/%252Fwelcome", "/help//welcome",
  "/help/%ZZ", "/help/welcome%5Cextra", "/help/./welcome", "/help/../docs",
  "/help/%2e%2e/docs", "/help/welcome//", "/help/%77elcome/", "/help/WELCOME",
  "/help/welcome%00", "/help/welcome\\extra", "/help/../../help/welcome",
];
for (const raw of missing) test(`missing raw path ${raw}`, () => {
  assert.deepEqual(helpPathDecision(raw, ["genetics", "welcome"]), { kind: "missing" });
});
for (const raw of [
  "/help", "/help?query=%2funknown", "/help/welcome?from=fixture",
  "/help/genetics", "/help/%77elcome", "/help/wel%63ome",
  "/api/v1/whoami", "/docs", "/helpful", "/product-tour/index.html", "/",
]) test(`passes ${raw}`, () => {
  assert.deepEqual(helpPathDecision(raw, ["genetics", "welcome"]), { kind: "pass" });
});
test("canonical literal trailing slash redirects once, preserving the raw query", () => {
  for (const [raw, location] of [
    ["/help/welcome/?from=fixture", "/help/welcome?from=fixture"],
    ["/help/welcome/?q=%2f%26x", "/help/welcome?q=%2f%26x"],
    ["/help/", "/help"], ["/help/?", "/help?"],
  ]) {
    assert.deepEqual(helpPathDecision(raw, ["welcome"]), { kind: "redirect", location });
    assert.deepEqual(helpPathDecision(location, ["welcome"]), { kind: "pass" });
  }
});

function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), "help-plugin-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const copy = join(root, "shared");
  for (const dir of ["scripts", "help"]) cpSync(join(shared, dir), join(copy, dir), { recursive: true });
  symlinkSync(join(shared, "node_modules"), join(copy, "node_modules"), "dir");
  mkdirSync(join(copy, "src/help/content"), { recursive: true });
  writeFileSync(join(copy, "src/help/content/index.ts"), 'import { articles as a } from "./a"; export const ARTICLES = [...a];');
  writeFileSync(join(copy, "src/help/content/a.tsx"), 'export const articles = [{slug: "welcome"}, {slug: "genetics"}];');
  const result = spawnSync(process.execPath, [join(copy, "scripts/generate-help-serving.mjs"), "--write"], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
  return { root, copy, content: join(copy, "src/help/content/a.tsx") };
}
async function pluginFor(copy, surface = "patient") {
  const { helpServingPlugin: create } = await import(pathToFileURL(join(copy, "scripts/help-serving-plugin.mjs")).href);
  return create({ surface });
}
function config(root, command = "serve") {
  return { root, command, build: { outDir: "dist" } };
}
function attach(plugin, preview = false) {
  const watcher = new EventEmitter();
  const handlers = [];
  plugin[preview ? "configurePreviewServer" : "configureServer"]({
    watcher, middlewares: { use: (handler) => handlers.push(handler) },
  });
  assert.equal(handlers.length, 1);
  return { watcher, handler: handlers[0] };
}
function call(handler, url, method = "GET") {
  const headers = {};
  let body, next = false, error;
  const response = { statusCode: 200, setHeader: (key, value) => { headers[key.toLowerCase()] = value; }, end: (value = "") => { body = value; } };
  handler({ url, method }, response, (err) => { next = true; error = err; });
  return { status: response.statusCode, headers, body, next, error };
}

test("fixed recovery document is script-free and contains only authored recovery links", () => {
  const html = readFileSync(join(shared, "help/article-not-found.html"), "utf8");
  assert.match(html, /<h1>Article not found<\/h1>/);
  assert.match(html, /<p>This help article is unavailable\.<\/p>/);
  assert.match(html, /href="\/help\?search=1">Search help<\/a>/);
  assert.match(html, /href="\/help">Browse help<\/a>/);
  assert.match(html, /name="viewport"/);
  assert.match(html, /charset="utf-8"/);
  assert.match(html, /name="robots" content="noindex"/);
  assert.doesNotMatch(html, /<script|<form|<link|<iframe|<img|<style|\son\w+=|\bsrc=|https?:|<base|\$\{/i);
});

test("dev answers GET/HEAD identically, redirects once and delegates only pass", () => {
  const plugin = helpServingPlugin({ surface: "patient" });
  plugin.configResolved(config(resolve(shared, "../web")));
  const { handler } = attach(plugin);
  const get = call(handler, "/help/missing?sentinel=private-value");
  const head = call(handler, "/help/missing?sentinel=private-value", "HEAD");
  assert.equal(get.status, 404);
  assert.equal(head.status, 404);
  assert.deepEqual(head.headers, get.headers);
  assert.equal(head.body, "");
  assert.equal(get.headers["cache-control"], "no-store");
  assert.equal(get.headers["x-content-type-options"], "nosniff");
  assert.equal(get.headers["content-type"], "text/html; charset=utf-8");
  assert.doesNotMatch(get.body, /sentinel|private-value|<script/);
  assert.equal(get.next, false);
  assert.equal(call(handler, "/help/welcome").next, true);
  assert.equal(call(handler, "/docs").next, true);
  assert.equal(call(handler, "/help/welcome/?q=one").status, 308);
  assert.equal(call(handler, "/help/welcome/?q=one").headers.location, "/help/welcome?q=one");
});

test("raw node:http requests reach the middleware without URL normalization", async (t) => {
  const plugin = helpServingPlugin({ surface: "patient" });
  plugin.configResolved(config(resolve(shared, "../web")));
  const { handler } = attach(plugin);
  const server = http.createServer((req, res) => handler(req, res, () => res.end("pass")));
  await new Promise((resolve, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", resolve); });
  t.after(() => new Promise((resolve) => server.close(resolve)));
  for (const path of missing) {
    const result = await new Promise((resolve, reject) => {
      http.get({ hostname: "127.0.0.1", port: server.address().port, path }, (res) => {
        let body = ""; res.on("data", (chunk) => { body += chunk; });
        res.on("end", () => resolve({ status: res.statusCode, body }));
      }).on("error", reject);
    });
    assert.equal(result.status, 404, path);
    assert.match(result.body, /Article not found/);
  }
});

test("build emits matching artifacts, site-only Pages routes, and no global fallback", async (t) => {
  const { root, copy } = fixture(t);
  for (const surface of ["patient", "site"]) {
    const plugin = await pluginFor(copy, surface);
    plugin.configResolved(config(root, "build"));
    plugin.buildStart();
    const assets = {};
    plugin.generateBundle.call({ emitFile: ({ fileName, source }) => { assets[fileName] = source; } });
    assert.equal(assets["help-slugs.json"], readFileSync(join(copy, "generated/help-slugs.json"), "utf8"));
    assert.equal(assets["help-paths.caddy"], readFileSync(join(copy, "generated/help-paths.caddy"), "utf8"));
    assert.equal(assets["help-404.html"], readFileSync(join(copy, "help/article-not-found.html"), "utf8"));
    assert.ok(!("404.html" in assets));
    if (surface === "site") assert.deepEqual(JSON.parse(assets["_routes.json"]), { version: 1, include: ["/help", "/help/*"], exclude: [] });
    else assert.ok(!("_routes.json" in assets));
  }
});

test("build refuses source/output drift and missing recovery instead of repairing it", async (t) => {
  const { root, copy, content } = fixture(t);
  const plugin = await pluginFor(copy);
  plugin.configResolved(config(root, "build"));
  writeFileSync(content, 'export const articles = [{slug: "changed"}];');
  assert.throws(() => plugin.buildStart(), /stale/i);
  writeFileSync(content, 'export const articles = [{slug: "welcome"}, {slug: "genetics"}];');
  rmSync(join(copy, "help/article-not-found.html"));
  assert.throws(() => plugin.buildStart());
});

test("dev refreshes cached source policy and fails closed on invalid extraction", async (t) => {
  const { root, copy, content } = fixture(t);
  const plugin = await pluginFor(copy);
  plugin.configResolved(config(root));
  const { watcher, handler } = attach(plugin);
  writeFileSync(content, 'export const articles = [{slug: "new-article"}];');
  watcher.emit("change", content);
  assert.equal(call(handler, "/help/new-article").next, true);
  assert.equal(call(handler, "/help/welcome").status, 404);
  // Do not rewrite the committed manifest automatically.
  assert.deepEqual(JSON.parse(readFileSync(join(copy, "generated/help-slugs.json"))).slugs, ["genetics", "welcome"]);
  writeFileSync(content, 'export const articles = [{slug: dynamic}];');
  watcher.emit("change", content);
  const invalid = call(handler, "/help/new-article");
  assert.ok(invalid.error instanceof Error);
  assert.equal(invalid.body, undefined);
  writeFileSync(content, 'export const articles = [{slug: "welcome"}];');
  watcher.emit("change", content);
  assert.equal(call(handler, "/help/welcome").next, true);
});

test("preview uses built manifest and document even when source is edited or broken", async (t) => {
  const { root, copy, content } = fixture(t);
  mkdirSync(join(root, "dist"));
  cpSync(join(copy, "generated/help-slugs.json"), join(root, "dist/help-slugs.json"));
  writeFileSync(join(root, "dist/help-404.html"), "Built recovery");
  writeFileSync(content, "invalid source after build");
  const plugin = await pluginFor(copy);
  plugin.configResolved(config(root));
  const { handler } = attach(plugin, true);
  assert.equal(call(handler, "/help/welcome").next, true);
  assert.equal(call(handler, "/help/unknown").body, "Built recovery");
  rmSync(join(root, "dist/help-slugs.json"));
  assert.throws(() => attach(plugin, true));
});
