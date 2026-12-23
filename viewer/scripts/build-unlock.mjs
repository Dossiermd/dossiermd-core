// Builds viewer/unlock/ into ONE file, shared/dossiermd-unlock.html: the page that opens a
// passphrase-protected archive with no server and no network. The web, Android and iOS apps each
// carry that file and hand it out, so it is COMMITTED and the build is byte-deterministic.
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { build } from "vite";
import { thirdPartyLicencesPlugin } from "../../shared/scripts/third-party-licences.mjs";

const at = (path) => fileURLToPath(new URL(path, import.meta.url));
const { output } = await build({
  configFile: false,
  root: at("../unlock"),
  logLevel: "warn",
  plugins: [thirdPartyLicencesPlugin({ title: "the archive unlock page" })],
  build: {
    write: false,
    target: "es2020",
    modulePreload: false,
    rollupOptions: { input: at("../unlock/main.ts"), output: { format: "iife" } },
  },
});
const chunks = output.filter((item) => item.type === "chunk");
if (chunks.length !== 1) throw new Error("the unlock page must be one script");
const parts = {
  STYLE: readFileSync(at("../unlock/style.css"), "utf8").trim(),
  SCRIPT: chunks[0].code.trim(),
  LICENCES: String(output.find((item) => item.fileName === "THIRD-PARTY-LICENSES.txt").source).trim(),
};
if (/<\/script|<!--/i.test(parts.SCRIPT) || parts.LICENCES.includes("--" + ">")) {
  throw new Error("a part of the unlock page would end its own HTML element");
}
// Nothing but these two inline parts may run or load, so the page has no way to the network.
const hash = (text) => `'sha256-${createHash("sha256").update(text).digest("base64")}'`;
parts.CSP = `default-src 'none'; script-src ${hash(parts.SCRIPT)}; style-src ${hash(parts.STYLE)}; base-uri 'none'; form-action 'none'`;
const page = readFileSync(at("../unlock/page.html"), "utf8").replace(/%([A-Z]+)%/g, (_, name) => parts[name]);
writeFileSync(at("../../shared/dossiermd-unlock.html"), page);
