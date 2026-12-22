/** Test-only create inventory. No production/viewer imports. Identities use declarations,
 * never line numbers. The checked-in classifications are reviewed independently. */
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import ts from "typescript";

export type SourceFiles = Record<string, string>;
export type Operation = { platform: string; adapter: string; method: string; path: string; mode?: string; file?: string; kind?: string; reason?: string; receiptScope?: string };
export type Site = { id: string; platform: string; file: string; scope: string; operation: string; ordinal: number; adapter: string; mode?: string; primitive?: string; presenter?: string; testCaseId?: string; reason?: string; editor?: string; presentation?: string; editors?: string[] };
export type CoverageManifest = { operations: Operation[]; sites: Site[] };
const modes = new Set(["form", "queue", "batch", "absolute", "read", "protocol", "headless", "local-only"]);
const adopted = new Set(["form", "queue", "batch"]);
// The client extension's web folder (vitest.config.ts passes its root), repository-relative. Its
// formWriteSites.json names, under "transports", the files that call the extension's routes.
const extensionRoot = process.env.DM_CLIENT_EXTENSION_ROOT;
const extensionWeb = extensionRoot ? `${relative(join(import.meta.dirname, "..", "..", ".."), extensionRoot)}/web` : null;
const extensionOverlay = extensionRoot ? join(extensionRoot, "web", "formWriteSites.json") : null;
const extensionTransports: string[] = extensionOverlay && existsSync(extensionOverlay)
  ? ((JSON.parse(readFileSync(extensionOverlay, "utf8")) as {transports?: string[]}).transports ?? []).map((file) => `${extensionWeb}/${file}`)
  : [];
const transports = new Set(["web/src/lib/api.ts", ...extensionTransports, "android/app/src/main/java/com/dossiermd/data/ApiService.kt", "ios/DossierMD/Data/ApiService.swift"]);
export const normalizePath = (path: string) => ("/" + path.replace(/^\//, "")).replace(/\$\{[^}]*\}|\{[^}]*\}|\\\(p\([^)]*\)\)/g, "{}").split("?")[0];
const platformOf = (file: string) => file.startsWith("web/") || (extensionWeb !== null && file.startsWith(`${extensionWeb}/`)) ? "web" : file.startsWith("android/") ? "android" : file.startsWith("ios/") ? "ios" : "backend";

export function loadCreateSources(root: string): SourceFiles {
  const result: SourceFiles = {};
  function walk(dir: string) {
    for (const entry of readdirSync(join(root, dir), {withFileTypes: true})) {
      const file = `${dir}/${entry.name}`;
      if (entry.isDirectory()) walk(file);
      else if (/\.(tsx?|kt|swift|py)$/.test(file) && !/\.(test|stories|gen)\./.test(file) && !file.startsWith("web/src/test/") && !file.endsWith("/stories.test.tsx")) result[file] = readFileSync(join(root, file), "utf8");
    }
  }
  // The extension's web pages, when one is built in.
  for (const dir of ["web/src", ...(extensionWeb ? [extensionWeb] : []), "android/app/src/main", "android/wear/src/main", "ios/DossierMD", "ios/DossierMDWidgets", "ios/DossierMDWidgetsShared", "app/api"]) {
    try { walk(dir); } catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
  }
  return result;
}

type Declaration = {name: string; start: number; end: number; code: string; container?: boolean; parameters?: string[]};
type Call = {name: string; start: number; code: string; scope: Declaration; host?: boolean; method?: string; path?: string; receiver?: string; keyed?: boolean; owned?: boolean; snapshotParam?: string};
type Token = {value: string; start: number; end: number; quoted: boolean};
/** Balanced native reader: comments and quoted literals are tokens, never executable calls. */
function tokens(source: string): Token[] {
  const result: Token[] = [];
  const re = /\/\*[\s\S]*?\*\/|\/\/[^\n]*|"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[A-Za-z_][\w]*|[^\s]/g;
  for (const m of source.matchAll(re)) {
    if (m[0].startsWith("//") || m[0].startsWith("/*")) continue;
    result.push({value: m[0], start: m.index!, end: m.index! + m[0].length, quoted: /^["']/.test(m[0])});
  }
  return result;
}
function matching(t: Token[], index: number): number {
  const pairs: Record<string, string> = {"(": ")", "{": "}", "[": "]"};
  const close = pairs[t[index]?.value];
  if (!close) return index;
  let depth = 1;
  for (let j = index + 1; j < t.length; j++) {
    if (t[j].quoted) continue;
    if (t[j].value === t[index].value) depth++;
    if (t[j].value === close && --depth === 0) return j;
    // Only decrement for a matching closer.
    if (t[j].value !== close) continue;
  }
  return t.length - 1;
}
function argumentsOf(t: Token[], open = t.findIndex(token => token.value === "(")): Token[][] {
  if (open < 0) return [];
  const close = matching(t, open), args: Token[][] = [];
  let start = open + 1;
  for (let i = start; i <= close; i++) {
    if (i === close || t[i].value === ",") { if (i > start) args.push(t.slice(start, i)); start = i + 1; }
    else if (["(", "{", "["].includes(t[i].value)) i = matching(t, i);
  }
  return args;
}
function nativeRead(source: string) {
  const t = tokens(source), declarations: Declaration[] = [];
  for (let i = 0; i < t.length; i++) {
    if (!["fun", "func", "struct", "class"].includes(t[i].value)) continue;
    const name = t[i+1]?.value;
    let j = i + 2;
    for (; j < t.length && !["{", "=", "fun", "func", "@"].includes(t[j].value); j++) if (t[j].value === "(") j = matching(t, j);
    let end = t[j]?.value === "{" ? t[matching(t, j)].end : t[j-1]?.end;
    if (t[j]?.value === "=") {
      // Kotlin expression bodies can span a call AND its trailing sender lambda.
      let k = j + 1;
      for (; k < t.length; k++) {
        if (["(", "[", "{"].includes(t[k].value)) k = matching(t, k);
        end = t[k].end;
        if (!t[k+1] || source.slice(end, t[k+1].start).includes("\n") && ![".", "?", "{"].includes(t[k+1].value)) break;
      }
    }
    declarations.push({name, start: t[i].start, end, code: source.slice(t[i].start, end), container: ["class", "struct"].includes(t[i].value)});
  }
  // Native sender contracts: Android FormWriteState.runKeyed's second (`write`)
  // argument; iOS UI/WriteSubmit.swift runFormWrite's write closure. Kotlin's
  // trailing onSuccess lambda must never confer ownership on a create.
  const senders: {start: number; end: number; parameter?: string}[] = [];
  for (let i = 0; i < t.length; i++) {
    if (t[i].quoted || !["runKeyed", "runFormWrite"].includes(t[i].value) || t[i+1]?.value !== "(" || ["fun", "func"].includes(t[i-1]?.value)) continue;
    const args = argumentsOf(t, i + 1);
    let body: Token[] | undefined;
    if (t[i].value === "runKeyed") {
      const named = args.find(arg => arg[0]?.value === "write" && arg[1]?.value === "=");
      body = named ? named.slice(2) : args[1];
    } else {
      body = args.find(arg => arg[0]?.value === "{");
      const trailing = matching(t, i + 1) + 1;
      if (!body && t[trailing]?.value === "{") body = t.slice(trailing, matching(t, trailing) + 1);
    }
    if (body?.[0]?.value === "{") senders.push({start: body[0].start, end: body[matching(body, 0)].end,
      parameter: ["in", "-"].includes(body[2]?.value) ? body[1]?.value : undefined});
  }
  const calls: Call[] = [];
  for (let i = 0; i + 1 < t.length; i++) {
    if (t[i].quoted || t[i].value === "init" || !/^[A-Za-z_]\w*$/.test(t[i].value) || t[i+1].value !== "(" || ["fun", "func", "class", "struct", "@"].includes(t[i-1]?.value)) continue;
    const scope = declarations.filter(d => d.start <= t[i].start && d.end >= t[i].end).sort((a,b) => b.start-a.start)[0] ?? {name: "<module>", start: 0, end: source.length, code: source};
    let receiver = i - 2;
    while (["!", "?"].includes(t[receiver]?.value)) receiver--;
    const sender = senders.find(sender => sender.start >= scope.start && sender.start < t[i].start && sender.end > t[i].end);
    const owned = !!sender;
    const close = matching(t, i + 1);
    const end = t[close + 1]?.value === "{" ? matching(t, close + 1) : close;
    calls.push({name: t[i].value, start: t[i].start, code: source.slice(t[i].start, t[end].end), scope, owned, snapshotParam: sender?.parameter, receiver: t[i-1]?.value === "." ? t[receiver]?.value : undefined});
  }
  return {calls, declarations, tokens: t, imports: new Map<string, {path: string; name: string}>()};
}
function webRead(file: string, source: string) {
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const calls: Call[] = [], declarations: Declaration[] = [];
  const aliases: {name: string; target: string; start: number; end: number}[] = [];
  const imports = new Map<string, {path: string; name: string}>();
  // A page App.tsx loads on first visit is an import too: const X = lazyPage(() => import("path").then((m) => m.Y));
  for (const [, name, path, target] of source.matchAll(/^const (\w+) = lazyPage\(\(\) => import\("([^"]+)"\)\.then\(\(m\) => m\.(\w+)\)\);$/gm)) imports.set(name, {path, name: target});
  for (const node of sf.statements) {
    if (!ts.isImportDeclaration(node) || !ts.isStringLiteral(node.moduleSpecifier)) continue;
    const bindings = node.importClause?.namedBindings;
    if (bindings && ts.isNamedImports(bindings)) for (const binding of bindings.elements) imports.set(binding.name.text, {path: node.moduleSpecifier.text, name: binding.propertyName?.text ?? binding.name.text});
    if (node.importClause?.name) imports.set(node.importClause.name.text, {path: node.moduleSpecifier.text, name: node.importClause.name.text});
  }
  const module = {name: "<module>", start: 0, end: source.length, code: source};
  function walk(node: ts.Node, scope: Declaration) {
    if (ts.isVariableDeclaration(node) && node.initializer) {
      let container: ts.Node = node;
      while (container.parent && !ts.isBlock(container) && !ts.isSourceFile(container)) container = container.parent;
      const bind = (name: string, target: string) => aliases.push({name, target, start: container.getStart(sf), end: container.end});
      if (ts.isIdentifier(node.name) && ts.isPropertyAccessExpression(node.initializer)) bind(node.name.text, node.initializer.name.text);
      if (ts.isObjectBindingPattern(node.name)) for (const binding of node.name.elements) {
        if (ts.isIdentifier(binding.name) && !binding.dotDotDotToken) bind(binding.name.text, binding.propertyName?.getText(sf).replace(/^["']|["']$/g, "") ?? binding.name.text);
      }
    }
    if ((ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node) || ts.isVariableDeclaration(node) || ts.isPropertyAssignment(node)) && node.name && (ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node) || (node.initializer && (ts.isArrowFunction(node.initializer) || ts.isFunctionExpression(node.initializer))))) {
      const name = node.name.getText(sf);
      // Nested send/mutation closures belong to the enclosing named editor.
      if (scope === module || ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node)) {
        const fn = ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node) ? node : node.initializer;
        scope = {name, start: node.getStart(sf), end: node.end, code: node.getText(sf),
          parameters: fn && (ts.isFunctionDeclaration(fn) || ts.isMethodDeclaration(fn) || ts.isArrowFunction(fn) || ts.isFunctionExpression(fn)) ? fn.parameters.map(p => p.name.getText(sf)) : undefined};
        declarations.push(scope);
      }
    }
    if (ts.isCallExpression(node)) {
      const name = ts.isPropertyAccessExpression(node.expression) ? node.expression.name.text : node.expression.getText(sf);
      const options = node.arguments.find(arg => ts.isObjectLiteralExpression(arg) && arg.properties.some(p => ts.isPropertyAssignment(p) && p.name.getText(sf) === "method"));
      const methodNode = options && ts.isObjectLiteralExpression(options) ? options.properties.find(p => ts.isPropertyAssignment(p) && p.name.getText(sf) === "method") : undefined;
      const method = methodNode && ts.isPropertyAssignment(methodNode) && ts.isStringLiteral(methodNode.initializer) ? methodNode.initializer.text : undefined;
      const arg = node.arguments[0];
      const path = arg && ts.isStringLiteralLike(arg) ? arg.text : arg && ts.isTemplateExpression(arg) ? arg.head.text + arg.templateSpans.map(span => {
        const expr = span.expression.getText(sf);
        const value = expr === "BASE" ? "" : ts.isConditionalExpression(span.expression) && span.expression.whenTrue.getText(sf).includes("?") ? "?query" : "{}";
        return value + span.literal.text;
      }).join("") : undefined;
      // A key in the medical body or an undefined options value is not a header.
      const createOptions = node.arguments.length >= 3 ? node.arguments[node.arguments.length - 1] : undefined;
      const keyProperty = createOptions && ts.isObjectLiteralExpression(createOptions) ? createOptions.properties.find(p => ts.isPropertyAssignment(p) && p.name.getText(sf) === "idempotencyKey") : undefined;
      const keyValue = keyProperty && ts.isPropertyAssignment(keyProperty) ? keyProperty.initializer.getText(sf) : "";
      const keyed = /^(?:[A-Za-z_$][\w$]*\.)?(?:key|createKey|idempotencyKey)$/.test(keyValue);
      let owned = false;
      let sender = false;
      for (let parent: ts.Node | undefined = node.parent; parent && parent.getStart(sf) >= scope.start; parent = parent.parent) {
        if (ts.isPropertyAssignment(parent) && parent.name.getText(sf) === "send") sender = true;
        if (ts.isCallExpression(parent) && parent.expression.getText(sf) === "useFormWrite") { owned = sender; break; }
      }
      calls.push({name, start: node.getStart(sf), code: node.getText(sf), scope, method, path, keyed, owned, receiver: ts.isPropertyAccessExpression(node.expression) ? node.expression.expression.getText(sf) : undefined});
    }
    if (ts.isJsxSelfClosingElement(node) || ts.isJsxOpeningElement(node)) {
      const host = node.attributes.properties.some(p => ts.isJsxAttribute(p) && /^(onSave|onSubmit)$/.test(p.name.getText(sf)));
      if (host || /^[A-Z]/.test(node.tagName.getText(sf))) calls.push({name: node.tagName.getText(sf), start: node.getStart(sf), code: node.getText(sf), scope, host});
    }
    ts.forEachChild(node, child => walk(child, scope));
  }
  walk(sf,module);
  for (const call of calls) {
    const alias = !call.receiver && aliases.filter(a => a.name === call.name && a.start <= call.start && a.end > call.start).sort((a,b) => b.start-a.start)[0];
    if (alias) call.name = alias.target;
  }
  return {calls,declarations,imports};
}

export function discoverCreateSites(sources: SourceFiles, known: Operation[] = []) {
  const scopeCalls = new Map<string, string[]>();
  const operations: Operation[] = [], sites: Site[] = [], scopes = new Map<string, string>(), callBodies = new Map<string, string>(), callEvidence = new Map<string, Call>();
  const files = Object.entries(sources).filter(([file]) => platformOf(file) !== "backend").map(([file, source]) => ({file, source, platform: platformOf(file), parsed: file.endsWith(".kt") || file.endsWith(".swift") ? nativeRead(source) : webRead(file, source)}));
  for (const {file, source, platform, parsed} of files) {
    for (const call of parsed.calls) {
      let method: string | undefined, path: string | undefined;
      if (platform === "web") {
        method = call.method;
        path = call.path ?? (method ? "<dynamic>" : undefined);
      } else if (platform === "ios") {
        const m = call.code.match(/^\w+\(\s*"(POST|PUT)"\s*,\s*"((?:\\.|[^"\\])*)"/);
        method = m?.[1]; path = m?.[2];
      }
      if (method && (method === "POST" || method === "PUT" && path?.includes("journal-entries")) && path) operations.push({platform, file, adapter: call.scope.name, method, path: normalizePath(path)});
    }
    if (platform === "android") {
      const t = nativeRead(source).tokens;
      for (let i=0; i<t.length; i++) {
        if (t[i].value !== "@" || !["POST", "PUT"].includes(t[i+1]?.value) || !t[i+3]?.quoted) continue;
        const method = t[i+1].value, path = t[i+3].value.slice(1,-1);
        if (method === "PUT" && !path.includes("journal-entries")) continue;
        let j=i+4; while(j<t.length && t[j].value !== "fun") j++;
        if (t[j+1]) operations.push({platform,file,adapter:t[j+1].value,method,path:normalizePath(path)});
      }
    }
  }
  const adapters = [...known, ...operations];
  const filesByPath = new Map(files.map(file => [file.file, file]));
  const savingNames = new Set(files.flatMap(({platform, parsed}) => parsed.declarations.filter(d=>d.container && /\bonSave\b/.test(tokens(d.code).filter(t=>!t.quoted).map(t=>t.value).join(" "))).map(d=>`${platform}:${d.name}`)));
  const helpers = new Map<Declaration, {operations: Operation[]; file: string; parent?: Declaration}>();
  const helpersByName = new Map<string, Declaration[]>();
  function helperDeclarations(platform: string, file: string, call: Call) {
    const imported = filesByPath.get(file)?.parsed.imports.get(call.name);
    // Never let an unrelated object's `send`/`save` borrow a helper by name alone.
    const receiver = call.receiver?.split(".").slice(-1)[0];
    const importedPath = imported ? imported.path.startsWith("@/") ? `web/src/${imported.path.slice(2)}` : join(dirname(file), imported.path) : "";
    return (helpersByName.get(`${platform}:${imported?.name ?? call.name}`) ?? []).flatMap(declaration => {
      const helper = helpers.get(declaration)!;
      const importedHelper = imported && [importedPath, `${importedPath}.ts`, `${importedPath}.tsx`, `${importedPath}/index.ts`].includes(helper.file);
      const local = helper.file === file && (!helper.parent || helper.parent.start <= call.start && helper.parent.end > call.start);
      return !receiver && (local || !helper.parent && (importedHelper || platform !== "web")) || receiver && /^(repo|repository)$/.test(receiver) && /Repository\.(kt|swift)$/.test(helper.file)
        ? [declaration] : [];
    });
  }
  const distinctTargets = (targets: Operation[]) => [...new Map(targets.map(o => [`${o.method} ${normalizePath(o.path)}`, o])).values()].sort((a,b) => `${a.method} ${a.path}`.localeCompare(`${b.method} ${b.path}`));
  const targetsFor = (platform: string, file: string, call: Call) => distinctTargets([
    ...adapters.filter(o => o.platform === platform && o.adapter === call.name),
    ...helperDeclarations(platform, file, call).flatMap(d => helpers.get(d)!.operations),
  ]);
  // Grow every helper's endpoint set to a fixed point, including transitive and
  // multi-resource calls. Ambiguous native names retain all possible targets.
  let added = true;
  while (added) {
    added = false;
    for (const {file, platform, parsed} of files) for (const declaration of parsed.declarations) {
      if (declaration.container || adapters.some(o => o.platform === platform && o.adapter === declaration.name)) continue;
      const targets = distinctTargets(parsed.calls.filter(c => c.scope === declaration).flatMap(c => targetsFor(platform, file, c)));
      if (!targets.length || targets.length === helpers.get(declaration)?.operations.length) continue;
      const key = `${platform}:${declaration.name}`;
      if (!helpers.has(declaration)) helpersByName.set(key, [...(helpersByName.get(key) ?? []), declaration]);
      const parent = parsed.declarations.filter(d => d.start < declaration.start && d.end >= declaration.end).sort((a,b) => b.start-a.start)[0];
      helpers.set(declaration, {operations: targets, file, parent});
      added = true;
    }
  }
  for (const {file, source, platform, parsed} of files) {
    const aliases = new Map<string, string>();
    const lexed = tokens(source);
    for (let i = 0; platform !== "web" && i < lexed.length - 4; i++) {
      if (lexed[i+1].value === "=" && lexed[i+3].value === ".") aliases.set(lexed[i].value, lexed[i+4].value);
    }
    const counts = new Map<string,number>();
    for (const call of parsed.calls) {
      const adapter = aliases.get(call.name) ?? call.name;
      const targets = targetsFor(platform, file, {...call, name: adapter});
      const host = call.host || savingNames.has(`${platform}:${call.name}`) || (platform !== "web" && /\bon(Save|Submit)\s*[:=]/.test(tokens(call.code).filter(t=>!t.quoted).map(t=>t.value).join(" ")));
      if ((!targets.length && !host) || transports.has(file)) continue;
      // A component is one saving host; its editor edges identify its creates.
      for (const operation of targets.length && !/^[A-Z]/.test(adapter) ? targets : [targets[0]]) {
        const key = `${platform}:${file}:${call.scope.name}:${adapter}`;
        const ordinal = (counts.get(key) ?? 0) + 1; counts.set(key,ordinal);
        const site = {id:`${key}:${ordinal}`, platform,file,scope:call.scope.name,adapter,ordinal,operation:operation && !/^[A-Z]/.test(adapter) ? `${operation.method} ${normalizePath(operation.path)}` : `HOST ${adapter}`};
        if (platform === "web" && !call.keyed) {
          const declarations = helperDeclarations(platform, file, call);
          const transport = files.filter(f => f.platform === "web" && transports.has(f.file)).flatMap(f => f.parsed.declarations).find(d => d.name === adapter);
          const candidates = transport ? [transport] : declarations;
          const args = argumentsOf(tokens(call.code));
          call.keyed = candidates.length > 0 && candidates.every(d => {
            const keyIndex = d.parameters?.findIndex(p => /^(key|createKey|idempotencyKey)$/.test(p)) ?? -1;
            return keyIndex >= 0 && /^(?:[A-Za-z_$][\w$]*\.)*(?:key|createKey|idempotencyKey)$/.test((args[keyIndex] ?? []).map(t => t.value).join(""));
          });
        }
        if (platform !== "web") {
          const args = argumentsOf(tokens(call.code));
          const named = args.find(arg => arg[0]?.value === "idempotencyKey" && [":", "="].includes(arg[1]?.value));
          const signature = files.find(f => f.platform === platform && transports.has(f.file))?.parsed.declarations.find(d => d.name === adapter);
          const signatureTokens = tokens(signature?.code ?? "");
          const nameIndex = signatureTokens.findIndex(t => t.value === adapter);
          const parameters = argumentsOf(signatureTokens, signatureTokens.findIndex((t,i) => i > nameIndex && t.value === "("));
          const keyIndex = parameters.findIndex(arg => arg.some(t => t.value === "idempotencyKey"));
          const value = named ? named.slice(2) : args[keyIndex >= 0 ? keyIndex : args.length - 1] ?? [];
          call.keyed = !value.some(t => t.quoted) && /^(?:[A-Za-z_][\w]*\.)*(?:key|createKey|idempotencyKey|identity)$/.test(value.map(t=>t.value).join(""));
        }
        scopeCalls.set(site.id, parsed.calls.filter(c => c.start >= call.scope.start && c.start < call.scope.end).map(c => c.name));
        sites.push(site); scopes.set(site.id,call.scope.code); callBodies.set(site.id,call.code); callEvidence.set(site.id,call);
      }
    }
  }
  const declarations = new Map<string, {file: string; declaration: Declaration; calls: Call[]}>();
  for (const {file, platform, parsed} of files) for (const declaration of parsed.declarations) {
    const parents = parsed.declarations.filter(d => d.start < declaration.start && d.end >= declaration.end).sort((a,b) => a.start-b.start);
    const record = {file, declaration, calls: parsed.calls.filter(c => c.start >= declaration.start && c.start < declaration.end)};
    declarations.set(`decl:${platform}:${file}:${[...parents.map(d => d.name), declaration.name].join(".")}`, record);
    if (parsed.declarations.filter(d => d.name === declaration.name).length === 1) declarations.set(`decl:${platform}:${file}:${declaration.name}`, record);
  }
  const helperTargets = new Map<Call, {file: string; declaration: Declaration; calls: Call[]}[]>();
  for (const {file, platform, parsed} of files) for (const call of parsed.calls) {
    helperTargets.set(call, helperDeclarations(platform, file, call).map(declaration => {
      const targetFile = helpers.get(declaration)!.file;
      return {file: targetFile, declaration, calls: filesByPath.get(targetFile)!.parsed.calls.filter(c => c.start >= declaration.start && c.start < declaration.end)};
    }));
  }
  return {operations,sites,scopes,callBodies,callEvidence,scopeCalls,declarations,files,helperTargets};
}

export function auditCreateSites(sources: SourceFiles, manifest: unknown): string[] {
  const errors: string[] = [];
  if (!manifest || typeof manifest !== "object") return ["invalid manifest"];
  const candidate = manifest as Partial<CoverageManifest>;
  if (!Array.isArray(candidate.operations) || !Array.isArray(candidate.sites)) return ["invalid manifest arrays"];
  const optionalStrings = (row: object, fields: string[]) => fields.every(field => {
    const value = (row as Record<string, unknown>)[field];
    return value == null || typeof value === "string";
  });
  if (candidate.operations.some(o=> !o || ![o.platform,o.adapter,o.method,o.path].every(v=>typeof v === "string") || !modes.has(o.mode ?? "") || !optionalStrings(o, ["file", "kind", "reason", "receiptScope"])) || candidate.sites.some(s=>!s || ![s.id,s.file,s.scope,s.adapter,s.platform,s.operation].every(v=>typeof v === "string") || !modes.has(s.mode ?? "") || !Number.isInteger(s.ordinal) || !optionalStrings(s, ["primitive", "presenter", "testCaseId", "reason", "editor", "presentation"]) || s.editors != null && (!Array.isArray(s.editors) || s.editors.some(e=>typeof e !== "string")))) return ["invalid manifest row"];
  const operations = candidate.operations, sites = candidate.sites;
  const found = discoverCreateSites(sources,operations);
  for (const operation of found.operations) {
    if (!operations.some(o=>o.platform === operation.platform && o.adapter === operation.adapter && o.method === operation.method && normalizePath(o.path) === normalizePath(operation.path))) errors.push(`unclassified operation: ${operation.file}:${operation.adapter} ${operation.method} ${operation.path}`);
    if (operation.file && !transports.has(operation.file)) errors.push(`raw HTTP outside transport: ${operation.file}:${operation.adapter}`);
  }
  const operationIds = new Set<string>();
  for (const op of operations) {
    const id = `${op.platform}:${op.adapter}:${op.method}:${normalizePath(op.path)}`;
    if (operationIds.has(id)) errors.push(`duplicate operation: ${id}`);
    operationIds.add(id);
    if (!adopted.has(op.mode!) && !op.reason) errors.push(`operation reason missing: ${id}`);
    if (op.platform !== "backend" && op.file && !found.operations.some(o => o.platform === op.platform && o.adapter === op.adapter && o.method === op.method && normalizePath(o.path) === normalizePath(op.path))) errors.push(`stale operation: ${op.file}:${op.adapter}`);
  }
  type Editor = {file: string; declaration: Declaration; calls: Call[]};
  const enclosing = (file: string, evidence: Call) => found.files.find(f => f.file === file)?.parsed.calls.filter(c => c.start < evidence.start && c.start + c.code.length >= evidence.start + evidence.code.length) ?? [];
  function callbackProof(file: string, evidence: Call, editor: Editor) {
    const host = enclosing(file, evidence).find(c => c.name === editor.declaration.name);
    if (!host) return false;
    const offset = evidence.start - host.start;
    const callbacks = argumentsOf(tokens(host.code)).filter(arg => arg[0]?.value.startsWith("on") && arg[0].start <= offset && arg[arg.length - 1].end >= offset).map(arg => arg[0].value);
    // Resolve a trailing callback from the actual editor signature/memberwise initializer.
    const hostTokens = tokens(host.code);
    const close = matching(hostTokens, hostTokens.findIndex(t => t.value === "("));
    if (hostTokens[close + 1]?.value === "{" && offset > hostTokens[close].end) {
      const signature = tokens(editor.declaration.code);
      const parameters = argumentsOf(signature);
      const declared = editor.declaration.container
        ? [...editor.declaration.code.matchAll(/\blet\s+(on\w+)\s*:/g)].map(m => m[1])
        : parameters.map(arg => arg[0]?.value).filter(name => name?.startsWith("on"));
      if (declared.length) callbacks.push(declared[declared.length - 1]);
    }
    return editor.calls.some(c => callbacks.includes(c.name) && c.owned && argumentsOf(tokens(c.code)).some(arg => {
      const value = arg.map(t => t.value).join("");
      return value === c.snapshotParam || /\b[A-Za-z_]\w*\.key\b/.test(value);
    })) || editor.calls.some(c => c.name === "runKeyed" && argumentsOf(tokens(c.code)).some(arg =>
      arg[0]?.value === "write" && arg[1]?.value === "=" && arg.length === 3 && callbacks.includes(arg[2].value)));
  }
  function ownedSend(call: Call, file: string) {
    if (call.owned) return true;
    return sites.some(s => s.file === file && found.callEvidence.get(s.id) === call && s.editor &&
      found.declarations.has(s.editor) && callbackProof(file, call, found.declarations.get(s.editor)!));
  }
  const ids = new Set<string>();
  for (const site of sites) {
    if (ids.has(site.id)) errors.push(`duplicate site: ${site.id}`); ids.add(site.id);
    const actual = found.sites.find(s=>s.id === site.id);
    if (!actual) { errors.push(`stale site: ${site.id}`); continue; }
    if (actual.operation !== site.operation) errors.push(`operation moved: ${site.id}`);
    if (site.editor && !found.scopes.has(site.editor) && !found.declarations.has(site.editor)) errors.push(`saving editor missing: ${site.id} -> ${site.editor}`);
    for (const editor of site.editors ?? []) if (!found.scopes.has(editor)) errors.push(`saving editor missing: ${site.id} -> ${editor}`);
    if (site.operation.startsWith("HOST ") && (site.editors?.length || site.editor) && !site.testCaseId) errors.push(`rendered host case missing: ${site.id}`);
    const op = operations.find(o => o.platform === site.platform && `${o.method} ${normalizePath(o.path)}` === site.operation);
    if (op && adopted.has(op.mode!) && !adopted.has(site.mode!) && site.mode !== "headless") errors.push(`adopted operation excluded: ${site.id}`);
    const evidence = found.callEvidence.get(site.id);
    const editor = site.editor ? found.declarations.get(site.editor) : undefined;
    const enclosingCalls = evidence ? enclosing(site.file, evidence) : [];
    const hostCall = editor && enclosingCalls.find(c => c.name === editor.declaration.name);
    const forwardedSend = editor && evidence ? callbackProof(site.file, evidence, editor) : false;
    const helper = editor && evidence && found.helperTargets.get(evidence)?.some(t => t.declaration === editor.declaration);
    const editorContains = editor && evidence && editor.file === site.file && editor.declaration.start <= evidence.start && editor.declaration.end >= evidence.start + evidence.code.length;
    // An explicit caller edge may own a keyed helper's transport call (web shared actions).
    const ownedCaller = editor && evidence && editor.calls.some(c => c.owned && c.keyed &&
      found.helperTargets.get(c)?.some(t => t.file === site.file && t.declaration === evidence.scope));
    const helperSends: {call: Call; file: string}[] = [];
    const visitedHelpers = new Set<Declaration>();
    const collectSends = (record: NonNullable<typeof editor>) => {
      if (visitedHelpers.has(record.declaration)) return;
      visitedHelpers.add(record.declaration);
      for (const call of record.calls) {
        if (operations.some(o => o.platform === site.platform && o.adapter === call.name && `${o.method} ${normalizePath(o.path)}` === site.operation)) helperSends.push({call, file: record.file});
        else {
          for (const target of found.helperTargets.get(call) ?? []) collectSends(target);
        }
      }
    };
    if (helper) collectSends(editor);
    const helperOwned = helperSends.length > 0 && helperSends.every(({call, file}) => ownedSend(call, file) && call.keyed);
    if (editor && !hostCall && !helper && !editorContains && !ownedCaller) errors.push(`saving editor edge missing: ${site.id}`);
    const namedKey = evidence && argumentsOf(tokens(evidence.code)).find(arg => arg[0]?.value === "idempotencyKey" && [":", "="].includes(arg[1]?.value));
    const callbackKey = !!forwardedSend && !!namedKey && /^[A-Za-z_]\w*$/.test(namedKey.slice(2).map(t => t.value).join("")) && !["nil", "null", "undefined"].includes(namedKey[2]?.value);
    // A headless forwarding edge (a sync/import entry point, a widget drain) has no runner of its
    // own: it is keyed exactly when every create its named helper reaches carries a key.
    const helperKeyed = site.mode === "headless" && helperSends.length > 0 && helperSends.every(({call}) => call.keyed);
    const keyed = evidence?.keyed || callbackKey || helperOwned || helperKeyed;
    if ((adopted.has(site.mode!) || site.mode === "headless") && !keyed) errors.push(`create key missing: ${site.id}`);
    if (!adopted.has(site.mode!)) {
      if (!site.reason) errors.push(`exclusion reason missing: ${site.id}`);
      continue;
    }
    const code = editor?.declaration.code ?? found.scopes.get(site.editor ?? site.id) ?? "";
    const executable = tokens(code).filter(t=>!t.quoted).map(t=>t.value).join(" ");
    const typedWebSubmit = site.platform === "web" && site.primitive === "useFormWrite" && (evidence?.owned || ownedCaller);
    const helperSubmit = helperOwned && site.primitive === ({web: "useFormWrite", android: "runKeyed", ios: "runFormWrite"} as Record<string, string>)[site.platform];
    if (!site.primitive || (!typedWebSubmit && !helperSubmit && !new RegExp(`\\b${site.primitive}\\s*[({]`).test(executable))) errors.push(`canonical submit missing: ${site.id}`);
    const presentation = site.presentation ? found.declarations.get(site.presentation) : undefined;
    const reportedChild = presentation && evidence && presentation.file === site.file && presentation.calls.some(c =>
      c.name === evidence.scope.name && /\breport\s*=/.test(c.code)) &&
      found.files.find(f => f.file === site.file)?.parsed.calls.some(c => c.scope === evidence.scope && c.name === "report" &&
        argumentsOf(tokens(c.code)).some(arg => arg.length === 1 && arg[0].value === evidence.scope.code.match(/\b(?:const|let)\s+(\w+)\s*=\s*useFormWrite\b/)?.[1]));
    const launcherPresenter = presentation && evidence && found.files.find(f => f.file === site.file)?.parsed.declarations.some(parent =>
      parent.start <= evidence.start && parent.end >= evidence.start + evidence.code.length &&
      found.files.find(f => f.file === site.file)?.parsed.calls.some(c => c.start >= parent.start && c.start < parent.end &&
        c.name === presentation.declaration.name && argumentsOf(tokens(c.code)).some(arg => arg[0]?.value === "write" && ["=", ":"].includes(arg[1]?.value))));
    const presentationLinked = presentation && evidence && (reportedChild || launcherPresenter ||
      presentation.file === site.file && presentation.declaration.start <= evidence.start && presentation.declaration.end >= evidence.start + evidence.code.length ||
      enclosingCalls.some(c => c.name === presentation.declaration.name) ||
      found.scopeCalls.get(site.id)?.includes(presentation.declaration.name) ||
      helper && helperSends.some(({call, file}) => presentation.file === file && presentation.declaration.start <= call.start && presentation.declaration.end >= call.start + call.code.length));
    if (site.presentation && !presentationLinked) errors.push(`presenter edge missing: ${site.id}`);
    const presenterCode = presentationLinked ? presentation!.declaration.code : code;
    const presenterTokens = tokens(presenterCode).filter(t => !t.quoted).map(t => t.value).join(" ");
    // DialogSheet is the native form chrome: a file's own definition, else the shared iOS one, which
    // shows a failure only when the editor hands it one (`error:` or `edit:`). Resolve the real
    // definition: deleting FormActionMessage there must fail every editor which delegates to it.
    const presenterFile = presentationLinked ? presentation!.file : editor?.file ?? site.file;
    const localChrome = found.declarations.get(`decl:${site.platform}:${presenterFile}:DialogSheet`);
    const chrome = localChrome ?? found.declarations.get("decl:ios:ios/DossierMD/UI/DialogSheet.swift:DialogSheet");
    const reportsFailure = localChrome ? /\bDialogSheet\s*\(/.test(presenterTokens) : site.platform === "ios" && nativeRead(presenterCode).calls.some(c =>
      c.name === "DialogSheet" && argumentsOf(tokens(c.code)).some(arg => ["error", "edit"].includes(arg[0]?.value) && arg[1]?.value === ":" && arg[2]?.value !== "nil"));
    const delegatedChrome = reportsFailure && chrome?.calls.some(c => c.name === site.presenter);
    const presenterFound = site.platform === "web"
      ? (presentationLinked ? presentation!.calls : editor?.calls)?.some(c => c.name === site.presenter) ?? found.scopeCalls.get(site.editor ?? site.id)?.includes(site.presenter ?? "")
      : new RegExp(`\\b${site.presenter}\\s*[(]`).test(presenterTokens) || delegatedChrome;
    if (!site.presenter || !presenterFound) errors.push(`canonical presenter missing: ${site.id}`);
    if (!evidence?.owned && !(ownedCaller || (editor ? forwardedSend || helperOwned : site.editor))) errors.push(`canonical sender edge missing: ${site.id}`);
    if (!site.testCaseId) errors.push(`rendered test case missing: ${site.id}`);
  }
  for (const site of found.sites) if (!ids.has(site.id)) errors.push(`unclassified create: ${site.id}`);
  return [...new Set(errors)].sort();
}
