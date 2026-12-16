// Builds the C4 model for docs/explanation/architecture/c4-model.mdx (src/components/c4/).
//
// scripts/c4-model.mjs joins the hand-written half (c4/model.mjs) with what it reads from
// docker-compose.yml and the source tree, and lists every way the two disagree. This plugin
// stops the build on any disagreement, so a diagram that no longer matches the code cannot be
// published. `npm run check:c4` reports the same problems without a build.
//
// The plugin writes the model to `@generated/dossiermd-c4/default/c4-model.json`, which only
// the diagram imports. The plugin is registered in docusaurus.config.ts; without it, the build
// stops at that import.

import { join } from "node:path";
import * as source from "../c4/model.mjs";
import { COMPOSE_FILE, REPO_ROOT, readRepo, resolveC4 } from "./c4-model.mjs";

export default function c4ModelPlugin(context) {
  const modelFile = join(context.siteDir, "c4", "model.mjs");
  return {
    name: "dossiermd-c4",
    getPathsToWatch: () => [modelFile, join(REPO_ROOT, COMPOSE_FILE)],
    loadContent: () => {
      // docker-compose.yml is re-read on every change; an edit to c4/model.mjs needs
      // `npm run dev` restarted, because the module is loaded once.
      const { model, problems } = resolveC4(source, readRepo());
      if (problems.length) {
        throw new Error(
          `The C4 model no longer matches the repository:\n${problems.map((p) => `  - ${p}`).join("\n")}\nFix devdocs/c4/model.mjs.`,
        );
      }
      return model;
    },
    contentLoaded: async ({ content, actions }) => {
      await actions.createData("c4-model.json", JSON.stringify(content));
    },
  };
}
