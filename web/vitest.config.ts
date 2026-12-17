import { createRequire } from "node:module";
import { relative } from "node:path";
import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { clientExtensionEntry, clientExtensionRoot } from "../shared/scripts/clientExtension.mjs";
import { appVersion } from "./appVersion.ts";

// Isolated from vite.config.ts on purpose: the app config carries Cornerstone3D
// optimizeDeps/worker settings that are irrelevant (and heavy) for unit tests. We only
// need the React plugin, the `@` + `@dossiermd/shared` aliases (the shared package is
// deliberately not an installed dependency — see shared/README.md), and a jsdom DOM.
// `#extension/web` as in vite.config.ts: the extension's pages when DM_CLIENT_EXTENSION names one.
const extensionRoot = clientExtensionRoot();
const extensionWeb = extensionRoot && relative(fileURLToPath(new URL(".", import.meta.url)), extensionRoot) + "/web";

export default defineConfig({
  define: { __APP_VERSION__: JSON.stringify(appVersion()) },
  plugins: [react()],
  // The extension (its pages and their tests) sits beside this package.
  server: { fs: { allow: [fileURLToPath(new URL("..", import.meta.url)), ...(extensionRoot ? [extensionRoot] : [])] } },
  resolve: {
    // Shared source sits outside this package root, so its ui primitives would otherwise
    // resolve React/Radix from shared/node_modules — a SECOND (same-version) React in
    // jsdom, which breaks hooks. Pin the whole react/radix family to web's copies;
    // dedupe alone doesn't reach vitest's out-of-root module runner. lucide-react too:
    // from 1.x its icons call useContext, so shared's own copy hit the second React.
    alias: [
      {
        find: "#extension/web",
        replacement: clientExtensionEntry("web/index.tsx") ?? fileURLToPath(new URL("./src/ee-stub/index.ts", import.meta.url)),
      },
      // The extension's folder, for its page stories (stories.pages.test.tsx).
      {
        find: "@extension-web",
        replacement: extensionRoot ? `${extensionRoot}/web` : fileURLToPath(new URL("./src/ee-stub", import.meta.url)),
      },
      // The extension's stories sit outside this package, so the bare subpath export needs web's copy.
      { find: /^storybook\/test$/, replacement: createRequire(import.meta.url).resolve("storybook/test") },
      { find: "@dossiermd/shared", replacement: fileURLToPath(new URL("../shared/src", import.meta.url)) },
      { find: "@", replacement: fileURLToPath(new URL("./src", import.meta.url)) },
      {
        find: /^(react|react-dom|react-router-dom|react-remove-scroll|react-remove-scroll-bar|react-style-singleton|use-callback-ref|use-sidecar|aria-hidden|lucide-react|sonner|@tanstack\/react-query|@testing-library\/react|@testing-library\/user-event|axe-core)$/,
        replacement: fileURLToPath(new URL("./node_modules/$1", import.meta.url)),
      },
      {
        find: /^@radix-ui\/(.+)$/,
        replacement: fileURLToPath(new URL("./node_modules/@radix-ui/$1", import.meta.url)),
      },
    ],
    dedupe: ["react", "react-dom", "react-router-dom"],
  },
  test: {
    environment: "jsdom",
    // The extension's root for tests that scan it (outputEncoding.test.ts); empty when none.
    env: { DM_CLIENT_EXTENSION_ROOT: extensionRoot ?? "" },
    globals: true,
    // Showcase views lazily load full app pages; leave enough time for their first
    // render when the suite shares CPU with other jsdom workers.
    testTimeout: 10_000,
    maxWorkers: 1,
    // Shared's own node_modules (@radix-ui etc.) are externalized by default and would
    // natively require their local React copy, bypassing the aliases above — inline them
    // so they go through the transform pipeline and resolve to web's React.
    server: { deps: { inline: [/shared\/node_modules/] } },
    // The extension's tests live beside its pages and run only when it is built in.
    include: ["src/**/*.test.{ts,tsx}", ...(extensionWeb ? [`${extensionWeb}/**/*.test.{ts,tsx}`] : [])],
    // Registers the Storybook preview annotations (theme decorator) for the portable-stories
    // test (stories.test.tsx), which composes the component stories and runs their play + a11y
    // checks in jsdom. Harmless for the other unit tests (only composeStories reads it).
    setupFiles: ["./.storybook/vitest.setup.ts"],
    coverage: {
      provider: "v8",
      // text for the CI log; json-summary for tooling; html for local drill-down;
      // lcov so the same report can feed diff-cover / external dashboards later.
      reporter: ["text", "json-summary", "html", "lcov"],
      reportsDirectory: "coverage",
      include: ["src/**/*.{ts,tsx}"],
      exclude: [
        "src/**/*.test.{ts,tsx}",
        "src/**/*.stories.{ts,tsx}",
        "src/lib/api.gen.ts", // generated from the OpenAPI contract
        "src/main.tsx",
        "src/vite-env.d.ts",
      ],
      // Thresholds are scoped to `src/lib` — the pure client-side logic (the drift-prone
      // cross-platform "twins") where a unit test is the right tool. Components/pages are
      // exercised by Storybook + interaction/a11y tests instead, so they carry no line
      // floor here (which is why there is deliberately no global threshold — a global bar
      // at today's ~4% would be meaningless). Floors sit just below current; ratchet up as
      // more twins get tests. Glob-matched files are excluded from any global threshold.
      // CI runs the suite in shards (web.yml) and holds the floors once, over the merged
      // report: one shard's slice of the coverage would always fall short of them.
      thresholds: process.env.DM_VITEST_SHARD ? {} : {
        "src/lib/**": {
          // Floors sit just below current coverage; ratchet up as more twins get tests (see
          // note above). Branch % is on vitest-4 / @vitest/coverage-v8-4's basis, which counts
          // more branch points (??, ?., &&, ternaries, default params) than v3 did.
          statements: 56,
          branches: 56,
          functions: 42,
          lines: 56,
        },
      },
    },
  },
});
