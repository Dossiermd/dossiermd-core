/**
 * Documents whose file was not servable when the archive was made.
 *
 * The exporter writes a pending or removed file's data row WITHOUT its bytes (`file_path`
 * null), so the viewer must say why the file is missing — in the app's own frozen copy,
 * imported from `@/lib/fileScan` — and must never link at a path the archive doesn't hold.
 */
import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { SCAN_BLOCKED_HINT, SCAN_BLOCKED_LABEL, SCAN_PENDING_LABEL } from "@/lib/fileScan";
import { ingest } from "~/data/loader";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { expectNoAxeViolations } from "~/test/axe";
import { FIXTURES } from "~/test/fixtures";
import { renderSection } from "~/test/render";
import { CollectionDetail, DocumentDetail, DocumentsIndex } from "./Documents";

const [PDF, DICOM, IMAGE] = FIXTURES.documents;
const COLLECTION = FIXTURES.collections[0];
const PENDING = { ...PDF, scan_status: "pending", file_path: null } satisfies typeof PDF;
const BLOCKED = { ...IMAGE, scan_status: "blocked", file_path: null } satisfies typeof IMAGE;
const BLOCKED_SLICE = { ...DICOM, scan_status: "blocked", file_path: null } satisfies typeof DICOM;
// A servable row whose bytes genuinely went missing at export: no scan story to tell.
const MISSING = {
  ...PDF,
  id: "doc-missing",
  filename: "missing-at-export.pdf",
  scan_status: "clean",
  file_path: null,
} satisfies typeof PDF;

beforeEach(() => {
  resetArchive();
  localStorage.clear();
  deliverFixtureArchive();
  // Same part number: REPLACES the fixture rows.
  ingest(["documents", 0, { rows: [PENDING, BLOCKED_SLICE, BLOCKED, MISSING] }]);
});
afterEach(() => {
  cleanup();
  resetArchive();
});

function showDocument(id: string) {
  return renderSection(<DocumentDetail />, { route: `/documents/${id}`, path: "/documents/:id" });
}

describe("a file still being checked when the archive was made", () => {
  it("says so, and offers no download or preview", () => {
    const { container } = showDocument(PENDING.id);
    expect(screen.getByText(SCAN_PENDING_LABEL)).toBeTruthy();
    expect(container.querySelector("a[download]")).toBeNull();
    expect(container.querySelector("embed")).toBeNull();
    expect(screen.queryByText(/In the archive at/)).toBeNull();
  });

  it("carries the label on its row in the index", () => {
    renderSection(<DocumentsIndex />, { route: "/documents" });
    const row = screen.getByRole("link", { name: /lipid-panel-2026-05\.pdf/ });
    expect(row.textContent).toContain(SCAN_PENDING_LABEL);
  });

  it("has no accessibility violations", async () => {
    const { container } = showDocument(PENDING.id);
    await expectNoAxeViolations(container);
  });
});

describe("a file removed by the security check", () => {
  it("says it was removed, and shows no image", () => {
    const { container } = showDocument(BLOCKED.id);
    expect(screen.getByText(SCAN_BLOCKED_LABEL)).toBeTruthy();
    expect(screen.getByText(SCAN_BLOCKED_HINT)).toBeTruthy();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("a[download]")).toBeNull();
  });

  it("shows a removed slice's tile without a preview", () => {
    const { container } = renderSection(<CollectionDetail />, {
      route: `/collections/${COLLECTION.id}`,
      path: "/collections/:id",
    });
    const tile = screen.getByRole("link", { name: /knee-mri-0001\.dcm/ });
    expect(tile.textContent).toContain(SCAN_BLOCKED_LABEL);
    expect(container.querySelector("img")).toBeNull();
  });
});

describe("a servable file whose bytes the archive doesn't hold", () => {
  it("says it wasn't included, without a scan label or the still-being-checked copy", () => {
    const { container } = showDocument(MISSING.id);
    expect(screen.getByText("This file wasn't included in the archive.")).toBeTruthy();
    expect(screen.queryByText(SCAN_PENDING_LABEL)).toBeNull();
    expect(container.textContent).not.toContain("still being checked");
    expect(container.querySelector("a[download]")).toBeNull();
  });
});
