import { chromium } from "@playwright/test";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";

/**
 * The two things this suite cannot run without, each failing with the command that fixes it.
 *
 * Both are easy to hit — a fresh clone has no browser, and `npx playwright test` on its own
 * skips the assembly step — and neither produces an obvious error on its own: a missing
 * archive looks like a viewer that renders nothing.
 */
export default function globalSetup(): void {
  const executable = chromium.executablePath();
  if (!executable || !existsSync(executable)) {
    throw new Error(
      "Playwright's Chromium isn't installed. Run `npx playwright install chromium` in viewer/ " +
        "— this suite opens the archive in a real browser and has no server to fall back on.",
    );
  }

  const index = fileURLToPath(new URL("../.e2e-archive/index.html", import.meta.url));
  if (!existsSync(index)) {
    throw new Error(
      `no assembled archive at ${index}. Run \`npm run e2e\` (which builds the bundle and runs ` +
        "`node scripts/assemble-fixture-archive.mjs`) rather than `playwright test` directly.",
    );
  }
}
