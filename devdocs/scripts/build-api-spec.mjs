#!/usr/bin/env node
// Builds the OpenAPI document behind the HTTP API reference (./docs/reference/api/).
//
// Source: the root openapi.json, which embeds the public /api/v1 schema and each operation's
// required scope under `x-dossiermd-pat-v1` (scripts/export_openapi.py). The operations and
// their reviewed notes go through the projection in ./generate-pat-reference.mjs, so every copy
// of the reference shares one review gate: an operation whose schema changed since its notes
// were reviewed fails this build until a person re-reviews ../api/pat-v1.reviewed.json.
//
// On top of the projection this script:
//   - adds a placeholder server, because every install has its own address
//   - replaces the `authorization` header parameter with a bearer-token security scheme
//     carrying the operation's scope
//   - documents the real error shape, {"error": {"code", "message"}}, instead of FastAPI's
//     generated validation-error schema, which /api/v1 never returns
//   - groups operations under readable tags and adds the reviewed notes to each description
//   - checks every string against the public-safety rules in prose-rules.mjs
//
// Usage: node scripts/build-api-spec.mjs   (from devdocs/, or `npm run gen:api`)
// Writes static/api/dossiermd-api-v1.json, which the site also offers as a download.

import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { projectPatReference } from "./generate-pat-reference.mjs";
import { SAFETY_RULES } from "./prose-rules.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const repo = join(here, "..", "..");
const out = join(here, "..", "static", "api", "dossiermd-api-v1.json");

const contract = JSON.parse(readFileSync(join(repo, "openapi.json"), "utf8"));
const review = JSON.parse(readFileSync(join(here, "..", "api", "pat-v1.reviewed.json"), "utf8"));
const projected = projectPatReference(contract, review);
const source = contract["x-dossiermd-pat-v1"].schema;

const TAGS = [
  ["core", "Token and people", "Check what a token can do, and list the people in its family."],
  ["measurements", "Measurements", "Read and add readings such as weight, blood pressure and glucose."],
  ["records", "Records", "Read conditions, allergies, procedures and other health records."],
  ["supplements", "Medications and supplements", "Read the regimen and log a dose."],
  ["events", "Calendar events", "Read and add appointments, tests and reminders."],
  ["documents", "Documents", "List, download and upload documents."],
  ["labs", "Lab results", "Read lab panels and their results."],
];
const tagName = Object.fromEntries(TAGS.map(([group, name]) => [group, name]));

const ERROR_SCHEMA = {
  type: "object",
  title: "ApiError",
  description: "Every /api/v1 refusal has this shape. `code` is stable; `message` is for people.",
  required: ["error"],
  properties: {
    error: {
      type: "object",
      required: ["code", "message"],
      properties: {
        code: { type: "string", examples: ["validation_error"] },
        message: { type: "string" },
      },
    },
  },
};
const errorResponse = (description) => ({
  description,
  content: { "application/json": { schema: { $ref: "#/components/schemas/ApiError" } } },
});
const COMMON_ERRORS = {
  401: errorResponse("The token is missing, invalid, expired or revoked (`unauthorized`)."),
  403: errorResponse("The token does not hold the scope this operation needs (`forbidden`)."),
  404: errorResponse(
    "Not found (`not_found`). Also returned when the operator has switched the public API, or the feature behind this operation, off for the family.",
  ),
  428: errorResponse(
    "The server could not open a zero-standing-key family for this request. `code` says why: `vault_pending_batches`, `vault_key_epoch_mismatch` or `vault_locked`.",
  ),
  429: {
    ...errorResponse(
      "Too many requests for this token (`rate_limited`). Wait for the number of seconds in `Retry-After`.",
    ),
    headers: { "Retry-After": { schema: { type: "integer" }, description: "Seconds to wait." } },
  },
};

// Page titles. The generated summaries come from function names ("List Supplements V1").
const TITLES = {
  "get /api/v1/whoami": "Check a token",
  "get /api/v1/members": "List people",
  "get /api/v1/measurements": "List measurements",
  "get /api/v1/measurements/latest": "Latest reading of each series",
  "post /api/v1/measurements": "Add a measurement",
  "post /api/v1/measurements/batch": "Add measurements in bulk",
  "get /api/v1/records": "List records",
  "get /api/v1/supplements": "List medications and supplements",
  "post /api/v1/supplements/{supplement_id}/log": "Log a dose",
  "get /api/v1/events": "List events",
  "post /api/v1/events": "Add an event",
  "get /api/v1/documents": "List documents",
  "get /api/v1/documents/{document_id}/content": "Download a document",
  "post /api/v1/documents": "Upload a document",
  "get /api/v1/labs": "List lab panels",
};

// Docstrings are written for contributors. Drop what only makes sense inside the repository
// (design-spec citations, twin file lists, storage details) and turn RST ``code`` into `code`.
function tidy(text) {
  return text
    .replace(/\s*\(spec \d{4}-\d{2}-\d{2}[^)]*\)/g, "")
    .replace(/\s*TWIN:[^]*?(?:\.(?=\s|$)|$)/g, "")
    .replace(/\s*[^.]*native_enum[^.]*\./g, "")
    .replace(/``([^`]+)``/g, "`$1`")
    .trim();
}
function tidyAll(node) {
  if (Array.isArray(node)) return node.map(tidyAll);
  if (!node || typeof node !== "object") return node;
  return nullable(
    Object.fromEntries(
      Object.entries(node).map(([k, v]) => [k, k === "description" && typeof v === "string" ? tidy(v) : tidyAll(v)]),
    ),
  );
}

// FastAPI writes an optional field as `anyOf: [{type: "string"}, {type: "null"}]`, which the
// reference shows as "object". Fold that into OpenAPI 3.1's `type: ["string", "null"]` when the
// other branch is a plain typed schema; references and unions stay as they are.
function nullable(schema) {
  const branches = schema.anyOf;
  if (!Array.isArray(branches) || branches.length !== 2) return schema;
  const nil = branches.findIndex((b) => b.type === "null" && Object.keys(b).length === 1);
  const other = branches[1 - nil];
  if (nil < 0 || typeof other.type !== "string" || other.$ref || other.anyOf) return schema;
  const { anyOf, ...rest } = schema;
  return { ...other, ...rest, type: [other.type, "null"] };
}

const order = new Map(projected.operations.map((op) => [`${op.method} ${op.path}`, op]));
const paths = {};
let position = 0;
for (const [path, item] of Object.entries(projected.paths)) {
  paths[path] = {};
  if (item.parameters) paths[path].parameters = item.parameters;
  for (const method of ["get", "post"]) {
    if (!item[method]) continue;
    const key = `${method} ${path}`;
    const meta = order.get(key);
    const op = tidyAll(structuredClone(item[method]));
    if (!TITLES[key]) throw new Error(`No title for ${key}: add one to TITLES`);
    op.summary = TITLES[key];
    // The page URL comes from the operation id; FastAPI's ("whoami_whoami_get") make poor URLs.
    op.operationId = TITLES[key].toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    op.parameters = (op.parameters ?? []).filter(
      (p) => !(p.in === "header" && p.name.toLowerCase() === "authorization"),
    );
    if (!op.parameters.length) delete op.parameters;
    op.tags = [tagName[meta.group]];
    op.security = [{ personalAccessToken: [meta.scope] }];
    // The download's 200 response is corrected below, so its note about the generated
    // JSON schema no longer applies.
    const notes = (meta.notes ?? []).map((n) => n.replace(/\s*The generated 200 application\/json schema[^.]*\./, ""));
    op.description = [op.description, ...notes, `Requires the \`${meta.scope}\` scope.`]
      .filter(Boolean)
      .join("\n\n");
    for (const [status, response] of Object.entries(op.responses)) {
      const ref = response.content?.["application/json"]?.schema?.$ref;
      if (ref === "#/components/schemas/HTTPValidationError") {
        op.responses[status] = errorResponse(
          "The request failed validation (`validation_error`). The message names each failing field, never the value sent.",
        );
      }
    }
    if (method === "get" && path === "/api/v1/documents/{document_id}/content") {
      // The generated schema says JSON; the endpoint returns the stored file.
      op.responses["200"] = {
        description: "The file, with its stored content type and an attachment disposition.",
        content: { "application/octet-stream": { schema: { type: "string", format: "binary" } } },
      };
    }
    for (const [status, response] of Object.entries(COMMON_ERRORS)) op.responses[status] ??= response;
    // Order within a tag follows the reviewed file, not the alphabetical path order.
    op["x-position"] = projected.operations.indexOf(meta) + 1;
    position += 1;
    paths[path][method] = op;
  }
}

const schemas = tidyAll({ ...projected.components.schemas });
delete schemas.HTTPValidationError;
delete schemas.ValidationError;
schemas.ApiError = ERROR_SCHEMA;

const spec = {
  openapi: source.openapi,
  info: {
    title: "DossierMD API",
    version: source.info.version,
    description: [
      "The public HTTP API for scripts and tools that work with your own DossierMD data.",
      "Every request is made with a personal access token. A token belongs to one family and carries a fixed set of scopes. Each operation below lists the scope it needs.",
      "Responses carry `Cache-Control: no-store` and the `X-RateLimit-Limit`, `X-RateLimit-Remaining` and `X-RateLimit-Reset` headers.",
    ].join("\n\n"),
  },
  servers: [
    {
      url: "https://{host}",
      description: "Your DossierMD server",
      variables: { host: { default: "dossiermd.example.com", description: "The address of your server." } },
    },
  ],
  security: [{ personalAccessToken: [] }],
  tags: TAGS.map(([, name, description]) => ({ name, description })),
  paths,
  components: {
    schemas,
    securitySchemes: {
      personalAccessToken: {
        type: "http",
        scheme: "bearer",
        bearerFormat: "dmk_…",
        description:
          "A personal access token. Create one in the web app under Settings → Advanced → Developer, or in the Android or iOS app under Settings → Advanced → API keys. Send it as `Authorization: Bearer dmk_…`. The token is shown once.",
      },
    },
  },
};

// Public-safety check over every string in the document (descriptions come from docstrings).
const problems = [];
(function walk(node, at) {
  if (typeof node === "string") {
    for (const [re, why] of SAFETY_RULES) if (re.test(node)) problems.push(`${at}: ${why}: ${node.match(re)[0]}`);
  } else if (node && typeof node === "object") {
    for (const [k, v] of Object.entries(node)) walk(v, `${at}/${k}`);
  }
})(spec, "#");
if (problems.length) {
  console.error(`API spec failed the public-safety check:\n  ${problems.join("\n  ")}`);
  process.exit(1);
}

mkdirSync(dirname(out), { recursive: true });
writeFileSync(out, JSON.stringify(spec, null, 2) + "\n");
console.log(`API spec: ${position} operations, ${Object.keys(schemas).length} schemas → static/api/dossiermd-api-v1.json`);
