// Writes build/THIRD-PARTY-LICENSES.txt: the repository NOTICE, then the notices and licence
// texts of every npm package the site's client bundle contains, read from the bundler's module
// graph by the same helper the web app, the operator console and the offline viewer use.

import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { bundledLicences } from "../../shared/scripts/third-party-licences.mjs";

const NAME = "dossiermd-third-party-licences";

// Module paths from a stats tree; concatenated modules list their parts under `modules`.
function modulePaths(modules, out = new Set()) {
  for (const module of modules ?? []) {
    if (module.nameForCondition) out.add(module.nameForCondition);
    modulePaths(module.modules, out);
  }
  return out;
}

export default function thirdPartyLicencesPlugin() {
  let ids = null;
  return {
    name: NAME,
    configureWebpack(_config, isServer) {
      if (isServer) return {};
      return {
        plugins: [
          {
            apply(compiler) {
              compiler.hooks.done.tap(NAME, (stats) => {
                ids = modulePaths(stats.toJson({ all: false, modules: true, nestedModules: true }).modules);
              });
            },
          },
        ],
      };
    },
    async postBuild({ outDir }) {
      if (!ids?.size) throw new Error("No client modules were recorded for the licence notices.");
      writeFileSync(
        join(outDir, "THIRD-PARTY-LICENSES.txt"),
        bundledLicences(ids, [], "the DossierMD documentation site"),
      );
    },
  };
}
