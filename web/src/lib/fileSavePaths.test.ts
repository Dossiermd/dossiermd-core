import { afterEach, expect, it, vi } from "vitest";
import { downloadGeneratedFile, downloadSafeFile } from "./utils";
const id = "00000000-0000-0000-0000-000000000024";
afterEach(() => vi.restoreAllMocks());
function saves() {
  const url = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:save");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  return { url, click };
}
it.each(["svg", "html"])("raw %s never becomes an active saved filename", async (suffix) => {
  const { url, click } = saves();
  const raw = new Blob(["<svg onload=\"alert('FS_EXEC')\"></svg>"], { type: "image/png" });
  await downloadSafeFile(id, `result.${suffix}`, raw.type, raw);
  expect((click.mock.contexts[0] as HTMLAnchorElement).download).toBe(`${id}.bin`);
  const result = url.mock.calls[0][0] as Blob;
  expect(result.type).toBe("application/octet-stream");
  expect(await result.text()).toBe(await raw.text());
});
it.each(["zip", "enc", "json", "csv", "md", "pdf"] as const)("generated %s retains its producer format", async (format) => {
  const { url, click } = saves();
  const raw = new Blob(["DMARC1\x00\x00 synthetic original"], { type: "text/html" });
  downloadGeneratedFile(id, format, raw);
  expect((click.mock.contexts[0] as HTMLAnchorElement).download).toBe(`${id}.${format}`);
  expect(await (url.mock.calls[0][0] as Blob).text()).toBe(await raw.text());
});

it("recent-auth publication ignores hostile filename headers", async () => {
  const { publishRecentDownload } = await import("./recentAuth");
  const { url, click } = saves();
  const blob = new Blob(["zip bytes"], { type: "text/html" });
  publishRecentDownload({blob, filename: "report.html"}, () => true, id, "zip");
  expect((click.mock.contexts[0] as HTMLAnchorElement).download).toBe(`${id}.zip`);
  expect((url.mock.calls[0][0] as Blob).type).toBe("application/zip");
});
