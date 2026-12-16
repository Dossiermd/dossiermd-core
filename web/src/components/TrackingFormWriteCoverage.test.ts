import { expect, it } from "vitest";
import { formWriteManifest as manifestJson } from "@/test/formWriteManifest";
import { auditCreateSites, discoverCreateSites, loadCreateSources, normalizePath, type CoverageManifest } from "@/test/formWriteCoverage";

it("adopts every tracker, nutrition and regimen create sender and launcher", () => {
  const manifest = manifestJson as CoverageManifest;
  // Backend receipt kinds exactly as the manifest's operations name them (the tracking families).
  const kinds = new Set(["measurement", "dose", "sleep_entry", "supplement_intake", "supplement", "episode", "daily_checkin", "stand_test", "newborn_log", "pregnancy_log", "intimacy_log", "cycle_log", "journal_entry", "food_entry", "food_entry_batch", "food_catalog", "meal_preset", "meal_preset_log", "supp_catalog"]);
  expect([...kinds].filter((kind) => !manifest.operations.some((o) => o.kind === kind))).toEqual([]);
  const operations = new Set(manifest.operations.filter(o => kinds.has(o.kind ?? "")).map(o => `${o.platform}:${o.method} ${normalizePath(o.path)}`));
  const sources = loadCreateSources("..");
  const discovered = discoverCreateSites(sources, manifest.operations);
  const ids = new Set([...manifest.sites, ...discovered.sites].filter(s => operations.has(`${s.platform}:${s.operation}`)).map(s => s.id));
  const hosts = manifest.sites.filter(s => s.operation.startsWith("HOST ") && [s.editor, ...(s.editors ?? [])].some(id => id && ids.has(id)));
  hosts.forEach(s => ids.add(s.id));
  expect(auditCreateSites(sources, manifest).filter(error => [...ids].some(id => error.includes(id)))).toEqual([]);
}, 300_000);

it("links the iOS food-batch sender to its real retained estimate editor", () => {
  const manifest = manifestJson as CoverageManifest;
  const errors = auditCreateSites(loadCreateSources(".."), manifest);
  expect(errors).not.toContain(
    "canonical presenter missing: ios:ios/DossierMD/Screens/FoodEstimateDialog.swift:dispatch:logFoodBatch:1",
  );
}, 300_000);
