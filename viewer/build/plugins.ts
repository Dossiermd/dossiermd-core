import { existsSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath, URL } from "node:url";
import type { Plugin } from "vite";
// Both of these are DEPENDENCY-FREE modules (enforced by their own doc comments): importing
// them here reads the values the app itself will use without dragging the React graph into
// the config bundle. If either ever grows an import, this config gets it too — don't.
import { COVERAGE } from "../src/coverage.ts";
import { BOOT_PROTOCOL } from "../src/data/contract.ts";

const pkg = JSON.parse(
  readFileSync(fileURLToPath(new URL("../package.json", import.meta.url)), "utf8"),
) as { version: string };

/**
 * Turn Vite's ES-module output into tags a `file://` page can actually run.
 *
 * An unzipped archive is opened straight off disk, where `<script type="module">` is blocked
 * by the browser's opaque-origin CORS rules — so the bundle ships as ONE classic script
 * (see the iife/inlineDynamicImports rollup options) and this rewrites the injected tags to
 * match. Paths are archive-root-relative (`index.html` sits at the zip root, assets under
 * `viewer/`), and `viewer/data/boot.js` — the exporter-written payload — is loaded before the
 * app so `defer` ordering guarantees the data is there when the app starts.
 */
export function classicScriptPlugin(): Plugin {
  return {
    name: "dmd-viewer-classic-script",
    apply: "build",
    transformIndexHtml: {
      // After Vite has injected its own script/link/modulepreload tags, so we replace the
      // final set rather than racing it.
      order: "post",
      handler(html) {
        let out = html
          .replace(/[ \t]*<link[^>]+rel="modulepreload"[^>]*>\n?/g, "")
          .replace(/[ \t]*<link[^>]+rel="stylesheet"[^>]*>\n?/g, "")
          .replace(/[ \t]*<script[^>]*\btype="module"[^>]*><\/script>\n?/g, "");

        if (!out.includes("</head>")) {
          throw new Error("viewer index.html has no </head> to inject the asset tags into");
        }
        out = out.replace(
          "</head>",
          [
            `  <link rel="stylesheet" href="viewer/app.css" />`,
            `  <script defer src="viewer/data/boot.js"></script>`,
            `  <script defer src="viewer/app.js"></script>`,
            "</head>",
          ].join("\n"),
        );

        // The whole point of this plugin — assert it, don't hope.
        for (const banned of ['type="module"', "crossorigin", "http://", "https://"]) {
          if (out.includes(banned)) {
            throw new Error(
              `viewer index.html must not contain ${banned} — it is opened from file:// with no network`,
            );
          }
        }
        return out;
      },
    },
  };
}

/**
 * Dev-only counterpart of {@link classicScriptPlugin}: load the fixture archive's
 * `viewer/data/boot.js` before the app.
 *
 * In a built archive the boot script tag is injected above (and the bundle is one classic
 * script); in `vite dev` the page keeps Vite's module script, so without this the app boots
 * with no data and every section renders "this archive is incomplete". The file comes from
 * `dev-data/`, written by `scripts/build-fixture-shards.mjs`.
 */
export function devBootScript(): Plugin {
  return {
    name: "dmd-viewer-dev-boot",
    apply: "serve",
    transformIndexHtml: {
      order: "post",
      handler(html) {
        return html.replace("</head>", `  <script src="viewer/data/boot.js"></script>\n</head>`);
      },
    },
  };
}

// Modules that would make the viewer reach for a server, a CDN or a worker it cannot have.
// Type-only imports never reach the module graph, so `import type { X } from "@/lib/api"`
// stays legal — it is the runtime edge we are refusing.
const FORBIDDEN_MODULES: RegExp[] = [
  /\/web\/src\/lib\/api\.ts$/, // the authenticated API client
  /\/web\/src\/lib\/(?:authMessages|useAuthRetry)\.ts$/, // live authentication only
  /\/web\/src\/lib\/prefs/, // server-backed user preferences
  /\/web\/src\/providers\//, // Auth/Unit/Theme providers — all session-scoped
  /@tanstack\//, // React Query: there is no server to query
  /\bsonner\b/, // toasts belong to the app shell
  /\bleaflet\b/, // map tiles are a network fetch
  /@cornerstonejs\//, // ~3 MB of WASM codecs
  /\bmammoth\b/,
  /@zxing\//,
  /\bqrcode\b/,
  /@simplewebauthn\//,
  /\breact-markdown\b/,
  /\bdompurify\b/,
];

/**
 * Fail the build — loudly, at the offending module — rather than shipping an archive viewer
 * that silently needs the network.
 *
 * Also refuses dynamic `import()`: the output is a single classic script, so a lazy chunk
 * would either be inlined (bloating every archive) or emitted as a second file the zip
 * never carries. `moduleParsed` waits for import resolution, so `dynamicallyImportedIds` is
 * complete here.
 */
export function forbidModules(): Plugin {
  return {
    name: "dmd-viewer-forbid-modules",
    apply: "build",
    moduleParsed(info) {
      for (const pattern of FORBIDDEN_MODULES) {
        if (pattern.test(info.id)) {
          throw new Error(
            `viewer bundle must not import ${info.id} (matched ${pattern}). ` +
              `The viewer runs offline from a zip — use a pure helper, a compat stub in ` +
              `src/compat/, or an \`import type\`.`,
          );
        }
      }
      const dynamic = info.dynamicallyImportedIds ?? [];
      if (dynamic.length > 0) {
        throw new Error(
          `viewer bundle must not use dynamic import(): ${info.id} lazily imports ` +
            `${dynamic.join(", ")}. The output is one classic script — import statically.`,
        );
      }
    },
  };
}

/** Deterministic JSON: keys sorted at every level, 2-space indent, trailing newline. */
function stableJson(value: unknown): string {
  const sort = (v: unknown): unknown => {
    if (Array.isArray(v)) return v.map(sort);
    if (v && typeof v === "object") {
      return Object.fromEntries(
        Object.keys(v as Record<string, unknown>)
          .sort()
          .map((k) => [k, sort((v as Record<string, unknown>)[k])]),
      );
    }
    return v;
  };
  return `${JSON.stringify(sort(value), null, 2)}\n`;
}

/**
 * Stamp what this build IS into the outDir, so the exporter can check the viewer it is about
 * to embed against the archive it just wrote (protocol match, datasets the viewer cannot
 * show) instead of assuming they agree. Contains no timestamps — the file is committed and
 * must be byte-identical across rebuilds.
 */
export function emitViewerManifest(): Plugin {
  return {
    name: "dmd-viewer-manifest",
    apply: "build",
    generateBundle() {
      this.emitFile({
        type: "asset",
        fileName: "viewer-manifest.json",
        source: stableJson({
          viewer_version: pkg.version,
          boot_protocol: BOOT_PROTOCOL,
          datasets: COVERAGE.datasets,
          datasets_excluded: COVERAGE.datasets_excluded,
          viewer_data_keys: COVERAGE.viewer_data_keys,
          features: COVERAGE.features,
          features_na: COVERAGE.features_na,
        }),
      });
    },
  };
}

/**
 * Every byte here is copied into EVERY archive a user exports, so the bundle's weight is a
 * product decision, not an accident. Blowing the budget fails the build; raise the numbers
 * deliberately, in a commit that says why.
 */
export function sizeBudget(maxJs = 1_600_000, maxCss = 250_000): Plugin {
  let outDir = "";
  return {
    name: "dmd-viewer-size-budget",
    apply: "build",
    configResolved(config) {
      outDir = config.build.outDir;
    },
    writeBundle() {
      for (const [file, max] of [
        ["app.js", maxJs],
        ["app.css", maxCss],
      ] as const) {
        const path = join(outDir, file);
        // The exporter looks up both by name, so a missing one is a broken archive, not a
        // smaller build.
        if (!existsSync(path)) {
          throw new Error(`viewer build produced no ${file} — the exporter requires it`);
        }
        const size = statSync(path).size;
        if (size > max) {
          throw new Error(
            `viewer ${file} is ${size} bytes, over the ${max}-byte budget. ` +
              `This ships inside every exported archive — trim it or raise the budget on purpose.`,
          );
        }
      }
    },
  };
}
