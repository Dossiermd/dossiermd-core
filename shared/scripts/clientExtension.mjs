// The client extension seam (ADR-0063): `#extension/web` and `#extension/admin` resolve to the
// pages of an extension when DM_CLIENT_EXTENSION names its root directory (absolute, or relative
// to the repository root), else to each app's src/ee-stub, which registers none. The root holds
// web/index.tsx, admin/index.ts and openapi.json. DM_EDITION=community forces the stub, and
// DM_EDITION=full refuses to build without an extension.
//
// Run as a script from an app's folder, `typecheck <app>` type-checks that app with the extension's
// <app>/tsconfig.json when one is built in (it covers the app's src too), else with the app's own;
// `root` prints the extension's root and fails when none is set.
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const REPO = fileURLToPath(new URL("../..", import.meta.url));

/** The extension's root directory, or null for the community build. */
export function clientExtensionRoot(env = process.env) {
  const dir = env.DM_EDITION === "community" ? "" : (env.DM_CLIENT_EXTENSION ?? "").trim();
  if (!dir) {
    if (env.DM_EDITION === "full") throw new Error("DM_EDITION=full, but DM_CLIENT_EXTENSION is not set");
    return null;
  }
  const root = resolve(REPO, dir);
  if (!existsSync(root)) throw new Error(`DM_CLIENT_EXTENSION names ${root}, which does not exist`);
  return root;
}

/** A file inside the extension (e.g. "web/index.tsx"), or null for the community build. */
export function clientExtensionEntry(entry, env = process.env) {
  const root = clientExtensionRoot(env);
  if (root === null) return null;
  const file = join(root, entry);
  if (!existsSync(file)) throw new Error(`The client extension has no ${entry} (looked in ${root})`);
  return file;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const [command, app] = process.argv.slice(2);
  if (command === "root") {
    const root = clientExtensionRoot();
    if (root === null) {
      console.error("DM_CLIENT_EXTENSION is not set");
      process.exit(1);
    }
    console.log(root);
    process.exit(0);
  }
  if (command !== "typecheck" || !app) {
    console.error("usage: clientExtension.mjs typecheck <app> | root");
    process.exit(2);
  }
  const project = clientExtensionEntry(`${app}/tsconfig.json`) ?? "tsconfig.json";
  const tsc = createRequire(join(process.cwd(), "package.json")).resolve("typescript/bin/tsc");
  const result = spawnSync(process.execPath, [tsc, "--noEmit", "-p", project], { stdio: "inherit" });
  process.exit(result.status ?? 1);
}
