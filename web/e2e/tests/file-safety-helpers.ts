import { expect, type APIRequestContext, type BrowserContext, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { API_URL, asUser, type FreshUser } from "./helpers";
export const FIXTURE_NOW_ISO = "2026-10-16T12:00:00Z";
export const PHOTO_A_VERSION = FIXTURE_NOW_ISO;
export const PHOTO_B_VERSION = "2026-10-16T12:00:01Z";
export const ARCHIVE_CREATED_AT = FIXTURE_NOW_ISO;
export const FIXTURE_FILE_POLICY_VERSION = 1;
export const ZIP_FIXTURE_TIMESTAMP = [2026, 10, 16, 12, 0, 0];
export const FILE_ID = "00000000-0000-0000-0000-000000000024";
export const FALLBACK = "This file cannot be previewed. Download it to open it with a compatible app.";
export async function corpus() {
  const rows = JSON.parse(await readFile(fileURLToPath(new URL("../../../tests/fixtures/file_safety/goldens.json", import.meta.url)), "utf8")) as {
    id: string; filename: string; declared_type: string | null; head_hex: string; expected_suffix: string; expected_kind: string;
  }[];
  const root = process.env.FILE_SAFETY_CORPUS;
  if (!root) throw new Error("Generate the fixed corpus and set FILE_SAFETY_CORPUS; this gate never skips missing fixtures.");
  const sources: Record<string, string> = {FS13_html_as_pdf: "active.html", FS06_pdf: "control.pdf", FS14_pdf_named_html: "control.pdf", FS15_svg_named_png: "active.svg", FS21_pdf_openaction_js: "actions.pdf"};
  for (const row of rows) {
    const source = sources[row.id] ?? (row.filename.startsWith("control.") ? row.filename : null);
    if (source) row.head_hex = (await readFile(`${root}/${source}`)).toString("hex");
  }
  return rows;
}
export async function upload(request: APIRequestContext, user: FreshUser, c: Awaited<ReturnType<typeof corpus>>[number]) {
  const api = asUser(request, user);
  const result = await api.post(`${API_URL}/families/${user.familyId}/documents`, { multipart: {
    member_id: user.selfMemberId, document_type: "other", file: { name: c.filename, mimeType: c.declared_type ?? "application/octet-stream", buffer: Buffer.from(c.head_hex, "hex") },
  } });
  expect(result.status(), await result.text()).toBe(201);
  const [doc] = await result.json();
  await expect.poll(async () => {
    const state = await api.get(`${API_URL}/families/${user.familyId}/documents/${doc.id}`);
    expect(state.status()).toBe(200); return (await state.json()).scan_status;
  }, { timeout: 120_000 }).toBe("clean"); // A missing scanner is a failure, never a skip.
  return doc as { id: string; filename: string };
}
export async function watchExecution(page: Page, context: BrowserContext) {
  const dialogs: string[] = [], probes: string[] = [], popups: string[] = [];
  page.on("dialog", async d => { dialogs.push(d.message()); await d.dismiss(); });
  context.on("request", r => { if (r.url().includes("/__fs_execution_probe")) probes.push(r.url()); });
  page.on("popup", p => popups.push(p.url()));
  await page.addInitScript(() => {
    const w = window as Window & { fsExecutions: unknown[] }; w.fsExecutions = [];
    window.addEventListener("message", e => { if (e.data === "FS_EXEC") w.fsExecutions.push(e.data); });
  });
  return async () => {
    expect(dialogs).toEqual([]); expect(probes).toEqual([]); expect(popups).toEqual([]);
    expect(await page.evaluate(() => (window as Window & { fsExecutions: unknown[] }).fsExecutions)).toEqual([]);
  };
}
export async function openActualFilePreview(page: Page, documentId: string) { await page.goto(`/documents/${documentId}`); }
export async function expectPreviewSettled(page: Page, kind: string) {
  if (kind === "pdf") {
    const first = page.getByRole("img", {name: /^Page 1 of \d+$/});
    await expect(first).toBeVisible(); await expect(page.locator("iframe")).toHaveCount(0);
    // Real letters on the page: a blank canvas is the failure this guards against.
    await expect.poll(() => first.evaluate(canvas => {
      const {width, height} = canvas as HTMLCanvasElement;
      const pixels = width ? (canvas as HTMLCanvasElement).getContext("2d")!.getImageData(0, 0, width, height).data : [];
      let dark = 0; for (let i = 0; i < pixels.length; i += 4) if (pixels[i + 3] > 0 && pixels[i] < 100) dark++;
      return dark;
    })).toBeGreaterThan(20);
  }
  else if (kind === "unsupported") { await expect(page.getByText(FALLBACK).first()).toBeVisible(); await expect(page.locator("iframe,embed,object")).toHaveCount(0); }
  else await expect(page.locator("main img, main pre, main .prose-doc").or(page.getByText(FALLBACK, {exact: true})).first()).toBeVisible();
  await expect(page.locator("embed,object")).toHaveCount(0);
}
