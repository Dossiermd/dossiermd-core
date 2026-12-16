import { spawnSync } from "node:child_process";
import { closeSync, mkdirSync, mkdtempSync, openSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { expect, it } from "vitest";

const require = createRequire(import.meta.url);

// Exercise the real drill's preflight through --list, without launching a browser.
// These minimal files test fixture admission only; they are not a restored archive.
function discover(excludedFromProcessing: unknown) {
  const root = mkdtempSync(path.join(os.tmpdir(), "dossiermd-restore-drill-"));
  mkdirSync(path.join(root, "data"));
  mkdirSync(path.join(root, "viewer/data"), { recursive: true });
  writeFileSync(path.join(root, "index.html"), "");
  writeFileSync(path.join(root, "manifest.json"), "{}");
  writeFileSync(path.join(root, "viewer/data/boot.js"), "");
  writeFileSync(path.join(root, "data/members.json"), JSON.stringify([{ id: "person" }]));
  writeFileSync(path.join(root, "data/records.json"), JSON.stringify([{
    title: "SCALEBACKUPsecretDiagnosis", member_id: "person",
    excluded_from_processing: excludedFromProcessing,
  }, {
    title: "Another private record", member_id: "person", excluded_from_processing: true,
  }]));
  writeFileSync(path.join(root, "data/documents.json"), "[]");
  const outputPath = path.join(root, "discovery.json");
  const fd = openSync(outputPath, "w");
  try {
    const result = spawnSync(process.execPath, [
      require.resolve("@playwright/test/cli"), "test", "--config", "playwright.drill.config.ts",
      "--list", "--reporter=json",
    ], {
      cwd: process.cwd(), stdio: ["ignore", fd, fd], timeout: 30_000,
      env: { ...process.env, CI: "1", DM_VIEWER_DRILL_ARCHIVE_DIR: root },
    });
    expect(result.error).toBeUndefined();
    return { status: result.status, output: readFileSync(outputPath, "utf8") };
  } finally {
    closeSync(fd);
    rmSync(root, { recursive: true, force: true });
  }
}

it.each([false, undefined, "true"])("refuses a title-matched record with privacy flag %s", flag => {
  const result = discover(flag);
  expect(result.status, result.output).not.toBe(0);
  expect(result.output).toContain("must be private (excluded_from_processing=true)");
});

it("admits the selected private scaling record for the offline browser drill", () => {
  const result = discover(true);
  expect(result.status, result.output).toBe(0);
  const report = JSON.parse(result.output);
  expect(report.errors).toEqual([]);
  expect(report.suites).toHaveLength(1);
  expect(report.suites[0].specs).toHaveLength(1);
  expect(report.suites[0].specs[0].title).toBe("restored private originals, measurement and clean document render with no network");
});
