import { readFileSync } from "node:fs";
import { dirname, isAbsolute, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { helpServingArtifacts, readHelpSlugs } from "./generate-help-serving.mjs";
import { helpPathDecision } from "../help/path-policy.mjs";

const shared = resolve(dirname(fileURLToPath(import.meta.url)), "..");

function readManifest(bytes) {
  const manifest = JSON.parse(bytes);
  if (manifest.schema_version !== 1 || !Array.isArray(manifest.slugs)
      || manifest.slugs.some((slug) => typeof slug !== "string" || !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug))
      || new Set(manifest.slugs).size !== manifest.slugs.length) {
    throw new Error("Invalid help serving manifest");
  }
  return manifest.slugs;
}

/** Public help only. Installs before Vite's SPA fallback in dev AND built preview. */
export function helpServingPlugin({ surface }) {
  if (!["patient", "site"].includes(surface)) throw new Error("Unknown help surface");
  let config, artifacts, policy, extractionError;
  function sourcePolicy() {
    artifacts = helpServingArtifacts(shared);
    policy = {
      slugs: readManifest(artifacts["help-slugs.json"]),
      html: readFileSync(join(shared, "help/article-not-found.html"), "utf8"),
    };
  }
  function middleware(req, res, next) {
    // Invalid dev extraction is an error, never an open SPA fallback.
    if (extractionError) return next(extractionError);
    const decision = helpPathDecision(req.url ?? "/", policy.slugs);
    if (decision.kind === "pass") return next();
    res.setHeader("Cache-Control", "no-store");
    res.setHeader("X-Content-Type-Options", "nosniff");
    if (decision.kind === "redirect") {
      res.statusCode = 308;
      res.setHeader("Location", decision.location);
      return res.end();
    }
    res.statusCode = 404;
    res.setHeader("Content-Type", "text/html; charset=utf-8");
    res.setHeader("Content-Length", String(Buffer.byteLength(policy.html)));
    res.end(req.method === "HEAD" ? undefined : policy.html);
  }
  return {
    name: "dossiermd-help-serving",
    configResolved(resolved) { config = resolved; },
    buildStart() {
      // Preview deliberately skips source checks; it serves one immutable build.
      sourcePolicy();
    },
    configureServer(server) {
      sourcePolicy();
      server.middlewares.use(middleware);
      const changed = (file) => {
        const local = relative(join(shared, "src/help/content"), file);
        if (isAbsolute(local) || local.startsWith("..")) return;
        try {
          policy = { ...policy, slugs: readHelpSlugs(shared) };
          extractionError = undefined;
        } catch (error) {
          extractionError = error;
        }
      };
      server.watcher.on("change", changed);
      server.watcher.on("add", changed);
      server.watcher.on("unlink", changed);
      server.httpServer?.once("close", () => {
        for (const event of ["change", "add", "unlink"]) server.watcher.off(event, changed);
      });
    },
    configurePreviewServer(server) {
      const dist = resolve(config.root, config.build.outDir);
      policy = {
        slugs: readManifest(readFileSync(join(dist, "help-slugs.json"), "utf8")),
        html: readFileSync(join(dist, "help-404.html"), "utf8"),
      };
      server.middlewares.use(middleware);
    },
    generateBundle() {
      for (const [fileName, source] of Object.entries({
        ...artifacts,
        "help-404.html": policy.html,
        ...(surface === "site" ? {
          "_routes.json": `${JSON.stringify({ version: 1, include: ["/help", "/help/*"], exclude: [] })}\n`,
        } : {}),
      })) this.emitFile({ type: "asset", fileName, source });
    },
  };
}
