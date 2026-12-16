import { expect, test } from "@playwright/test";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const directory = process.env.DM_VIEWER_DRILL_ARCHIVE_DIR;
if (!directory) throw new Error("Set DM_VIEWER_DRILL_ARCHIVE_DIR to the freshly unpacked fictional restored archive.");
const root = path.resolve(directory);
for (const file of ["index.html", "manifest.json", "data/members.json", "data/records.json", "data/documents.json", "viewer/data/boot.js"]) {
  if (!existsSync(path.join(root, file))) throw new Error(`Restored archive is missing ${file}`);
}
const members = JSON.parse(readFileSync(path.join(root, "data/members.json"), "utf8")) as { id: string }[];
const records = JSON.parse(readFileSync(path.join(root, "data/records.json"), "utf8")) as { title: string; member_id: string; excluded_from_processing?: boolean }[];
const documents = JSON.parse(readFileSync(path.join(root, "data/documents.json"), "utf8")) as { filename: string; file_path: string }[];
const record = records.find(row => row.title === "SCALEBACKUPsecretDiagnosis");
if (record?.excluded_from_processing !== true) {
  throw new Error("The scaling drill record must be private (excluded_from_processing=true); select a private test_backup_v2_zip_round_trip archive.");
}
const member = members.find(row => row.id === record?.member_id);
if (!member) throw new Error("Restored archive does not contain the scaling drill's fictional person and record.");
const index = pathToFileURL(path.join(root, "index.html")).href;

test("restored private originals, measurement and clean document render with no network", async ({ page, context }) => {
  const requests: string[] = [];
  const problems: string[] = [];
  context.on("request", request => {
    if (/^https?:/.test(request.url())) requests.push(new URL(request.url()).origin);
  });
  await context.route(/^https?:/, route => route.abort());
  page.on("pageerror", error => problems.push(error.message));
  page.on("console", message => { if (message.type() === "error") problems.push(message.text()); });
  await page.goto(`${index}#/person/${member.id}`);
  await expect(page.getByRole("status")).toContainText("Read-only copy of");
  const main = page.locator("main#main");
  await expect(main).toContainText("SCALEBACKUPsecretDiagnosis");
  if (members.length > 1) await page.getByRole("combobox", { name: "Show data for" }).selectOption(member.id);
  await page.evaluate(() => { window.location.hash = "/measurements/weight"; });
  await expect(main).toContainText("72.5");
  await page.evaluate(() => { window.location.hash = "/documents"; });
  await expect(main).toContainText("report.pdf");
  const document = documents.find(row => row.filename === "report.pdf");
  expect(document?.file_path).toBeTruthy();
  const file = path.resolve(root, document!.file_path);
  expect(file.startsWith(root + path.sep)).toBe(true);
  expect(readFileSync(file)).toEqual(Buffer.from("%PDF-1.4 scale-backup-doc-bytes"));
  expect(requests).toEqual([]);
  expect(problems).toEqual([]);
  await expect(page.getByText("Plan & limits", { exact: true })).toHaveCount(0);
});
