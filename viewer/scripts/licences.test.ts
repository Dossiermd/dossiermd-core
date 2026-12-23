import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import { afterEach, expect, it } from "vitest";
import { bundledLicences as notices } from "../../shared/scripts/third-party-licences.mjs";

const bundledLicences = (ids: string[], css: string[]) => notices(ids, css, "a test bundle");

const roots: string[] = [];
afterEach(() => roots.splice(0).forEach(root => rmSync(root, { recursive: true, force: true })));

function fixture(name: string, licence = true) {
  const root = mkdtempSync(join(import.meta.dirname, ".licences-"));
  roots.push(root);
  const pkg = join(root, "node_modules", name);
  mkdirSync(join(pkg, "dist"), { recursive: true });
  writeFileSync(join(pkg, "package.json"), JSON.stringify({ name, version: "1.2.3", license: "MIT" }));
  if (licence) writeFileSync(join(pkg, "LICENSE"), "Copyright Example\nPermission is hereby granted.\n");
  writeFileSync(join(pkg, "NOTICE.txt"), "Extra attribution.\n");
  return join(pkg, "dist", "index.js");
}

it("includes every bundled package once, sorted, with its verbatim licence and notice", () => {
  const a = fixture("@example/a"), z = fixture("z");
  const output = bundledLicences([z, a, z], []);
  expect(output).toBe(bundledLicences([a, z], []));
  expect(output.indexOf("@example/a@1.2.3")).toBeLessThan(output.indexOf("z@1.2.3"));
  expect(output.match(/@example\/a@1.2.3/g)).toHaveLength(1);
  expect(output).toContain("Copyright Example\nPermission is hereby granted.\n");
  expect(output).toContain("Extra attribution.\n");
});

it("carries the licences beside the data files a package ships", () => {
  const entry = fixture("pdfjs-dist");
  const fonts = join(entry, "..", "..", "standard_fonts");
  mkdirSync(fonts);
  writeFileSync(join(fonts, "LICENSE_FOXIT"), "Font terms.\n");
  expect(bundledLicences([entry], [])).toContain("standard_fonts/LICENSE_FOXIT\nFont terms.\n");
});

it("refuses a package whose licence text is missing", () => {
  expect(() => bundledLicences([fixture("missing", false)], [])).toThrow(/missing.*licence/i);
});

it("includes CSS generators even though their code is not in a JS chunk", () => {
  const css = fixture("css-generator");
  expect(bundledLicences([], [css])).toContain("css-generator@1.2.3");
});

it("the patient web app and the operator console ship their notices too", () => {
  for (const app of ["web", "admin"]) {
    const config = readFileSync(join(import.meta.dirname, "..", "..", app, "vite.config.ts"), "utf8");
    expect(config).toContain("thirdPartyLicencesPlugin(");
  }
});

it("leads with DossierMD's NOTICE, so a copied bundle carries the licence URL and Required Notice", () => {
  const notice = readFileSync(join(import.meta.dirname, "..", "..", "NOTICE"), "utf8");
  const output = bundledLicences([], []);
  expect(output.startsWith(notice)).toBe(true);
  expect(output).toContain("https://polyformproject.org/licenses/shield/1.0.0");
  expect(output).toMatch(/^Required Notice: Copyright 2026 DossierMD /m);
});

it("applies an upstream licence supplement only to the exact package version it was checked for", () => {
  // seedrandom's supplement is keyed seedrandom@3.0.5; the fixture is 1.2.3 with no licence.
  expect(() => bundledLicences([fixture("seedrandom", false)], [])).toThrow(/seedrandom@1\.2\.3/);
});
