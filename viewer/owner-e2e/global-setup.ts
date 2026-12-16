import { chromium } from "@playwright/test";
import { existsSync, statSync } from "node:fs";
import { join } from "node:path";

/** Hard prerequisites for the owner recovery gate: never a skip, never a fallback. */
export default function globalSetup(): void {
  const dir = process.env.DM_TEST_OUTPUT_ARCHIVE_DIR;
  if (!dir) throw new Error("Owner gate: DM_TEST_OUTPUT_ARCHIVE_DIR is not set");
  for (const name of ["restored-v1.zip", "restored-v2.zip", "restored-v1.sha256.json", "restored-v2.sha256.json"]) {
    const path = join(dir, name);
    if (!existsSync(path) || !statSync(path).isFile() || statSync(path).size === 0) {
      throw new Error(`Owner gate: missing or empty ${name}`);
    }
  }
  const executable = chromium.executablePath();
  if (!executable || !existsSync(executable)) {
    throw new Error("Owner gate: Playwright Chromium is not installed");
  }
}
