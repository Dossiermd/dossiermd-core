import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The operator console's own unit runner. The console has no test tooling
// of its own, so this reuses web's installed Vitest/jsdom/React plugin and Testing Library,
// but runs the ADMIN source tree (`@` is admin/src) with none of the patient app's
// Storybook/API/provider setup. Run from web/:
//   ./node_modules/.bin/vitest run --config vitest.operator.config.ts
// ONE React instance: Testing Library (installed in web/) natively requires web's react-dom,
// so the console's runtime dependencies (react/react-dom/router/lucide-react) resolve to web's
// copies too. tests/test_operator_console_runner.py requires web/ and admin/ package-lock.json
// to pin identical versions of these packages (and React's scheduler).
const admin = (path: string) => fileURLToPath(new URL(`../admin/${path}`, import.meta.url));
const web = (path: string) => fileURLToPath(new URL(`./${path}`, import.meta.url));

export default defineConfig({
  root: admin("."),
  plugins: [react()],
  resolve: {
    alias: [
      { find: "@dossiermd/shared", replacement: fileURLToPath(new URL("../shared/src", import.meta.url)) },
      { find: /^@\/(.*)$/, replacement: admin("src/$1") },
      { find: /^(react|react-dom|react-router-dom|react-router|lucide-react)(\/.*)?$/, replacement: web("node_modules/$1$2") },
      { find: /^@testing-library\/(.+)$/, replacement: web("node_modules/@testing-library/$1") },
    ],
    dedupe: ["react", "react-dom", "react-router-dom"],
  },
  test: {
    environment: "jsdom",
    globals: true,
    maxWorkers: 1,
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
