/**
 * Output encoding over `file://`: hostile labels in an assembled archive stay literal text.
 *
 * Each test copies `.e2e-archive/` into its own temp folder, rewrites the family title (through
 * the same text encoder the exporter uses) and a record title (through the same classic-script
 * envelope the fixture pipeline uses), then opens the copy in a real browser. Nothing may run:
 * no dialog, no network request, no sentinel set by the payload, no page or console error.
 */
import { expect, test } from "@playwright/test";
import { cpSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { escapeMarkupText } from "../../web/src/lib/outputEncoding";
import { statement } from "../scripts/fixture-archive.mjs";
import { readShardDelivery } from "./shards";

const ARCHIVE = fileURLToPath(new URL("../.e2e-archive/", import.meta.url));
const TEMPLATE = fileURLToPath(new URL("../../app/export/viewer_assets/index.html", import.meta.url));

const FAMILY = `Rivera </title><script>window.__l25=1</script> & "co" it's &lt;b&gt;`;
const TITLE = `<img src=x onerror="window.__l25=2"> </script><!-- & ${String.fromCharCode(0x2028)} done`;

function hostileCopy(): { dir: string; recordId: string } {
  const dir = mkdtempSync(join(tmpdir(), "dmd-enc-"));
  cpSync(ARCHIVE, dir, { recursive: true });
  const template = readFileSync(TEMPLATE, "utf8");
  writeFileSync(join(dir, "index.html"), template.replace("__TITLE__", escapeMarkupText(FAMILY)));
  const shardPath = join(dir, "viewer/data/records-000.js");
  const [key, part, payload] = readShardDelivery<{ rows: { id: string; title: string }[] }>(
    readFileSync(shardPath, "utf8"),
  );
  payload.rows[0].title = TITLE;
  writeFileSync(shardPath, statement(key, part, payload));
  return { dir, recordId: payload.rows[0].id };
}

test("hostile family and record titles render literally and execute nothing", async ({ page }) => {
  const { dir, recordId } = hostileCopy();
  const problems: string[] = [];
  const requests: string[] = [];
  const dialogs: string[] = [];
  page.on("pageerror", (error) => problems.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") problems.push(message.text());
  });
  page.on("request", (request) => {
    if (/^https?:/.test(request.url())) requests.push(request.url());
  });
  page.on("dialog", async (dialog) => {
    dialogs.push(dialog.message());
    await dialog.dismiss();
  });
  try {
    const index = pathToFileURL(join(dir, "index.html")).href;
    await page.goto(`${index}#/history?record=${recordId}`);
    await expect(page).toHaveTitle(FAMILY);
    await expect(page.locator("main#main")).toContainText(TITLE.split(String.fromCharCode(0x2028))[0]);
    await expect(page.locator("img[src='x'], main script")).toHaveCount(0);
    expect(await page.evaluate(() => (window as unknown as { __l25?: number }).__l25)).toBeUndefined();
    expect(requests).toEqual([]);
    expect(dialogs).toEqual([]);
    expect(problems).toEqual([]);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("the unmodified assembled archive still carries its plain title", async ({ page }) => {
  await page.goto(pathToFileURL(join(ARCHIVE, "index.html")).href);
  await expect(page).toHaveTitle("Rivera");
});
