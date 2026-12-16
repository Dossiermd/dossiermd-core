import { createRequire } from "node:module";
import { fileURLToPath, URL } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { clientExtensionEntry } from "../shared/scripts/clientExtension.mjs";
import { thirdPartyLicencesPlugin } from "../shared/scripts/third-party-licences.mjs";

// The standalone operator console — a SEPARATE app from the patient web SPA
// (web/). It shares only the API and the generated OpenAPI types; it has its own
// auth realm (admin_users) and runs on its own port (7402 in dev).
// `#extension/admin` (ADR-0063): the extension's pages when DM_CLIENT_EXTENSION names one, else the
// stub in src/ee-stub that registers none (../shared/scripts/clientExtension.mjs). package.json's
// `imports` names the stub too, so nothing outside this package can ever stand in for the alias.
const extension = clientExtensionEntry("admin/index.ts") ?? fileURLToPath(new URL("./src/ee-stub/index.ts", import.meta.url));

export default defineConfig({
  plugins: [
    react(),
    thirdPartyLicencesPlugin({
      title: "the operator console",
      cssGenerators: [createRequire(import.meta.url).resolve("tailwindcss/package.json")],
    }),
  ],
  resolve: {
    alias: {
      "#extension/admin": extension,
      "@": fileURLToPath(new URL("./src", import.meta.url)),
      // The brand mark from @dossiermd/shared, consumed as source (see shared/README.md).
      "@dossiermd/shared": fileURLToPath(new URL("../shared/src", import.meta.url)),
    },
    // shared/ and an extension are compiled from source; dedupe resolves their packages from this app.
    dedupe: ["react", "react-dom", "react-router-dom", "lucide-react"],
  },
  server: { port: 7402, host: true, proxy: { "/api": { target: process.env.DM_API_PROXY_TARGET ?? "http://localhost:7400", changeOrigin: false, rewrite: (path) => path.replace(/^\/api/, "") } } },
});
