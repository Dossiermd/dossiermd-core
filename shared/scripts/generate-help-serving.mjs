import { existsSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { dirname, isAbsolute, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const sharedRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const slugPattern = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

function parse(file) {
  const source = ts.createSourceFile(file, readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true);
  if (source.parseDiagnostics.length) throw new Error(`Invalid help syntax: ${file}`);
  return source;
}

function requireStaticUses(source, name, allowed) {
  function visit(node) {
    if (ts.isIdentifier(node) && node.text === name && !allowed.has(node)) {
      throw new Error(`Unsupported dynamic use of ${name} in ${source.fileName}`);
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
}

function exportedArray(source, name) {
  const matches = source.statements.filter(ts.isVariableStatement).flatMap((statement) =>
    statement.declarationList.declarations
      .filter((declaration) => ts.isIdentifier(declaration.name) && declaration.name.text === name)
      .map((declaration) => ({ statement, declaration })));
  if (matches.length !== 1) throw new Error(`Expected one exported const ${name} array in ${source.fileName}`);
  const { statement, declaration } = matches[0];
  if (!(statement.declarationList.flags & ts.NodeFlags.Const)
      || !statement.modifiers?.some((modifier) => modifier.kind === ts.SyntaxKind.ExportKeyword)
      || !declaration.initializer || !ts.isArrayLiteralExpression(declaration.initializer)) {
    throw new Error(`Unsupported ${name} declaration in ${source.fileName}`);
  }
  requireStaticUses(source, name, new Set([declaration.name]));
  return declaration.initializer;
}

/** Read syntax only. root is the shared package directory, never a client build root. */
export function readHelpSlugs(root) {
  const content = realpathSync(join(root, "src/help/content"));
  const source = parse(join(content, "index.ts"));
  const imports = new Map();
  for (const statement of source.statements.filter(ts.isImportDeclaration)) {
    const bindings = statement.importClause?.namedBindings;
    if (statement.importClause?.isTypeOnly || !bindings || !ts.isNamedImports(bindings)) continue;
    for (const binding of bindings.elements) {
      if (!binding.isTypeOnly && (binding.propertyName?.text ?? binding.name.text) === "articles") {
        imports.set(binding.name.text, { specifier: statement.moduleSpecifier.text, binding });
      }
    }
  }
  const slugs = [];
  const entries = exportedArray(source, "ARTICLES").elements;
  for (const entry of entries) {
    if (!ts.isSpreadElement(entry) || !ts.isIdentifier(entry.expression)) {
      throw new Error("ARTICLES must contain only spreads of imported articles arrays");
    }
    const imported = imports.get(entry.expression.text);
    const specifier = imported?.specifier;
    if (!specifier?.startsWith("./")) throw new Error("Help arrays must be local named articles imports");
    requireStaticUses(source, entry.expression.text, new Set([
      imported.binding.name, imported.binding.propertyName,
      ...entries.filter(ts.isSpreadElement).map((spread) => spread.expression),
    ]));
    const base = resolve(content, specifier);
    const candidates = [base, `${base}.tsx`, `${base}.ts`].filter(existsSync);
    if (candidates.length !== 1) throw new Error(`Missing or ambiguous help module: ${specifier}`);
    const file = realpathSync(candidates[0]);
    const local = relative(content, file);
    if (isAbsolute(local) || local.startsWith("..") || !/\.tsx?$/.test(file)) {
      throw new Error("Help modules must stay below the canonical content directory");
    }
    for (const article of exportedArray(parse(file), "articles").elements) {
      if (!ts.isObjectLiteralExpression(article)
          || article.properties.some((property) => ts.isSpreadAssignment(property)
            || (property.name && ts.isComputedPropertyName(property.name)))) {
        throw new Error(`Help articles must be literal objects without spreads/computed keys: ${file}`);
      }
      const properties = article.properties.filter((property) => property.name?.text === "slug");
      const property = properties[0];
      if (properties.length !== 1 || !ts.isPropertyAssignment(property) || !ts.isStringLiteral(property.initializer)) {
        throw new Error(`Expected one literal slug per help article: ${file}`);
      }
      const slug = property.initializer.text;
      if (!slugPattern.test(slug) || slugs.includes(slug)) throw new Error(`Invalid or duplicate help slug: ${slug}`);
      slugs.push(slug);
    }
  }
  return slugs.sort();
}

/** Match only literal or once-encoded unreserved slug characters in the ORIGINAL URI.
 * This avoids trusting Caddy's decoded/cleaned path for article existence. */
export function renderHelpRules(slugs) {
  if (slugs.some((slug) => !slugPattern.test(slug)) || new Set(slugs).size !== slugs.length) {
    throw new Error("Invalid help slugs");
  }
  const sorted = [...slugs].sort();
  // An empty manifest still has the /help landing page, but no article alternatives.
  const literal = sorted.length ? sorted.join("|") : "a^";
  const encoded = sorted.length ? sorted.map((slug) => [...slug].map((char) => {
    const hex = char.charCodeAt(0).toString(16).replace(/[a-f]/g, (letter) => `[${letter}${letter.toUpperCase()}]`);
    return `(?:${char}|%${hex})`;
  }).join("")).join("|") : "a^";
  return `# Generated by shared/scripts/generate-help-serving.mjs; do not edit.
# Import inside the patient route before SPA fallback, after the docs and API route classification.
# args[0] is the matching patient dist root; patient_html_headers is defined beside it.
(patient_help) {
\t@help_redirect expression \`{http.request.orig_uri}.matches('^/help(?:/|/(?:${literal})/)([?].*)?$')\`
\troute @help_redirect {
\t\timport patient_html_headers
\t\theader Cache-Control "no-store"
\t\turi strip_suffix /
\t\tredir {uri} 308
\t}
\t@help_missing expression \`{http.request.orig_uri}.startsWith('/help/') && !{http.request.orig_uri}.matches('^/help/(?:${encoded})([?].*)?$')\`
\troute @help_missing {
\t\troot * {args[0]}
\t\timport patient_html_headers
\t\theader Cache-Control "no-store"
\t\trewrite * /help-404.html
\t\tfile_server {
\t\t\tstatus 404
\t\t\tdisable_canonical_uris
\t\t}
\t}
}
`;
}

/** Shared by CLI and Vite. A check recomputes provenance; it never repairs drift. */
export function helpServingArtifacts(root = sharedRoot, write = false) {
  const slugs = readHelpSlugs(root);
  const artifacts = {
    "help-slugs.json": `${JSON.stringify({ schema_version: 1, slugs }, null, 2)}\n`,
    "help-paths.caddy": renderHelpRules(slugs),
  };
  if (write) mkdirSync(join(root, "generated"), { recursive: true });
  for (const [name, bytes] of Object.entries(artifacts)) {
    const file = join(root, "generated", name);
    if (write) writeFileSync(file, bytes);
    else if (!existsSync(file) || readFileSync(file, "utf8") !== bytes) {
      throw new Error(`Stale help artifact ${name}; run node shared/scripts/generate-help-serving.mjs --write`);
    }
  }
  return artifacts;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    if (process.argv.length !== 3 || !["--write", "--check"].includes(process.argv[2])) {
      throw new Error("Usage: node shared/scripts/generate-help-serving.mjs --write|--check");
    }
    helpServingArtifacts(sharedRoot, process.argv[2] === "--write");
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
