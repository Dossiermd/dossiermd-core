import { defineConfig } from "@playwright/test";
import baseConfig from "./playwright.config";

/**
 * Output-encoding owner gate: the restored-backup archives produced by the REAL backend test
 * `tests/test_scaling_backup.py::test_backups_restore_under_new_master` with
 * `DM_TEST_OUTPUT_ARCHIVE_DIR` set. Outside default discovery (`testDir: "./e2e"`), so the
 * ordinary `npm run e2e:run` never needs these artifacts; this config hard-fails without them.
 */
export default defineConfig(baseConfig, {
  testDir: "./owner-e2e",
  testMatch: "**/recovery-output-encoding.spec.ts",
  globalSetup: "./owner-e2e/global-setup.ts",
  forbidOnly: true,
  retries: 0,
});
