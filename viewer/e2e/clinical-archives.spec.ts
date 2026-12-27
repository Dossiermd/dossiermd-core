/**
 * The offline viewer over PRODUCTION-EMITTED archives of the one clinical
 * fixture (`tests/fixtures/clinical_correctness.json`), opened with `file://` and no network.
 *
 * `DM_CLINICAL_ARCHIVE_DIR` names the artifact root. Four archives are required:
 * - `rows/`, `packed/`: written by `tests/test_clinical_correctness.py::test_clinical_fixture_real_archives`
 *   (the ASGI app, fixed as-of);
 * - `live-rows/`, `live-packed/`: downloaded from the rebuilt API image by the web clinical journey.
 * A missing archive fails this suite; the hand-assembled `.e2e-archive` suite is no substitute.
 * Run with `npm run e2e:clinical` (playwright.clinical.config.ts), never by the ordinary e2e run.
 */
import { expect, test, type Page } from "@playwright/test";
import { existsSync, readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import type { BootPayload } from "../src/data/contract";
import { readShardDelivery } from "./shards";

const ROOT = process.env.DM_CLINICAL_ARCHIVE_DIR;
const AS_OF = new Date("2026-10-16T10:01:00+01:00");
// The live archives come from the gate's run, whose fixture moved by whole days to just before
// now (`DM_CLINICAL_AS_OF`, .github/scripts/clinical-browser-gate.sh): their viewer clock is that.
const LIVE_AS_OF = process.env.DM_CLINICAL_AS_OF ? new Date(process.env.DM_CLINICAL_AS_OF) : AS_OF;
const ARCHIVES = ["rows", "packed", "live-rows", "live-packed"] as const;

const main = (page: Page) => page.locator("main#main");

function archiveDir(name: string): string {
  if (!ROOT) throw new Error("Set DM_CLINICAL_ARCHIVE_DIR to the clinical artifact root.");
  const dir = `${ROOT}/${name}`;
  if (!existsSync(`${dir}/index.html`)) throw new Error(`Required clinical archive is missing: ${name}/index.html`);
  return dir;
}

/** The exported 14D snapshot of the E10 condition's hub, read from the archive itself. */
function hub14d(dir: string): string {
  const [, , boot] = readShardDelivery<BootPayload>(readFileSync(`${dir}/viewer/data/boot.js`, "utf8"));
  const entry = boot.datasets.find(d => d.key === "hub_data");
  if (!entry) throw new Error("the archive has no hub snapshots");
  for (const file of entry.files) {
    const [, , shard] = readShardDelivery<{ rows: { hub: { id: string }; window: string; data: { tiles: { glucose_summary?: unknown }[] } }[] }>(
      readFileSync(`${dir}/viewer/data/${file}`, "utf8"));
    const row = shard.rows.find(r => r.window === "14d" && r.data.tiles.some(t => t.glucose_summary));
    if (row) return row.hub.id;
  }
  throw new Error("no 14D glucose hub snapshot in the archive");
}

for (const name of ARCHIVES) {
  test(`the ${name} clinical archive reads the fixture's summary offline`, async ({ page }) => {
    const dir = archiveDir(name);
    const external: string[] = [];
    await page.route(/^https?:/, async route => {
      external.push(route.request().url());
      await route.abort();
    });
    const problems: string[] = [];
    page.on("pageerror", error => problems.push(error.message));
    await page.clock.install({ time: name.startsWith("live-") ? LIVE_AS_OF : AS_OF });
    const url = pathToFileURL(`${dir}/index.html`).href;

    // Series page: canonical axis, the originals as entered, and the complete reduced summary.
    await page.goto(`${url}#/measurements/blood_glucose`);
    await expect(page.getByRole("status").filter({ hasText: "Read-only copy of" })).toBeVisible();
    await expect(main(page)).toContainText("Blood glucose (mmol/L)");
    await expect(main(page)).toContainText("90.091 mg/dL");
    await expect(main(page)).toContainText("180.182 mg/dL");
    await expect(main(page)).toContainText("5 eligible readings · 0 excluded");
    await expect(main(page).getByText("Avg glucose", { exact: true }).locator("..")).toContainText("7.6");
    // Five readings on one morning are not a daily pattern.
    await expect(main(page)).toContainText("Not enough readings across the day to show a daily pattern.");

    // Report: the archive's REPORT-scope policy, reduced before thinning.
    await page.evaluate(() => { window.location.hash = "/report"; });
    await main(page).getByRole("button", { name: "Build report" }).click();
    await expect(main(page)).toContainText("5 eligible readings · 0 excluded");
    await expect(main(page)).toContainText("7.6");

    // Hub at the exported 14D window.
    await page.evaluate(id => { window.location.hash = `/hubs/${encodeURIComponent(id)}`; }, hub14d(dir));
    await page.getByRole("tab", { name: "14D" }).click();
    await expect(main(page).getByRole("tab", { name: "14D", selected: true })).toBeVisible();
    await expect(main(page).getByText("Avg glucose", { exact: true }).first().locator("..")).toContainText("7.6");
    await expect(main(page).getByText("GMI", { exact: true }).first().locator("..")).toContainText("6.6%");

    expect(external).toEqual([]);
    expect(problems).toEqual([]);
  });
}
