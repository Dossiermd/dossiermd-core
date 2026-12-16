import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const abs = (p: string) => fileURLToPath(new URL(p, import.meta.url));

// Separate from vite.config.ts on purpose: the app config carries the build-only plugins
// (classic-script rewriting, the module firewall, the size budget) which have nothing to
// say about unit tests. What tests DO need is the same module resolution — the `@` alias
// into web/src, the MemberAvatar stub ahead of it, and ONE React instance — so those are
// mirrored here. Keep the alias list in step with vite.config.ts.
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: [
      { find: /^@\/components\/MemberAvatar$/, replacement: abs("./src/compat/MemberAvatar.tsx") },
      { find: "@dossiermd/shared", replacement: abs("../shared/src") },
      { find: "~", replacement: abs("./src") },
      { find: "@", replacement: abs("../web/src") },
      // web/ and shared/ sit outside this package root, so a file imported from there
      // would resolve React from THEIR node_modules — a second React in jsdom, which
      // breaks hooks. Pin the family to this package's copies (dedupe alone doesn't
      // reach vitest's out-of-root module runner). `lucide-react` is in the list because
      // its icons call `useContext`: web's copy would drag web's React in with them.
      {
        find: /^(react|react-dom|react-router-dom|lucide-react)$/,
        replacement: abs("./node_modules/$1"),
      },
      // Same rule, one level out: a Radix primitive imported by shared/ resolves from
      // shared/node_modules, and vitest leaves that pre-bundled dependency to Node — which
      // then finds shared's React. Pinning the primitive itself puts it back on ours.
      // (The build has no such seam: `dedupe` in vite.config.ts covers the whole graph.)
      { find: /^@radix-ui\/(.*)$/, replacement: abs("./node_modules/@radix-ui/$1") },
    ],
    dedupe: ["react", "react-dom", "react-router-dom", "lucide-react"],
  },
  test: {
    environment: "jsdom",
    // Browser APIs the app's real chart/tree components need before they will render at all.
    setupFiles: ["./src/test/setup.ts"],
    // `scripts/` carries the dev fixture pipeline and its test — Node-side code, which is
    // why it is not under the browser-only `src/` tree.
    include: ["src/**/*.test.{ts,tsx}", "scripts/**/*.test.ts"],
  },
});
