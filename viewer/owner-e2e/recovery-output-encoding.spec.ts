/**
 * Output-encoding owner gate — mandatory, run by `playwright.owner.config.ts` only.
 *
 * Opens the portable archives the REAL backend exported after restoring a v1 and a v2 backup
 * under a different master key (`tests/test_scaling_backup.py::test_backups_restore_under_new_master`
 * with `DM_TEST_OUTPUT_ARCHIVE_DIR`). Each ZIP is validated (no absolute, traversal, control,
 * backslash or case-colliding entry) before extraction into its own temp folder, then opened
 * over `file://`: the hostile family and record titles must show literally, the original
 * document must be present byte for byte, and nothing may execute, navigate or reach the network.
 */
import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const SAFE_EXTRACT = `
import sys, zipfile, pathlib, unicodedata
src, dest = sys.argv[1], pathlib.Path(sys.argv[2])
seen = set()
with zipfile.ZipFile(src) as z:
    for info in z.infolist():
        name = info.filename
        parts = name.split("/")
        key = unicodedata.normalize("NFC", name).casefold()
        if (name.startswith("/") or "\\\\" in name or ".." in parts or "" in parts[:-1]
                or any(ord(c) < 32 or ord(c) == 127 for c in name) or key in seen):
            raise SystemExit("unsafe archive entry")
        seen.add(key)
    z.extractall(dest)
`;

for (const container of ["v1", "v2"]) {
  test(`restored ${container} archive renders hostile labels literally over file://`, async ({ page }) => {
    const zip = join(process.env.DM_TEST_OUTPUT_ARCHIVE_DIR ?? "", `restored-${container}.zip`);
    const dir = mkdtempSync(join(tmpdir(), `dmd-enc-${container}-`));
    try {
      execFileSync("python3", ["-I", "-c", SAFE_EXTRACT, zip, dir]);
      const json = <T,>(rel: string): T => JSON.parse(readFileSync(join(dir, rel), "utf8"));
      const family = json<{ name: string }>("data/family.json");
      const records = json<{ id: string; title: string }[]>("data/records.json");
      const [document] = json<{ id: string; file_path: string }[]>("data/documents.json");
      const hostile = records.find((r) => r.title.includes("<script>"));
      expect(family.name).toContain("<img");
      expect(hostile).toBeDefined();
      // Hashes written by the backend test next to the ZIP: the archive and its original.
      const expected = JSON.parse(
        readFileSync(join(process.env.DM_TEST_OUTPUT_ARCHIVE_DIR ?? "", `restored-${container}.sha256.json`), "utf8"),
      ) as { zip: string; document: string };
      expect(createHash("sha256").update(readFileSync(zip)).digest("hex")).toBe(expected.zip);
      const original = readFileSync(join(dir, document.file_path));
      expect(createHash("sha256").update(original).digest("hex")).toBe(expected.document);

      const problems: string[] = [];
      const requests: string[] = [];
      const dialogs: string[] = [];
      page.on("pageerror", (error) => problems.push(error.message));
      page.on("console", (m) => {
        if (m.type() === "error") problems.push(m.text());
      });
      page.on("request", (r) => {
        if (/^https?:/.test(r.url())) requests.push(r.url());
      });
      page.on("dialog", async (d) => {
        dialogs.push(d.message());
        await d.dismiss();
      });
      page.on("popup", (p) => problems.push(`popup ${p.url()}`));
      const index = pathToFileURL(join(dir, "index.html")).href;
      await page.goto(`${index}#/history?record=${hostile!.id}`);
      await expect(page).toHaveTitle(family.name);
      await expect(page.locator("main#main")).toContainText(hostile!.title.split(String.fromCharCode(0x2028))[0]);
      await expect(page.locator("img[src='x']")).toHaveCount(0);
      expect(requests).toEqual([]);
      expect(dialogs).toEqual([]);
      expect(problems).toEqual([]);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
}
