import path from "node:path";
import type { Plugin } from "@docusaurus/types";

/**
 * Lets the playground import the web app's pure logic by source (`@/lib/...` is web/src/lib),
 * the way the offline archive viewer does. A lab that runs the real function cannot drift
 * from the product. The same mapping is in tsconfig.json and vitest.config.mts.
 */
export default function webLibAlias(): Plugin {
  return {
    name: "dossiermd-web-lib-alias",
    configureWebpack() {
      return { resolve: { alias: { "@/lib": path.resolve(__dirname, "../../../web/src/lib") } } };
    },
  };
}
