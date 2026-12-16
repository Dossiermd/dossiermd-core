import { expect, it } from "vitest";
import { formWriteManifest as manifestJson } from "@/test/formWriteManifest";
import { auditCreateSites, discoverCreateSites, loadCreateSources, normalizePath, type CoverageManifest } from "@/test/formWriteCoverage";

it("adopts every clinical create sender and launcher", () => {
  const manifest = manifestJson as CoverageManifest;
  const kinds = new Set(["assessment", "treatment_cycle", "lab_panel", "immunization", "care_provider", "insurance_policy", "insurance_claim", "medical_expense", "genetic_variant", "pregnancy", "annotation", "hub"]);
  const operations = new Set(manifest.operations.filter(o => kinds.has(o.kind ?? "")).map(o => `${o.platform}:${o.method} ${normalizePath(o.path)}`));
  const sources = loadCreateSources("..");
  const discovered = discoverCreateSites(sources, manifest.operations);
  const ids = new Set([...manifest.sites, ...discovered.sites].filter(s => operations.has(`${s.platform}:${s.operation}`)).map(s => s.id));
  const hosts = manifest.sites.filter(s => s.operation.startsWith("HOST ") && [s.editor, ...(s.editors ?? [])].some(id => id && ids.has(id)));
  hosts.forEach(s => ids.add(s.id));
  expect(auditCreateSites(sources, manifest).filter(error => [...ids].some(id => error.includes(id)))).toEqual([]);
}, 300_000);
