/** Offline, finite PAT projection. Never writes the review file (../api/pat-v1.reviewed.json).
 *
 * devdocs/scripts/build-api-spec.mjs imports projectPatReference; a client that keeps its own
 * copy of the projection runs this file with the output path as its argument.
 *
 * operation_sha256 = SHA-256 of UTF-8 canonical JSON with lexically sorted keys:
 * {method, path, path_parameters, scopes, operation, components}. Arrays retain order;
 * scalar values use ECMAScript JSON serialization, with no whitespace. `components`
 * contains whole transitively reachable child components, never root components.
 * Any digest change requires a person to review and hand-edit the review row.
 */
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const sorted = (value) => Array.isArray(value) ? value.map(sorted)
  : value && typeof value === "object"
    ? Object.fromEntries(Object.keys(value).sort().map((key) => [key, sorted(value[key])])) : value;
// Serialize keys directly: JSON.stringify(object) reorders integer-looking keys.
const canonical = (value) => Array.isArray(value) ? `[${value.map(canonical).join(",")}]`
  : value && typeof value === "object"
    ? `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonical(value[key])}`).join(",")}}`
    : JSON.stringify(value);
const fail = (code, key = "") => { throw new Error(`${code}${key ? `: ${key}` : ""}`); };
const owns = (object, key) => object != null && Object.hasOwn(object, key);
const RESOURCES = new Set(["whoami", "members", "measurements", "records", "supplements", "events", "documents", "labs"]);
const GROUPS = new Set(["core", "measurements", "records", "supplements", "events", "documents", "labs"]);

function validPath(path) {
  return typeof path === "string" && /^\/(?:[a-z][a-z0-9_-]*|\{[a-z][a-z0-9_]*\})(?:\/(?:[a-z][a-z0-9_-]*|\{[a-z][a-z0-9_]*\}))*$/.test(path)
    && RESOURCES.has(path.split("/")[1])
    && !path.split("/").some((part) => ["admin", "auth", "families", "docs", "redoc", "api"].includes(part));
}

function reachableComponents(schema, value) {
  const selected = new Map();
  function walk(node) {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node)) { node.forEach(walk); return; }
    // No generated runtime destinations, even when a review row was added mistakenly.
    if (owns(node, "servers") || owns(node, "callbacks") || owns(node, "operationRef")) fail("runtime_url_forbidden");
    if (owns(node, "$ref")) {
      const ref = node.$ref;
      if (typeof ref !== "string" || !/^#\/components\/[^/]+\/[^/]+(?:\/.*)?$/.test(ref) || /~(?![01])/.test(ref)) fail("invalid_local_ref");
      const tokens = ref.slice(2).split("/").map((token) => token.replaceAll("~1", "/").replaceAll("~0", "~"));
      let target = schema;
      for (const token of tokens) {
        if (!owns(target, token)) fail("broken_local_ref");
        // Semgrep: reads only; owns() refuses inherited keys, over our own openapi.json.
        // nosemgrep: prototype-pollution-loop
        target = target[token];
      }
      const [, category, name] = tokens;
      const key = JSON.stringify([category, name]);
      if (!selected.has(key)) {
        const component = schema.components[category][name];
        selected.set(key, { category, name, component }); // before walking: cycles terminate
        walk(component);
      }
    }
    Object.values(node).forEach(walk);
  }
  walk(value);
  const result = Object.create(null);
  for (const { category, name, component } of selected.values()) {
    result[category] ??= Object.create(null);
    result[category][name] = component;
  }
  return result;
}

export function projectPatReference(contract, review) {
  const extension = contract?.["x-dossiermd-pat-v1"];
  if (!extension?.schema?.paths) fail("missing_pat_schema");
  if (extension.base_path !== "/api/v1") fail("invalid_base_path");
  if (review?.schema_version !== 1 || !Array.isArray(review.operations) || !review.operations.length) fail("invalid_review");
  const schema = extension.schema;
  if (owns(schema, "servers")) fail("runtime_url_forbidden");
  const paths = Object.create(null);
  const components = Object.create(null);
  const operations = [];
  const seen = new Set();
  for (const row of review.operations) {
    const { method, path, scope, group, operation_sha256, notes, curl } = row;
    if (!validPath(path)) fail("invalid_review_path");
    if (!["get", "post"].includes(method)) fail("invalid_review_method");
    if (!/^(profile|measurements|records|supplements|events|documents|labs):(read|write)$/.test(scope) || !GROUPS.has(group)) fail("invalid_review_metadata");
    if ((notes !== undefined && (!Array.isArray(notes) || notes.some((note) => typeof note !== "string"))) || (curl !== undefined && typeof curl !== "string")) fail("invalid_review_metadata");
    const key = `${method} ${path}`;
    if (seen.has(key)) fail("duplicate_review", key);
    seen.add(key);
    const item = schema.paths[path];
    if (!owns(item, method)) fail("missing_reviewed_operation", key);
    if (owns(item, "$ref")) fail("invalid_local_ref");
    if (owns(item, "servers")) fail("runtime_url_forbidden");
    const operation = item[method];
    const scopes = extension.scopes?.[`${method.toUpperCase()} ${path}`];
    if (!Array.isArray(scopes) || scopes.length !== 1 || scopes[0] !== scope) fail("review_scope_mismatch", key);
    const path_parameters = item.parameters ?? [];
    const reachable = reachableComponents(schema, { operation, path_parameters });
    const payload = { method, path, path_parameters, scopes, operation, components: reachable };
    const digest = createHash("sha256").update(canonical(payload), "utf8").digest("hex");
    if (digest !== operation_sha256) {
      fail("review_digest_mismatch", `${key}\ncandidate_sha256=${digest} (unapproved; review and hand-edit the review file)\n${canonical(payload)}`);
    }
    const fullPath = extension.base_path + path;
    paths[fullPath] ??= { ...(item.parameters ? { parameters: item.parameters } : {}) };
    paths[fullPath][method] = operation;
    for (const [category, entries] of Object.entries(reachable)) {
      components[category] ??= Object.create(null);
      Object.assign(components[category], entries);
    }
    operations.push({ method, path: fullPath, scope, group, ...(notes ? { notes } : {}), ...(curl ? { curl } : {}) });
  }
  return sorted({ schema_version: 1, base_path: extension.base_path, paths, components, operations });
}

function main() {
  // The caller names the output file (relative to its working directory): this script
  // writes no file of its own choosing.
  const args = process.argv.slice(2);
  const usage = "usage: generate-pat-reference.mjs <output.json> [--check]";
  if (args.length < 1 || args.length > 2 || args[0].startsWith("-") || (args.length === 2 && args[1] !== "--check")) fail(usage);
  const read = (url) => JSON.parse(readFileSync(url, "utf8"));
  const result = projectPatReference(
    read(new URL("../../openapi.json", import.meta.url)),
    read(new URL("../api/pat-v1.reviewed.json", import.meta.url)),
  );
  const output = resolve(args[0]);
  const bytes = JSON.stringify(result, null, 2) + "\n";
  if (args[1] === "--check") {
    if (readFileSync(output, "utf8") !== bytes) fail("stale_reference");
  } else writeFileSync(output, bytes);
  console.log(`PAT reference: ${result.operations.length} reviewed operations`);
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  try { main(); } catch (error) { console.error(error.message); process.exitCode = 1; }
}
