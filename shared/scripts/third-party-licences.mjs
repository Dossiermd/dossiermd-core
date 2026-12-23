// Third-party licence notices for a Vite bundle: the offline viewer, the patient web app and
// the operator console each emit THIRD-PARTY-LICENSES.txt next to their built assets.
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

// Upstream licence texts for bundled packages whose npm tarball omits one, keyed by the exact
// package@version: an upgrade needs a fresh look at the upstream text before it can ship.
const licence = (file) => fileURLToPath(new URL(`./licences/${file}`, import.meta.url));
const SUPPLEMENTS = {
  "@cornerstonejs/codec-libjpeg-turbo-8bit@1.2.7": licence("cornerstone-codec-libjpeg-turbo.txt"),
  "@cornerstonejs/codec-libjxl@1.1.1": licence("cornerstone-codec-libjxl.txt"),
  "@cornerstonejs/codec-openjpeg@1.3.6": licence("cornerstone-codec-openjpeg.txt"),
  "@cornerstonejs/core@5.24.0": licence("cornerstone3D.txt"),
  "@cornerstonejs/dicom-image-loader@5.24.0": licence("cornerstone3D.txt"),
  "@cornerstonejs/metadata@5.24.0": licence("cornerstone3D.txt"),
  "@cornerstonejs/tools@5.24.0": licence("cornerstone3D.txt"),
  "@cornerstonejs/utils@5.24.0": licence("cornerstone3D.txt"),
  "@easyops-cn/docusaurus-search-local@0.55.3": licence("docusaurus-search-local.txt"),
  "dingbat-to-unicode@1.0.1": licence("dingbat-to-unicode.txt"),
  "infima@0.2.0-alpha.45": licence("infima.txt"),
  "isarray@0.0.1": licence("isarray.txt"),
  "onnxruntime-common@1.30.0": licence("onnxruntime.txt"),
  "onnxruntime-web@1.31.0-dev.20260914-8d85527a0": licence("onnxruntime.txt"),
  "react-remove-scroll-bar@2.3.8": licence("react-remove-scroll-bar.txt"),
  "seedrandom@3.0.5": licence("seedrandom.txt"),
};

// Licence texts a package keeps beside the data files it ships (fonts, tables, decoders), which
// the bundle carries as files of their own.
const DATA_LICENCES = {
  "pdfjs-dist": /^(cmaps|standard_fonts|wasm)$/,
};

// DossierMD's own licence pointer, Required Notice and data notices lead every bundle's file,
// so a copy of the bundle (an exported archive's viewer included) carries them.
const NOTICE = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "NOTICE");

// LICENSE, LICENCE.md, COPYING, NOTICE and prefixed forms such as MIT-LICENSE.txt.
const licenceFiles = (dir) =>
  readdirSync(dir).filter(name => /^([a-z0-9]+-)?(licen[cs]e|copying|notice)([.-]|$)/i.test(name)).sort();

// Chunk module ids come from the bundler, not package.json's dependency list: unused
// dependencies do not ship. Generated CSS (Tailwind) ships even though its JS does not.
export function bundledLicences(moduleIds, cssGenerators, title) {
  const packages = new Map();
  const missing = new Set();
  for (const id of [...moduleIds, ...cssGenerators]) {
    if (!id.includes("node_modules/")) continue;
    let root = dirname(id.split("?")[0]);
    while (!existsSync(join(root, "package.json"))) {
      const parent = dirname(root);
      if (parent === root) throw new Error(`No package.json for bundled module ${id}`);
      root = parent;
    }
    // Some distributions have a nested package.json containing only {type: "module"}.
    let pkg = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
    while (!pkg.name || !pkg.version) {
      root = dirname(root);
      if (root === dirname(root)) throw new Error(`No package identity for ${id}`);
      if (existsSync(join(root, "package.json"))) {
        pkg = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
      }
    }
    const key = `${pkg.name}@${pkg.version}`;
    // A package published inside another one's directory (a monorepo's codegens/curl) ships
    // under the enclosing package's licence files when it has none of its own.
    let names = licenceFiles(root);
    for (let dir = dirname(root); !names.length && !SUPPLEMENTS[key] && !/node_modules$/.test(dir) &&
      dir !== dirname(dir); dir = dirname(dir)) {
      if (existsSync(join(dir, "package.json")) && licenceFiles(dir).length) {
        root = dir;
        names = licenceFiles(dir);
      }
    }
    if (DATA_LICENCES[pkg.name]) {
      names = [...names, ...readdirSync(root).filter(name => DATA_LICENCES[pkg.name].test(name)).flatMap(name =>
        readdirSync(join(root, name)).filter(file => file.startsWith("LICENSE")).sort().map(file => `${name}/${file}`),
      )];
    }
    const supplement = SUPPLEMENTS[key] ? readFileSync(SUPPLEMENTS[key], "utf8") : undefined;
    if (!supplement && !names.some(name => /^([a-z0-9]+-)?(licen[cs]e|copying)([.-]|$)/i.test(name))) {
      missing.add(key);
      continue;
    }
    const content = `${key}\nLicence: ${pkg.license ?? "See licence text"}\n\n` + names.map(name =>
      `${name}\n${readFileSync(join(root, name), "utf8")}\n`,
    ).join("\n") + (supplement ? `LICENSE (upstream)\n${supplement}\n` : "");
    if (packages.has(key) && packages.get(key) !== content) {
      throw new Error(`Conflicting licence texts for ${key}`);
    }
    packages.set(key, content);
  }
  if (missing.size) {
    throw new Error(`Bundled packages are missing their licence text: ${[...missing].sort().join(", ")}`);
  }
  return `${readFileSync(NOTICE, "utf8")}\n========================================\n\nThird-party licences for ${title}\n\n` +
    [...packages.keys()].sort().map(key => packages.get(key)).join("\n----------------------------------------\n\n");
}

export function thirdPartyLicencesPlugin({ title, cssGenerators = [], fileName = "THIRD-PARTY-LICENSES.txt" }) {
  return {
    name: "dmd-third-party-licences",
    apply: "build",
    generateBundle(_options, bundle) {
      const ids = Object.values(bundle).flatMap(output =>
        output.type === "chunk" ? Object.keys(output.modules) : [],
      );
      // A worker is a bundle of its own: "[name]" takes its entry's name so each keeps its file.
      const entry = Object.values(bundle).find(output => output.type === "chunk" && output.isEntry);
      this.emitFile({
        type: "asset",
        fileName: fileName.replace("[name]", entry?.name ?? "bundle"),
        source: bundledLicences(ids, cssGenerators, title),
      });
    },
  };
}
