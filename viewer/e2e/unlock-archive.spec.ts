import { expect, type Page, test } from "@playwright/test";
import { readFileSync } from "node:fs";

// The page the apps hand out, opened the way a person opens it: a saved file, no server.
const pageUrl = new URL("../../shared/dossiermd-unlock.html", import.meta.url).href;
const fixture = JSON.parse(
  readFileSync(new URL("../../tests/fixtures/archive_unlock_v1.json", import.meta.url), "utf8"),
);
const zip = Buffer.from(fixture.zip, "base64");
const { typed, wrapped } = fixture.archives[0];
const archive = Buffer.from(wrapped, "base64");

let requests: string[];
let problems: string[];
test.beforeEach(async ({ page }) => {
  requests = [];
  problems = [];
  page.on("request", (request) => requests.push(request.url()));
  page.on("console", (message) => problems.push(message.text()));
  page.on("pageerror", (error) => problems.push(String(error)));
  await page.goto(pageUrl);
});
test.afterEach(() => {
  // The page itself and the ZIP it made in memory. Nothing else, and no blocked attempt either.
  expect(requests.filter((url) => url !== pageUrl && !url.startsWith("blob:"))).toEqual([]);
  expect(problems).toEqual([]);
});

async function unlock(page: Page, buffer: Buffer, passphrase: string, name = "made-up.zip.enc") {
  await page.getByLabel("Protected archive").setInputFiles({ name, mimeType: "application/octet-stream", buffer });
  await page.getByLabel("Archive passphrase").fill(passphrase);
  await page.getByRole("button", { name: "Unlock" }).click();
}

test("gives back the original ZIP", async ({ page }) => {
  await unlock(page, archive, typed);
  const link = page.getByRole("link", { name: "Save the ZIP" });
  await expect(link).toBeFocused();
  const [download] = await Promise.all([page.waitForEvent("download"), link.click()]);
  expect(download.suggestedFilename()).toBe("made-up.zip");
  expect(readFileSync(await download.path()).equals(zip)).toBe(true);
  // Choosing again takes the opened record away.
  await page.getByLabel("Archive passphrase").fill("x");
  await expect(link).toHaveCount(0);
});

for (const [name, file, passphrase, message] of [
  ["a wrong passphrase", archive, "not it", "That passphrase does not open this file."],
  ["a truncated file", archive.subarray(0, -1), typed, "This file is damaged or incomplete."],
  ["another file", zip, typed, "This is not a protected DossierMD archive."],
] as const) {
  test(`${name} says so and offers nothing to save`, async ({ page }) => {
    await unlock(page, file, passphrase);
    await expect(page.getByRole("alert")).toContainText(message);
    await expect(page.locator("a[href]")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Unlock" })).toBeEnabled();
  });
}
