import react from "@vitejs/plugin-react";
import { fileURLToPath, URL } from "node:url";
import { createRequire } from "node:module";
import { defineConfig } from "vite";
import {
  classicScriptPlugin,
  devBootScript,
  emitViewerManifest,
  forbidModules,
  sizeBudget,
} from "./build/plugins.ts";
import { thirdPartyLicencesPlugin } from "../shared/scripts/third-party-licences.mjs";

const abs = (p: string) => fileURLToPath(new URL(p, import.meta.url));
const require = createRequire(import.meta.url);

// The offline archive viewer. Unlike web/ (7401), admin/ (7402) and the marketing site (7403) this app is
// never served: it is BUILT ONCE and COMMITTED to app/export/viewer_assets/, from where the
// exporter copies it into every portable archive zip. Dev port 7404.
//
// Three constraints shape everything below:
//   1. It runs from `file://`. No module scripts, no fetch of a sibling .js, no CDN — hence
//      a single classic IIFE script + a classic stylesheet (see build/plugins.ts).
//   2. Its output is COMMITTED, so the build must be byte-deterministic: no content hashes,
//      no sourcemaps, no timestamps. Rebuild twice, diff, get nothing.
//   3. It must not be able to phone home, even by accident — forbidModules() enforces that
//      at the module graph rather than trusting review.
export default defineConfig({
  base: "./",
  // `npm run dev` first runs scripts/build-fixture-shards.mjs, which writes a fake
  // unzipped archive here; serving it as the public dir means `viewer/data/…`,
  // `documents/…` and `photos/…` resolve in dev exactly as they do from file://.
  // Build-time copying is off — the committed bundle carries no fixture data.
  publicDir: "dev-data",
  plugins: [
    react(),
    forbidModules(),
    classicScriptPlugin(),
    devBootScript(),
    emitViewerManifest(),
    thirdPartyLicencesPlugin({
      title: "the bundled offline viewer",
      cssGenerators: [require.resolve("tailwindcss/package.json")],
    }),
    sizeBudget(),
  ],
  resolve: {
    // ORDER MATTERS — Vite takes the first match. The MemberAvatar entry must precede the
    // `@` → ../web/src catch-all so the offline stub wins over web's API-backed component.
    alias: [
      { find: /^@\/components\/MemberAvatar$/, replacement: abs("./src/compat/MemberAvatar.tsx") },
      { find: "@dossiermd/shared", replacement: abs("../shared/src") },
      { find: "~", replacement: abs("./src") },
      { find: "@", replacement: abs("../web/src") },
    ],
    // Same reason as web/ and the marketing site: shared/ and web/ are consumed as SOURCE and their deps
    // also exist in their own node_modules, so dedupe pins a single instance from here —
    // essential for React (hooks/context) and harmless for the rest.
    dedupe: [
      "react",
      "react-dom",
      "react-router-dom",
      "@radix-ui/react-collapsible",
      "@radix-ui/react-dialog",
      "@radix-ui/react-dropdown-menu",
      "@radix-ui/react-label",
      "@radix-ui/react-switch",
      "@radix-ui/react-tabs",
      "lucide-react",
      "class-variance-authority",
      "clsx",
      "tailwind-merge",
    ],
  },
  build: {
    outDir: "../app/export/viewer_assets",
    emptyOutDir: true,
    copyPublicDir: false,
    target: "es2019",
    cssCodeSplit: false,
    sourcemap: false,
    modulePreload: false,
    rollupOptions: {
      output: {
        format: "iife",
        inlineDynamicImports: true,
        entryFileNames: "app.js",
        assetFileNames: "app[extname]",
      },
    },
  },
  server: {
    host: true,
    port: 7404,
    watch: { usePolling: true },
  },
});
