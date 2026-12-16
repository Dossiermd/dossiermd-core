import { expect, it } from "vitest";
import { formWriteManifest as manifestJson } from "@/test/formWriteManifest";
import { auditCreateSites, discoverCreateSites, loadCreateSources, normalizePath, type CoverageManifest } from "@/test/formWriteCoverage";

// The workout, catalogue, report and upload families on every platform.
it("adopts every workout, catalogue, report and upload create sender and launcher", () => {
  const manifest = manifestJson as CoverageManifest;
  const kinds = new Set(["exercise_catalog", "workout", "routine", "routine_copy", "workout_plan", "report_template", "report_schedule", "document", "collection", "meal_photo", "route_import"]);
  expect([...kinds].filter((kind) => !manifest.operations.some((o) => o.kind === kind))).toEqual([]);
  const operations = new Set(manifest.operations.filter(o => kinds.has(o.kind ?? "")).map(o => `${o.platform}:${o.method} ${normalizePath(o.path)}`));
  const sources = loadCreateSources("..");
  const discovered = discoverCreateSites(sources, manifest.operations);
  const ids = new Set([...manifest.sites, ...discovered.sites].filter(s => operations.has(`${s.platform}:${s.operation}`)).map(s => s.id));
  const hosts = manifest.sites.filter(s => s.operation.startsWith("HOST ") && [s.editor, ...(s.editors ?? [])].some(id => id && ids.has(id)));
  hosts.forEach(s => ids.add(s.id));
  expect(auditCreateSites(sources, manifest).filter(error => [...ids].some(id => error.includes(id)))).toEqual([]);
}, 300_000);
