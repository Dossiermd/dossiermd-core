// Build-time only. Hashing discovers bytes; the separate reviewed manifest approves them.
import { createHash } from "node:crypto";
import { readdir, readFile, mkdir, rm, writeFile } from "node:fs/promises";
import { resolve, join } from "node:path";
import { fileURLToPath } from "node:url";

const digest = (bytes, encoding = "base64") => createHash("sha256").update(bytes).digest(encoding);
const scriptHash = body => `sha256-${digest(body)}`;
const TT = "require-trusted-types-for 'script'; trusted-types dossiermd-preview dompurify";
const surfaces = new Set(["patient", "admin"]);
const policyFiles = ["browser-policy.json", "browser-policy.caddy"];

function attributes(source) {
  const result = new Map();
  while (source.trim() && source.trim() !== "/") {
    const match = /^\s*([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/.exec(source);
    if (!match) throw new Error("unsupported HTML attributes");
    const name = match[1].toLowerCase();
    if (result.has(name)) throw new Error("duplicate HTML attribute");
    result.set(name, match[2] ?? match[3] ?? match[4] ?? "");
    source = source.slice(match[0].length);
  }
  return result;
}

function inlineScripts(html) {
  // This generated document must stay unambiguous; do not emulate browser recovery.
  for (const [pattern, rule] of [
    [/<!--/i, "HTML comment opener"],
    [/<!\[CDATA\[/i, "CDATA opener"],
    [/<(?:template|noscript|iframe|object|embed|svg|math)/i, "embedded/conditional HTML element"],
    [/\ssrcdoc(?=[\s=/>])/i, "srcdoc attribute"],
    [/\son[a-z]+\s*=/i, "inline event-handler attribute"],
  ]) {
    if (pattern.test(html)) throw new Error(`${rule} is forbidden`);
  }
  const openers = [...html.matchAll(/<script(?=[\s>/])/gi)].length;
  let accounted = 0;
  const scripts = [];
  // Skip raw-text bodies; quotes inside a script must never end its tag.
  const tags = /<![^>]*>|<\/?([a-z][\w:-]*)\b((?:[^"'<>]|"[^"]*"|'[^']*')*)>/gi;
  let match;
  while ((match = tags.exec(html)) !== null) {
    if (!match[1] || match[0].startsWith("</")) continue;
    const tag = match[1].toLowerCase();
    const attrs = attributes(match[2]);
    if (tag === "meta") {
      const equiv = attrs.get("http-equiv")?.toLowerCase();
      const name = attrs.get("name")?.toLowerCase();
      if (equiv?.includes("&") || name?.includes("&") ||
          equiv?.startsWith("content-security-policy") || name === "referrer") {
        throw new Error("CSP/referrer meta is forbidden; HTTP headers own policy");
      }
    }
    if (!["script", "style", "textarea", "title"].includes(tag)) continue;
    // nosemgrep: detect-non-literal-regexp -- tag is one of four fixed element names
    const closing = new RegExp(`</${tag}(?=[\\s/>])[^>]*>`, "gi");
    closing.lastIndex = tags.lastIndex;
    const end = closing.exec(html);
    if (!end) throw new Error(`unclosed ${tag} element`);
    // nosemgrep: detect-non-literal-regexp -- tag is one of four fixed element names
    if (!new RegExp(`^</${tag}\\s*>$`, "i").test(end[0])) {
      throw new Error(`unsupported ${tag} closing tag`);
    }
    if (tag === "script") {
      const body = html.slice(tags.lastIndex, end.index);
      if (attrs.has("src")) {
        const src = attrs.get("src");
        // Final Vite sources are local paths, never authorities or encoded schemes.
        if (!src || /[&\\\s\x00-\x1f\x7f]/.test(src) || src.startsWith("//") ||
            /^[a-z][\w+.-]*:/i.test(src)) throw new Error("remote/ambiguous script source");
        if (body.trim()) throw new Error("external script has an inline body");
      } else {
        scripts.push({ body, sha256: scriptHash(body) });
      }
      accounted++;
    }
    tags.lastIndex = closing.lastIndex;
  }
  if (openers !== accounted) throw new Error("raw script opener count does not match structured scan");
  return scripts;
}

function apiOrigin(review) {
  const approved = review.api_origin ?? null;
  const configured = process.env.VITE_API_URL ?? "/api";
  if (/[\\\s\x00-\x1f\x7f]/.test(configured) || configured.startsWith("//")) {
    throw new Error("ambiguous VITE_API_URL");
  }
  let origin = null;
  if (!configured.startsWith("/")) {
    const url = new URL(configured);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password ||
        url.search || url.hash || url.hostname.includes("*")) throw new Error("invalid VITE_API_URL");
    origin = url.origin;
  }
  if (approved !== null) {
    const url = new URL(approved);
    // Review an exact origin, with no URL path, credentials or Caddy interpolation.
    if (approved !== url.origin || !["http:", "https:"].includes(url.protocol) ||
        /[*{}\\\s]/.test(approved) || url.username || url.password) {
      throw new Error("api_origin must be one exact HTTP(S) origin");
    }
  }
  if (approved !== origin) throw new Error("VITE_API_URL origin does not match reviewed api_origin");
  return origin;
}

async function hashedAssets(dist, directory = "assets") {
  let entries;
  try {
    entries = await readdir(join(dist, directory), { withFileTypes: true });
  } catch (error) {
    if (error.code === "ENOENT") return [];
    throw error;
  }
  const paths = [];
  for (const entry of entries) {
    const path = `${directory}/${entry.name}`;
    if (entry.isDirectory()) paths.push(...await hashedAssets(dist, path));
    // Vite's default content hash is eight URL-safe characters. Directory alone is
    // never approval: copied public assets, model weights and HTML stay no-cache. So do worker
    // scripts: a worker runs under the CSP its own script arrived with, so a kept copy would
    // keep an old CSP.
    else if (entry.isFile() && !/worker/i.test(entry.name) && /^[\w./-]+-[\w-]{8}\.(?:js|css|wasm|woff2?|ttf|otf|png|jpe?g|svg|gif|webp|avif|ico)$/.test(path)) {
      paths.push(`/${path}`);
    }
  }
  return paths.sort();
}

async function clearOutput(out) {
  for (const name of policyFiles) await rm(join(out, name), { force: true });
}

export async function buildPolicy({ surface, dist, review, out }) {
  await clearOutput(out);
  try {
    if (!surfaces.has(surface)) throw new Error("surface must be patient or admin");
    const html = await readFile(join(dist, "index.html"));
    const scripts = inlineScripts(html.toString("utf8"));
    const approved = JSON.parse(await readFile(review, "utf8"));
    if (approved.schema_version !== 1 || approved.surface !== surface || !Array.isArray(approved.scripts)) {
      throw new Error("invalid reviewed manifest schema/surface");
    }
    const actual = new Map();
    for (const { sha256 } of scripts) actual.set(sha256, (actual.get(sha256) ?? 0) + 1);
    const seen = new Set();
    for (const entry of approved.scripts) {
      if (!/^sha256-[A-Za-z0-9+/]{43}=$/.test(entry.sha256) ||
          !Number.isSafeInteger(entry.count) || entry.count < 1 ||
          typeof entry.purpose !== "string" || !entry.purpose.trim() || seen.has(entry.sha256)) {
        throw new Error("invalid reviewed script entry");
      }
      seen.add(entry.sha256);
      if (actual.get(entry.sha256) !== entry.count) throw new Error("reviewed inline script count/bytes changed");
    }
    if (actual.size !== seen.size) throw new Error("unreviewed inline script; use --inspect for human review");
    const origin = apiOrigin(approved);
    const hashes = [...actual.keys()].sort();
    const patient = surface === "patient";
    const csp = [
      "default-src 'none'",
      `script-src 'self' 'wasm-unsafe-eval'${hashes.map(hash => ` '${hash}'`).join("")}`,
      `connect-src 'self'${origin ? ` ${origin}` : ""}`,
      `img-src 'self' data: blob:${patient ? " https://tile.openstreetmap.org" : ""}`,
      "style-src 'self' 'unsafe-inline'", "font-src 'self'",
      `worker-src '${patient ? "self" : "none"}'`,
      patient ? "frame-src 'self' blob:" : "frame-src 'none'",
      patient ? "media-src 'self' blob:" : "media-src 'none'",
      "frame-ancestors 'none'", "base-uri 'none'", "object-src 'none'",
      "form-action 'self'", "upgrade-insecure-requests",
    ].join("; ");
    const capture = patient ? "(self)" : "()";
    const permissions = `camera=${capture}, microphone=${capture}, geolocation=(), payment=(), usb=(), serial=(), bluetooth=()`;
    const assets = await hashedAssets(dist);
    const policy = {
      surface, html_sha256: digest(html, "hex"),
      inline_scripts: hashes.map(sha256 => ({ sha256, count: actual.get(sha256) })),
      hashed_assets: assets, csp, tt_report_only: TT, permissions_policy: permissions,
    };
    const headers = {
      "Content-Security-Policy": csp, "Content-Security-Policy-Report-Only": TT,
      "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
      "X-Content-Type-Options": "nosniff", "Cross-Origin-Opener-Policy": "same-origin",
      "Cross-Origin-Resource-Policy": "same-origin", "Cache-Control": "no-cache",
      "Permissions-Policy": permissions,
    };
    const caddy = `(${surface}_html_headers) {\n\theader {\n${Object.entries(headers)
      .map(([name, value]) => `\t\t${name} "${value}"`).join("\n")}\n\t}\n}\n\n` +
      `(${surface}_hashed_assets) {\n\t@${surface}_hashed_assets ` +
      (assets.length ? `path ${assets.join(" ")}` : "expression false") + "\n}\n";
    await mkdir(out, { recursive: true });
    await writeFile(join(out, policyFiles[0]), JSON.stringify(policy, null, 2) + "\n");
    await writeFile(join(out, policyFiles[1]), caddy);
  } catch (error) {
    await clearOutput(out);
    throw error;
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const options = {};
    for (let i = 2; i < process.argv.length; i++) {
      const key = process.argv[i];
      if (key === "--inspect") options.inspect = true;
      else if (["--surface", "--dist", "--review", "--out"].includes(key)) options[key.slice(2)] = process.argv[++i];
      else throw new Error(`unknown option ${key}`);
    }
    if (!options.dist) throw new Error("--dist is required");
    if (options.inspect) {
      if (!surfaces.has(options.surface)) throw new Error("surface must be patient or admin");
      const html = await readFile(join(options.dist, "index.html"), "utf8");
      process.stdout.write(JSON.stringify({ surface: options.surface, inline_scripts: inlineScripts(html) }, null, 2) + "\n");
    } else {
      if (!options.review || !options.out) throw new Error("--review and --out are required");
      await buildPolicy(options);
    }
  } catch (error) {
    process.stderr.write(`browser-policy: ${error.message}\n`);
    process.exitCode = 1;
  }
}
