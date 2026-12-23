import { render, cleanup } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { safeArchiveTarget, archivePreviewKind } from "./fileTargets";
import { DocumentPreview } from "../components/DocumentPreview";
import type { DocumentRow } from "./datasets";
import { FIXTURES, FIXTURE_MANIFEST } from "../test/fixtures";
const id = "00000000-0000-0000-0000-000000000024";
const doc = { id, filename: "Original.pdf", content_type: "application/pdf", scan_status: "clean", document_type: "other", size_bytes: 20,
  file_path: `documents/${id}/${id}.pdf`, file_content_type: "application/pdf", file_policy_version: 1, preview_kind: "pdf" } as DocumentRow;
afterEach(cleanup);
it.each(["../evil.svg", "https://example.test/x.png", "//x/y.pdf", "x\\y.png", "documents/x/%2e%2e/a.pdf", "documents/x/a.svg", "documents/x/a.html", "documents/x/a.pdf?next=x", "documents/x/a.pdf#x", "documents/x/%252e%252e/a.pdf", "documents/x/./a.pdf"])("refuses %s", path => expect(safeArchiveTarget(path, "document")).toBeNull());
it("requires attestation and approved scan state before embedding", () => {
  expect(archivePreviewKind(doc)).toBe("pdf");
  for (const row of [{ ...doc, file_policy_version: undefined }, { ...doc, scan_status: undefined }, { ...doc, preview_kind: "image" }, { ...doc, file_content_type: "image/png" }, { ...doc, file_content_type: undefined }])
    expect(archivePreviewKind(row)).toBe("unsupported");
});
it("contains attested PDF previews and keeps safe download names", () => {
  const view = render(<DocumentPreview doc={doc} />);
  expect(view.getByTitle(/Original.pdf/).getAttribute("sandbox")).toBe("");
  expect(view.container.querySelector("embed,object")).toBeNull();
  expect(view.getByRole("link", { name: /Save/ }).getAttribute("download")).toBe(`${id}.pdf`);
});
it.each([undefined, "pending", "blocked"])("never emits a target for verdict %s", status => {
  const view = render(<DocumentPreview doc={{ ...doc, scan_status: status } as DocumentRow} />);
  expect(view.container.querySelector("iframe,img,embed,object,a[href]")).toBeNull();
});
it("legacy passive files download without embedding; active paths require re-export", () => {
  const view = render(<DocumentPreview doc={{ ...doc, file_policy_version: undefined }} />);
  expect(view.container.querySelector("iframe,img,embed,object")).toBeNull();
  expect(view.getByRole("link", { name: /Save/ })).toBeTruthy();
  view.rerender(<DocumentPreview doc={{ ...doc, filename: "x.svg", file_path: "documents/old/x.svg" }} />);
  expect(view.container.querySelector("a[href],iframe,img")).toBeNull();
  expect(view.getByText("Import this archive and export it again to create safe file links.")).toBeTruthy();
});
// The exporter writes the STORED type as `content_type` and the classifier's type for the file it
// wrote as `file_content_type`; links follow the latter, so a stored text/csv exported as .txt keeps
// its link instead of being told to re-export.
it("checks an attested path against the exporter's classified type, not the stored one", () => {
  const csv = { ...doc, filename: "labs.csv", content_type: "text/csv", file_content_type: "text/plain", preview_kind: "text",
    file_path: `documents/${id}/${id}.txt` } as DocumentRow;
  expect(archivePreviewKind(csv)).toBe("text");
  const view = render(<DocumentPreview doc={csv} />);
  expect(view.getByRole("link", { name: /labs.csv/ }).getAttribute("download")).toBe(`${id}.txt`);
  expect(view.queryByText("Import this archive and export it again to create safe file links.")).toBeNull();
});
it.each([
  ["text/html", 1], ["application/vnd.ms-excel", 1], ["text/html", undefined],
])("offers any .bin target (stored %s, policy %s) as an inert download only", (contentType, version) => {
  const bin = { ...doc, filename: "export.csv", content_type: contentType, file_content_type: "application/octet-stream",
    file_policy_version: version, preview_kind: "unsupported", file_path: `documents/${id}/${id}.bin` } as DocumentRow;
  expect(archivePreviewKind(bin)).toBe("unsupported");
  const view = render(<DocumentPreview doc={bin} />);
  expect(view.getByRole("link", { name: /export.csv/ }).getAttribute("download")).toBe(`${id}.bin`);
  expect(view.container.querySelector("iframe,img,embed,object")).toBeNull();
});
it("offers a HEIC photo under its own suffix, as a download only", () => {
  const heic = { ...doc, filename: "IMG_0001.HEIC", content_type: "image/heic", file_content_type: "image/heic",
    preview_kind: "unsupported", file_path: `documents/${id}/${id}.heic` } as DocumentRow;
  expect(archivePreviewKind(heic)).toBe("unsupported");
  const view = render(<DocumentPreview doc={heic} />);
  expect(view.getByRole("link", { name: /IMG_0001.HEIC/ }).getAttribute("download")).toBe(`${id}.heic`);
  expect(view.container.querySelector("iframe,img,embed,object")).toBeNull();
  // The path and the attested type must still agree.
  view.rerender(<DocumentPreview doc={{ ...heic, file_content_type: "image/png" } as DocumentRow} />);
  expect(view.container.querySelector("a[href]")).toBeNull();
});
it("keeps active original labels as text over a bin target", () => {
  const view = render(<DocumentPreview doc={{ ...doc, filename: "evil.html", content_type: "application/octet-stream", preview_kind: "unsupported", file_path: `documents/${id}/${id}.bin` }} />);
  expect(view.getByRole("link", { name: /evil.html/ }).getAttribute("download")).toBe(`${id}.bin`);
  expect(view.container.querySelector("iframe,img,embed,object")).toBeNull();
});

// The standing viewer fixture archive keeps ONE fixed clock, its own export instant: every
// "as of the export" view is anchored to it, and no file version can postdate the archive.
const FIXTURE_ARCHIVE_EXPORTED_AT = "2026-07-21T09:15:00+00:00";
it("keeps fixture attestation, photo versions and archive clocks fixed", () => {
  const manifest = FIXTURE_MANIFEST;
  expect(manifest.created_at).toBe(FIXTURE_ARCHIVE_EXPORTED_AT);
  expect(manifest.viewer_context?.captured_at).toBe(FIXTURE_ARCHIVE_EXPORTED_AT);
  expect(manifest.file_policy_version).toBe(1);
  for (const row of FIXTURES.documents) {
    expect(row.file_policy_version).toBe(1);
    expect(row.created_at).toBe(FIXTURE_ARCHIVE_EXPORTED_AT);
    // A pending/removed file has no bytes to classify (fixture rows).
    if (row.file_path === null) continue;
    expect(archivePreviewKind(row)).not.toBe("unsupported");
    expect(row.file_path).toContain(row.id);
  }
  for (const row of FIXTURES.members.filter(r => r.photo_path)) {
    expect(row.photo_updated_at).toBe(FIXTURE_ARCHIVE_EXPORTED_AT);
    expect(archivePreviewKind({...row, file_path: row.photo_path, scan_status: row.photo_scan_status, content_type: row.photo_content_type,
      file_content_type: row.photo_file_content_type})).toBe("image");
  }
});
