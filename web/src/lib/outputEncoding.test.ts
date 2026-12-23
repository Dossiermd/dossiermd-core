import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";
import { escapeMarkupText } from "./outputEncoding";

type Row = { name: string; input: string; encoded: string; decoded: string };
// Read with JSON.parse, not a JSON import: the vectors hold a lone surrogate (\ud800), which
// JSON.parse accepts and Vite's strict JSON plugin refuses.
const fixture = JSON.parse(
  readFileSync(resolve(process.cwd(), "../tests/fixtures/output_encoding.json"), "utf8"),
) as { markup: Row[] };

describe("escapeMarkupText — shared vectors (twin of markup_text)", () => {
  for (const row of fixture.markup) {
    it(`encodes ${row.name} exactly like the backend and parses back once`, () => {
      expect(escapeMarkupText(row.input)).toBe(row.encoded);
      const doc = new DOMParser().parseFromString(
        `<div xmlns="http://www.w3.org/1999/xhtml">${row.encoded}</div>`,
        "application/xml",
      );
      expect(doc.querySelector("parsererror")).toBeNull();
      expect(doc.documentElement.childElementCount).toBe(0);
      expect(doc.documentElement.textContent).toBe(row.decoded);
    });
  }

  it("never double-escapes when applied once to already-escaped text", () => {
    expect(escapeMarkupText("&amp;")).toBe("&amp;amp;");
  });
});

// --- Frontend producer gate -------------------------------------------------
//
// A guard against accidental NEW HTML sinks in the browser code, not a proof about arbitrary
// dynamic code. Every raw-HTML sink must be a registered producer whose safe category is
// still visible in its own body; React/JSX text is the default safe renderer and needs no
// registration. Diagnostics are `path:qualname:line:REASON`, never source text.

const REPO = resolve(process.cwd(), "..");
// An extension's pages (DM_CLIENT_EXTENSION; vitest.config.ts passes its root) are scanned too,
// with any further files its web/outputEncodingScan.json lists (repository-relative paths).
const EXTENSION = process.env.DM_CLIENT_EXTENSION_ROOT || null;
const EXTENSION_DIR = EXTENSION && relative(REPO, EXTENSION);
const EXTRA_SCAN = EXTENSION ? join(EXTENSION, "web", "outputEncodingScan.json") : null;
const SCANNED_DIRS = [
  "web/src",
  "admin/src",
  "viewer/src",
  "viewer/scripts",
  "viewer/unlock",
  "shared/src",
  ...(EXTENSION_DIR ? [`${EXTENSION_DIR}/web`, `${EXTENSION_DIR}/admin`] : []),
];
const SCANNED_FILES: string[] = EXTRA_SCAN && existsSync(EXTRA_SCAN) ? JSON.parse(readFileSync(EXTRA_SCAN, "utf8")) : [];

/** Registered raw-HTML sinks, the safe category their producer must keep, and how many
 *  sinks it holds: a second sink in a registered function is not covered by the first. */
const HTML_SINKS: Record<string, { category: "dompurify" | "escapeMarkupText"; sinks: number }> = {
  // mammoth/CDA output, sanitised with DOMPurify in the loader before it reaches `loaded.html`.
  "web/src/components/DocumentPreview.tsx:SafeFilePreview": { category: "dompurify", sinks: 1 },
  // The printed ICE sheet: every interpolated value goes through escapeMarkupText (`esc`).
  "web/src/components/EmergencyCard.tsx:EmergencyCard.printCard": { category: "escapeMarkupText", sinks: 1 },
};
const SINK_PROPERTIES = ["innerHTML", "outerHTML", "srcdoc"];
const SINK_ATTRIBUTES = ["innerhtml", "outerhtml", "srcdoc"];
const ACTIVE_BLOB_TYPES = /^(text\/html|application\/xhtml\+xml|image\/svg\+xml)/i;
/** Generated-markup producers (no sink of their own) that must keep the text encoder. */
const MARKUP_PRODUCERS = [
  "web/src/lib/documents.ts:cdaToHtml",
  "viewer/scripts/assemble-fixture-archive.mjs:<module>",
];

export function repositoryFrontendSources(): Map<string, string> {
  const out = new Map<string, string>();
  const walk = (rel: string) => {
    for (const entry of readdirSync(join(REPO, rel), { withFileTypes: true })) {
      const child = `${rel}/${entry.name}`;
      if (entry.isDirectory()) {
        if (entry.name !== "node_modules" && entry.name !== "dist") walk(child);
      } else if (/\.(ts|tsx|mjs|cjs|js|jsx)$/.test(entry.name) && !/\.(test|spec|stories)\.[cm]?[jt]sx?$/.test(entry.name)) {
        out.set(child, readFileSync(join(REPO, child), "utf8"));
      }
    }
  };
  SCANNED_DIRS.filter((rel) => existsSync(join(REPO, rel))).forEach(walk);
  for (const rel of SCANNED_FILES) out.set(rel, readFileSync(join(REPO, rel), "utf8"));
  return out;
}

function nameOf(node: ts.Node): string | null {
  if ((ts.isFunctionDeclaration(node) || ts.isClassDeclaration(node)) && node.name) return node.name.text;
  if (ts.isMethodDeclaration(node) && ts.isIdentifier(node.name)) return node.name.text;
  if (
    ts.isVariableDeclaration(node) &&
    ts.isIdentifier(node.name) &&
    node.initializer &&
    (ts.isArrowFunction(node.initializer) || ts.isFunctionExpression(node.initializer))
  ) {
    return node.name.text;
  }
  return null;
}

/** `partial` is for hand-made maps (mutants); a repository map is complete, so a registered
 *  file missing from it is stale. */
export function frontendEncodingViolations(sources: ReadonlyMap<string, string>, partial = false): string[] {
  const violations: string[] = [];
  const seen = new Map<string, number>();
  // Source text inside each registered producer, to check its safe category is still there.
  const bodies = new Map<string, string>();
  for (const [path, text] of sources) {
    const kind = /\.tsx$/.test(path)
      ? ts.ScriptKind.TSX
      : /\.jsx$/.test(path)
        ? ts.ScriptKind.JSX
        : /\.[cm]?js$/.test(path)
          ? ts.ScriptKind.JS
          : ts.ScriptKind.TS;
    const file = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true, kind);
    const stack: string[] = [];
    const flag = (node: ts.Node, code: string) => {
      const line = file.getLineAndCharacterOfPosition(node.getStart(file)).line + 1;
      violations.push(`${path}:${stack.join(".") || "<module>"}:${line}:${code}`);
    };
    const sink = (node: ts.Node) => {
      const key = `${path}:${stack.join(".") || "<module>"}`;
      const count = (seen.get(key) ?? 0) + 1;
      seen.set(key, count);
      if (!(key in HTML_SINKS) || count > HTML_SINKS[key].sinks) flag(node, "UNENCODED_HTML_SINK");
    };
    const literal = (node: ts.Node | undefined) =>
      node && (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) ? node.text : null;
    const visit = (node: ts.Node) => {
      const name = nameOf(node);
      if (name) stack.push(name);
      const key = `${path}:${stack.join(".") || "<module>"}`;
      if (name && (key in HTML_SINKS || MARKUP_PRODUCERS.includes(key))) bodies.set(key, node.getText(file));
      if (ts.isJsxAttribute(node) && ["dangerouslySetInnerHTML", "srcDoc"].includes(node.name.getText(file))) sink(node);
      // Any assignment operator (`=`, `+=`, …) onto a sink property.
      if (
        ts.isBinaryExpression(node) &&
        node.operatorToken.kind >= ts.SyntaxKind.FirstAssignment &&
        node.operatorToken.kind <= ts.SyntaxKind.LastAssignment &&
        ts.isPropertyAccessExpression(node.left) &&
        SINK_PROPERTIES.includes(node.left.name.text)
      ) {
        sink(node);
      }
      if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression)) {
        const method = node.expression.name.text;
        const target = node.expression.expression.getText(file);
        if (method === "insertAdjacentHTML" || method === "createContextualFragment") sink(node);
        if ((method === "write" || method === "writeln") && /(^|\.)document$/.test(target)) sink(node);
        if (method === "setAttribute" || method === "setAttributeNS") {
          const attribute = literal(node.arguments[method === "setAttribute" ? 0 : 1]);
          // A computed attribute name, a sink attribute or an inline event handler.
          if (attribute === null || SINK_ATTRIBUTES.includes(attribute.toLowerCase()) || /^on/i.test(attribute)) sink(node);
        }
      }
      // `Object.assign(el, { innerHTML })` and any other object literal carrying a sink property.
      if (
        (ts.isPropertyAssignment(node) || ts.isShorthandPropertyAssignment(node)) &&
        SINK_PROPERTIES.includes(node.name.getText(file).replace(/^["']|["']$/g, ""))
      ) {
        sink(node);
      }
      // An active-content Blob (HTML/XHTML/SVG) becomes a navigable document once given a URL.
      if (ts.isNewExpression(node) && node.expression.getText(file) === "Blob") {
        const options = node.arguments?.[1];
        if (options && ts.isObjectLiteralExpression(options)) {
          for (const property of options.properties) {
            if (ts.isPropertyAssignment(property) && property.name.getText(file) === "type") {
              // Judge every literal the type can take; a type with no literal at all is unresolved.
              const literals: string[] = [];
              const collect = (n: ts.Node) => {
                const text = literal(n);
                if (text !== null) literals.push(text);
                ts.forEachChild(n, collect);
              };
              collect(property.initializer);
              if (literals.length === 0 || literals.some((t) => ACTIVE_BLOB_TYPES.test(t))) sink(node);
            }
          }
        }
      }
      // Unresolved dynamic access to a sink property is refused too.
      if (
        ts.isElementAccessExpression(node) &&
        ts.isStringLiteral(node.argumentExpression) &&
        [...SINK_PROPERTIES, "insertAdjacentHTML"].includes(node.argumentExpression.text)
      ) {
        sink(node);
      }
      ts.forEachChild(node, visit);
      if (name) stack.pop();
    };
    visit(file);
    for (const key of MARKUP_PRODUCERS) if (key === `${path}:<module>`) bodies.set(key, text);
  }
  const keep = (key: string, needle: RegExp) => {
    const [path, qualname] = key.split(":");
    if (!sources.has(path)) {
      if (!partial) violations.push(`${key}:0:STALE_REGISTRATION`);
      return;
    }
    const body = bodies.get(key);
    if (body === undefined) violations.push(`${key}:0:STALE_REGISTRATION`);
    else if (!needle.test(body)) violations.push(`${path}:${qualname}:0:ENCODER_REMOVED`);
  };
  for (const [key, { category }] of Object.entries(HTML_SINKS)) {
    if (sources.has(key.split(":")[0]) && !seen.has(key)) violations.push(`${key}:0:STALE_REGISTRATION`);
    keep(key, category === "dompurify" ? /loaded\.html/ : /escapeMarkupText/);
  }
  // The DOMPurify category also needs the sanitiser in the same file.
  const preview = sources.get("web/src/components/DocumentPreview.tsx");
  if (preview !== undefined && !/DOMPurify\.sanitize\(/.test(preview)) {
    violations.push("web/src/components/DocumentPreview.tsx:SafeFilePreview:0:ENCODER_REMOVED");
  }
  for (const key of MARKUP_PRODUCERS) keep(key, /escapeMarkupText/);
  return violations;
}

describe("frontend producer gate", { timeout: 120_000 }, () => {
  const sources = repositoryFrontendSources();

  it("finds no unregistered raw-HTML sink in the repository", () => {
    expect(frontendEncodingViolations(sources)).toEqual([]);
  });

  it.skipIf(!EXTENSION_DIR)("the extension's support page HTML sink is rejected", () => {
    const path = `${EXTENSION_DIR}/admin/pages/SupportPage.tsx`;
    const original = sources.get(path) ?? "";
    const safe = `<p className="mt-1 whitespace-pre-wrap text-sm">{m.body}</p>`;
    const mutated = original.replace(safe, `<p dangerouslySetInnerHTML={{ __html: m.body }} />`);
    expect(mutated).not.toBe(original);
    const line = original.slice(0, original.indexOf(safe)).split("\n").length;
    expect(frontendEncodingViolations(new Map([...sources, [path, mutated]]))).toEqual([
      `${path}:TicketPanel:${line}:UNENCODED_HTML_SINK`,
    ]);
    expect(frontendEncodingViolations(new Map([...sources, [path, original]]))).toEqual([]);
  });

  it.each([
    ["el.innerHTML += value", "UNENCODED_HTML_SINK"],
    ["el.srcdoc = value", "UNENCODED_HTML_SINK"],
    ['el.setAttribute("srcdoc", value)', "UNENCODED_HTML_SINK"],
    ['el.setAttribute("innerHTML", value)', "UNENCODED_HTML_SINK"],
    ['el.setAttribute("onclick", value)', "UNENCODED_HTML_SINK"],
    ["el.setAttribute(value, value)", "UNENCODED_HTML_SINK"],
    ["Object.assign(el, { innerHTML: value })", "UNENCODED_HTML_SINK"],
    ['URL.createObjectURL(new Blob([value], { type: "text/html" }))', "UNENCODED_HTML_SINK"],
    ["URL.createObjectURL(new Blob([value], { type: value }))", "UNENCODED_HTML_SINK"],
    ["el.innerHTML = value", "UNENCODED_HTML_SINK"],
    ["el.outerHTML = value", "UNENCODED_HTML_SINK"],
    ['el.insertAdjacentHTML("beforeend", value)', "UNENCODED_HTML_SINK"],
    ["window.open().document.write(value)", "UNENCODED_HTML_SINK"],
    ['el["innerHTML"] = value', "UNENCODED_HTML_SINK"],
  ])("a new TS sink `%s` is rejected", (statement, code) => {
    const path = "web/src/lib/newOutput.ts";
    const source = `export function emit(el: HTMLElement, value: string) {\n  ${statement};\n}\n`;
    expect(frontendEncodingViolations(new Map([[path, source]]), true)).toEqual([`${path}:emit:2:${code}`]);
  });

  it("a registered producer that drops its encoder is rejected", () => {
    const card = "web/src/components/EmergencyCard.tsx";
    const cda = "web/src/lib/documents.ts";
    const preview = "web/src/components/DocumentPreview.tsx";
    const mutations: [string, string, string][] = [
      [card, "const esc = escapeMarkupText;", "const esc = (x: string) => x;"],
      [cda, "const esc = escapeMarkupText;", "const esc = (x: string) => x;"],
      [preview, "DOMPurify.sanitize(", "String("],
    ];
    for (const [path, from, to] of mutations) {
      const original = sources.get(path) ?? "";
      const mutated = original.split(from).join(to);
      expect(mutated).not.toBe(original);
      const found = frontendEncodingViolations(new Map([...sources, [path, mutated]]));
      expect(found.length).toBeGreaterThan(0);
      expect(found.every((v) => v.startsWith(`${path}:`) && v.endsWith(":ENCODER_REMOVED"))).toBe(true);
    }
  });

  it("a renamed registered producer leaves a stale registration", () => {
    const path = "web/src/lib/documents.ts";
    const mutated = (sources.get(path) ?? "").replace("export function cdaToHtml(", "export function cdaToMarkup(");
    expect(frontendEncodingViolations(new Map([...sources, [path, mutated]]))).toContain(
      `${path}:cdaToHtml:0:STALE_REGISTRATION`,
    );
  });

  it.each([
    ["web/src/lib/newOutput.js", "export function emit(el, value) {\n  el.innerHTML = value;\n}\n"],
    ["web/src/lib/newOutput.cjs", "function emit(el, value) {\n  el.innerHTML = value;\n}\n"],
    ["web/src/components/New.jsx", "export function emit({ v }) {\n  return <p dangerouslySetInnerHTML={{ __html: v }} />;\n}\n"],
    ["shared/src/newOutput.ts", "export function emit(el: HTMLElement, v: string) {\n  el.innerHTML = v;\n}\n"],
  ])("a sink in %s is scanned", (path, source) => {
    expect(frontendEncodingViolations(new Map([[path, source]]), true)).toEqual([`${path}:emit:2:UNENCODED_HTML_SINK`]);
  });

  it("the repository map includes shared/src and plain JS files", () => {
    expect([...sources.keys()].some((k) => k.startsWith("shared/src/"))).toBe(true);
    expect([...sources.keys()].some((k) => /\.(mjs|js|cjs)$/.test(k))).toBe(true);
  });

  it("a second sink inside a registered producer is rejected", () => {
    const path = "web/src/components/EmergencyCard.tsx";
    const original = sources.get(path) ?? "";
    const mutated = original.replace("w.document.write(html);", "w.document.write(html);\n      w.document.write(html);");
    expect(mutated).not.toBe(original);
    const found = frontendEncodingViolations(new Map([...sources, [path, mutated]]));
    expect(found).toHaveLength(1);
    expect(found[0]).toMatch(new RegExp(`^${path}:EmergencyCard\\.printCard:\\d+:UNENCODED_HTML_SINK$`));
  });

  it("a registered file missing from a complete map is stale", () => {
    for (const [path, qualname] of [
      ["web/src/lib/documents.ts", "cdaToHtml"],
      ["web/src/components/DocumentPreview.tsx", "SafeFilePreview"],
    ]) {
      const reduced = new Map([...sources].filter(([k]) => k !== path));
      expect(frontendEncodingViolations(reduced)).toContain(`${path}:${qualname}:0:STALE_REGISTRATION`);
      expect(frontendEncodingViolations(reduced, true).some((v) => v.startsWith(`${path}:`))).toBe(false);
    }
  });

  it("React text renderers are not sinks", () => {
    const source = "export function Bubble({ body }: { body: string }) {\n  return <p>{body}</p>;\n}\n";
    expect(frontendEncodingViolations(new Map([["web/src/components/Bubble.tsx", source]]), true)).toEqual([]);
  });
});
