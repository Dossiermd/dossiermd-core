import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdir } from "node:fs/promises";
import path from "node:path";
import { registerFreshUser, signIn } from "./helpers";

// Fictional self-hosted, import-off stack only. No routes or responses are mocked.
// The named project disables traces/screenshots on failure: a prompt contains credentials.
function watchMutations(page: Page) {
  const unexpected: string[] = [];
  page.on("request", request => {
    const url = new URL(request.url());
    if (request.method() === "POST" && /\/(?:checkout|portal|import)$/.test(url.pathname)) {
      unexpected.push(url.pathname);
    }
  });
  return unexpected;
}

async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
}

async function keyboardPlanLink(page: Page) {
  const link = page.getByRole("link", { name: "Plan & limits", exact: true });
  await expect(link).toBeVisible();
  // Reach the real link with Tab from the current keyboard position, rather than calling its handler.
  await page.evaluate(() => (document.activeElement as HTMLElement)?.blur());
  for (let n = 0; n < 100; n += 1) {
    await page.keyboard.press("Tab");
    if (await link.evaluate(node => node === document.activeElement)) break;
  }
  await expect(link).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/plan$/);
}

test("the self-hosted plan exposes plan and recovery without billing or restore promises", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Portability Pat");
  await signIn(page, user);
  const mutations = watchMutations(page);
  const artifacts = path.resolve("portability-artifacts");
  await mkdir(artifacts, { recursive: true });
  for (const width of [320, 390, 840]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/settings");
    await page.getByRole("navigation", { name: "Settings sections" }).getByRole("link", { name: "Plan", exact: true }).click();
    await expect(page).toHaveURL(/\/settings#plan$/);
    // Choosing a section moves focus to its heading, so Tab goes on from there.
    await expect(page.getByRole("heading", { name: "Plan", exact: true })).toBeFocused();
    await keyboardPlanLink(page);
    await expect(page.getByText("Self-hosted", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Upgrade", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Manage billing", exact: true })).toHaveCount(0);
    await noOverflow(page);
    if (width !== 320) await page.screenshot({ path: path.join(artifacts, `portability-plan-${width}.png`), fullPage: true });
    await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
    await noOverflow(page);
    await expect(page.getByRole("heading", { name: "Plan & limits", exact: true })).toBeVisible();

    await page.goto("/users");
    await keyboardPlanLink(page);
    await page.goto("/your-data");
    await expect(page.getByRole("button", { name: "Download encrypted backup", exact: true })).toBeVisible();
    await expect(page.getByText(/You cannot upload a backup to restore it yourself\./)).toBeVisible();
    await expect(page.getByText("Import an archive", { exact: true })).toHaveCount(0);
    await expect(page.getByLabel("Import archive file", { exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Choose a file", exact: true })).toHaveCount(0);
    await noOverflow(page);
    if (width === 390) await page.screenshot({ path: path.join(artifacts, "your-data-390.png"), fullPage: true });
    await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
    await noOverflow(page);
    await page.getByRole("button", { name: "Advanced — JSON and FHIR" }).click();
    await expect(page.getByText("JSON includes people, relationships, medical records and document metadata, without original file bytes.")).toBeVisible();
    await expect(page.getByText("FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes.")).toBeVisible();
    await noOverflow(page);
  }
  await page.goto("/help/backup-restore");
  await expect(page.getByText(/the recovery phrase that matches that backup/)).toBeVisible();
  expect(mutations).toEqual([]);
});

test("archive cancellation releases nothing, then explicit proof downloads a real ZIP with accurate guidance", async ({ page, request }) => {
  const user = await registerFreshUser(request, "Portability Alex");
  await signIn(page, user);
  const mutations = watchMutations(page);
  let archives = 0;
  let proofs = 0;
  let downloads = 0;
  // `archives` counts archive answers that RELEASED bytes. The first request of a new account
  // is answered 428 `vault_pending_batches` (the server asks this device for its ingest seed,
  // web/src/lib/api.ts `grantRetryCode`) and releases nothing; any other answer fails the test.
  const refused: string[] = [];
  let archiveRequests = 0;
  page.on("response", async response => {
    if (!/\/archive$/.test(new URL(response.url()).pathname)) return;
    if (response.ok()) { archives += 1; return; }
    const code = response.status() === 428 ? (await response.json().catch(() => null))?.detail?.code : null;
    if (code !== "vault_pending_batches") refused.push(`${response.status()} ${code ?? ""}`.trim());
  });
  page.on("request", request => {
    if (/\/archive$/.test(new URL(request.url()).pathname)) archiveRequests += 1;
    if (/\/auth\/step-up$/.test(new URL(request.url()).pathname)) proofs += 1;
  });
  page.on("download", () => { downloads += 1; });
  await page.goto("/your-data");
  const trigger = page.getByRole("button", { name: "Download my archive", exact: true });
  await expect(trigger).toBeDisabled();
  await page.getByRole("checkbox", { name: /This archive is not encrypted — I'll look after it\./ }).check();
  await trigger.click();
  const prompt = page.getByRole("dialog", { name: "Confirm it's you" });
  await expect(prompt).toBeVisible();
  await prompt.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(prompt).toBeHidden();
  await expect(page.getByText("Download cancelled.", { exact: true })).toBeVisible();
  await expect(trigger).toBeFocused();
  expect([archiveRequests, archives, proofs, downloads]).toEqual([0, 0, 0, 0]);

  await page.keyboard.press("Enter");
  await expect(prompt).toBeVisible();
  await prompt.getByLabel("Current password", { exact: true }).fill(user.password);
  const downloaded = page.waitForEvent("download");
  await prompt.getByRole("button", { name: "Confirm", exact: true }).click();
  const download = await downloaded;
  expect(await download.failure()).toBeNull();
  const file = await download.path();
  expect(file).not.toBeNull();
  // stdlib ZIP reader; no install, shell interpolation, backup upload or persistent artifact.
  const readme = execFileSync("python", ["-c",
    "import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert 'index.html' in z.namelist(); print(z.read('README.md').decode())",
    file!], { encoding: "utf8" });
  expect(readme).toContain("This archive opens offline.");
  expect(readme).toContain("dossiermd import-archive --family <id> --in this.zip");
  expect(readme).not.toContain("Settings → Your data → Import archive");
  await download.delete();
  expect([archives, proofs, downloads]).toEqual([1, 1, 1]);
  expect(refused).toEqual([]);
  expect(archiveRequests).toBeLessThanOrEqual(2);
  expect(mutations).toEqual([]);
});
