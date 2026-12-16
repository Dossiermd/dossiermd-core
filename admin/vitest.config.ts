import { relative } from "node:path";
import { fileURLToPath, URL } from "node:url";
import { clientExtensionEntry, clientExtensionRoot } from "../shared/scripts/clientExtension.mjs";

// Reuse the workspace's installed web test tools; admin adds no runtime dependency.
// Run from admin: ../web/node_modules/.bin/vitest run --config vitest.config.ts
const local = (path: string) => fileURLToPath(new URL(path, import.meta.url));
// `#extension/admin` as in vite.config.ts: the extension's pages when DM_CLIENT_EXTENSION names one.
const extensionRoot = clientExtensionRoot();
export default {
  resolve: { alias: {
    "#extension/admin": clientExtensionEntry("admin/index.ts") ?? local("./src/ee-stub/index.ts"),
    "@": local("./src"),
    "lucide-react": local("../web/node_modules/lucide-react"),
    "@dossiermd/shared": local("../shared/src"),
    "@testing-library/jest-dom/vitest": local("../web/node_modules/@testing-library/jest-dom/dist/vitest.mjs"),
    "@testing-library/react": local("../web/node_modules/@testing-library/react"),
    "@testing-library/user-event": local("../web/node_modules/@testing-library/user-event"),
    "vitest": local("../web/node_modules/vitest"),
    "react": local("../web/node_modules/react"),
    "react-dom": local("../web/node_modules/react-dom"),
    "react-router-dom": local("../web/node_modules/react-router-dom"),
  } },
  // The extension's tests live beside its pages and run only when it is built in.
  server: { fs: { allow: [local(".."), ...(extensionRoot ? [extensionRoot] : [])] } },
  test: {
    environment: "jsdom",
    maxWorkers: 1,
    dir: local(".."),
    include: ["admin/src/**/*.test.{ts,tsx}", ...(extensionRoot ? [`${relative(local(".."), extensionRoot)}/admin/**/*.test.{ts,tsx}`] : [])],
  },
};
