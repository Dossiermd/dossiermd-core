import { expect, test } from "@playwright/test";
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
const root = new URL("../.e2e-archive/", import.meta.url);
const index = new URL("index.html", root).href;
const shard = fileURLToPath(new URL("viewer/data/documents-000.js", root));

test("file archive contains previews and refuses legacy, active and unapproved targets", async ({page}) => {
  const original = readFileSync(shard, "utf8");
  const prefix = original.slice(0, original.indexOf("push(") + 5);
  const delivery = JSON.parse(original.slice(prefix.length, original.lastIndexOf(");")));
  const rows = delivery[2].rows;
  expect(Array.isArray(rows)).toBe(true);
  const pdf = rows.find((r: {content_type: string}) => r.content_type === "application/pdf");
  const requests: string[] = [], executions: string[] = [];
  page.on("request", r => {if (/^https?:/.test(r.url())) requests.push(r.url());});
  page.on("dialog", async d => {executions.push(d.message()); await d.dismiss();});
  // The page's own Save link, never the nav's "Saved explanations".
  const save = () => page.locator("main#main").getByRole("link", {name: /^Save /});
  const open = async () => {
    // A full load each time: the same hash URL again would be a same-document navigation
    // and would never re-read the rewritten shard.
    await page.goto("about:blank");
    await page.goto(`${index}#/documents/${pdf.id}`);
    await expect(page.getByRole("status")).toContainText("Read-only copy of");
    await expect(page.locator("embed,object,iframe:not([sandbox=''])")).toHaveCount(0);
  };
  try {
    await open();
    await expect(page.locator("iframe")).toHaveAttribute("sandbox", "");
    await expect(page.locator("iframe")).toHaveAttribute("referrerpolicy", "no-referrer");
    await expect(save()).toHaveAttribute("download", `${pdf.id}.pdf`);
    for (const change of [{file_policy_version: undefined}, {scan_status: "pending"}, {scan_status: "blocked"}, {scan_status: undefined}, {file_path: "documents/evil.svg"}, {file_content_type: "image/png"}]) {
      const modified = rows.map((r: {id: string}) => r.id === pdf.id ? {...r, ...change} : r);
      writeFileSync(shard, `${prefix}${JSON.stringify([delivery[0], delivery[1], {...delivery[2], rows: modified}])});`);
      await open();
      await expect(page.locator("main iframe,main embed,main object")).toHaveCount(0);
      if (!("file_policy_version" in change)) await expect(save()).toHaveCount(0);
    }
    expect(requests).toEqual([]); expect(executions).toEqual([]);
  } finally { writeFileSync(shard, original); }
});
