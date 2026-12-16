import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import { createRequire } from "node:module";
import { fileURLToPath, URL } from "node:url";
import { clientExtensionEntry } from "../shared/scripts/clientExtension.mjs";
import { helpServingPlugin } from "../shared/scripts/help-serving-plugin.mjs";
import { thirdPartyLicencesPlugin } from "../shared/scripts/third-party-licences.mjs";
import { appVersion } from "./appVersion.ts";

// transformers.js defaults onnxruntime-web's `wasmPaths` to jsDelivr — third-party egress from
// a page showing health data. The voice worker overwrites it with a same-origin bundled .wasm
// (src/workers/whisper.worker.ts); this strips the CDN prefix from the bundled library too, so
// if that override ever stopped applying the runtime would 404 on our own origin (fail closed)
// instead of silently fetching from a CDN. Build-time only: dev pre-bundles deps with esbuild,
// where the runtime override alone applies.
const ORT_CDN = /https:\/\/cdn\.jsdelivr\.net\/npm\/onnxruntime-web@\$\{[^}]+\}\/dist\//g;
function noOrtCdnPlugin(): Plugin {
  return {
    name: "mm-no-ort-cdn",
    transform(code, id) {
      if (!id.includes("@huggingface/transformers") || !code.includes("cdn.jsdelivr.net")) return null;
      return { code: code.replace(ORT_CDN, "./"), map: null };
    },
  };
}

// `#extension/web` (ADR-0063): the extension's pages when DM_CLIENT_EXTENSION names one, else the
// stub in src/ee-stub that registers none (../shared/scripts/clientExtension.mjs). package.json's
// `imports` names the stub too, so no registry package can stand in.
const extension =
  clientExtensionEntry("web/index.tsx") ?? fileURLToPath(new URL("./src/ee-stub/index.ts", import.meta.url));

export default defineConfig({
  // The client signal's version (src/lib/clientSignal.ts): DM_APP_VERSION at release, else package.json.
  define: { __APP_VERSION__: JSON.stringify(appVersion()) },
  plugins: [
    react(),
    helpServingPlugin({ surface: "patient" }),
    thirdPartyLicencesPlugin({
      title: "the patient web app",
      cssGenerators: [createRequire(import.meta.url).resolve("tailwindcss/package.json")],
    }),
  ],
  resolve: {
    alias: {
      "#extension/web": extension,
      "@": fileURLToPath(new URL("./src", import.meta.url)),
      // Shared, app-agnostic UI primitives + Help Center, consumed as source (not a built
      // package). Canonical files live in shared/src; web/src/components/ui/* are thin
      // re-export shims onto these. See shared/README.md.
      "@dossiermd/shared": fileURLToPath(new URL("../shared/src", import.meta.url)),
    },
    // shared/ is compiled from source; its deps also exist in shared/node_modules (so the
    // type-checker resolves them). dedupe forces a SINGLE instance from web at runtime —
    // essential for React so shared components share this app's React (hooks/context).
    dedupe: [
      "react",
      "react-dom",
      "react-router-dom",
      "@radix-ui/react-dialog",
      "@radix-ui/react-dropdown-menu",
      "@radix-ui/react-label",
      "@radix-ui/react-switch",
      "@radix-ui/react-tabs",
      "lucide-react",
      "class-variance-authority",
      "clsx",
      "tailwind-merge",
      // The extension is compiled from source too.
      "@tanstack/react-query",
      "sonner",
    ],
  },
  // Cornerstone3D (the embedded advanced DICOM viewer). Only the dicom-image-loader
  // is excluded from pre-bundling — its codec web workers are loaded via
  // `new URL(..., import.meta.url)` and must resolve from real node_modules paths.
  // `core`/`tools` MUST be pre-bundled so their CommonJS deps (e.g. vtk.js →
  // globalthis) get proper ESM-interop default exports; pre-include those CJS deps
  // explicitly so they're optimized even though they arrive via excluded packages.
  optimizeDeps: {
    exclude: ["@cornerstonejs/dicom-image-loader"],
    // Pre-bundle the cornerstone packages and the codec *glue* modules: they're
    // CommonJS, and the (excluded) image-loader imports their factory as a default
    // import — without optimization that fails with "no default export". The codec
    // `.wasm` files (./decodewasm) stay raw, resolved via `new URL(..., import.meta.url)`.
    include: [
      "dicom-parser",
      "@cornerstonejs/core",
      "@cornerstonejs/tools",
      "@cornerstonejs/codec-charls/decodewasmjs",
      "@cornerstonejs/codec-libjpeg-turbo-8bit/decodewasmjs",
      "@cornerstonejs/codec-openjpeg/decodewasmjs",
      "@cornerstonejs/codec-openjph/wasmjs",
    ],
  },
  // Worker bundles don't inherit `plugins` — the voice worker is where transformers.js lives.
  worker: {
    format: "es",
    plugins: () => [
      noOrtCdnPlugin(),
      thirdPartyLicencesPlugin({ title: "a patient web app worker", fileName: "THIRD-PARTY-LICENSES-[name].txt" }),
    ],
  },
  server: {
    host: true,
    port: 7401,
    proxy: {
      "/api": { target: process.env.DM_API_PROXY_TARGET ?? "http://localhost:7400", changeOrigin: false, rewrite: (path) => path.replace(/^\/api/, "") },
      // The emailed recovery cancel / emergency-access veto links (RecoveryCancelPage) POST
      // straight to the recovery service, never through the api. ONLY its /public/ prefix is
      // forwarded: every other endpoint there takes the service token and stays private.
      "^/recovery-hsm/public/": { target: process.env.DM_RECOVERY_HSM_PROXY_TARGET ?? "http://localhost:8003", changeOrigin: false, rewrite: (path) => path.replace(/^\/recovery-hsm/, "") },
    },
    // Poll for file changes — inotify events from the host bind-mount aren't
    // always delivered inside Docker, which otherwise leaves HMR serving a stale
    // bundle.
    watch: { usePolling: true },
  },
});
