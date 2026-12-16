/**
 * Documents, against a real fixture archive.
 *
 * The essential assertion is the PATH: every link must be the row's own `file_path`,
 * byte-for-byte. Reconstructing it from a slug and a filename would look right in a test that
 * built it the same wrong way, so these compare against the fixture row itself.
 */
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { FILE_UNAVAILABLE_LABEL, SCAN_PENDING_LABEL } from "@/lib/fileScan";
import { formatDate } from "@/lib/utils";
import { DicomPreview } from "~/components/DocumentPreview";
import { ingest } from "~/data/loader";
import { useMemberScope } from "~/data/scope";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { expectNoAxeViolations } from "~/test/axe";
import { FIXTURES, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { CollectionDetail, DocumentDetail, DocumentsIndex } from "./Documents";

const [PDF, DICOM, IMAGE] = FIXTURES.documents;
const COLLECTION = FIXTURES.collections[0];

beforeEach(() => {
  resetArchive();
  localStorage.clear();
  deliverFixtureArchive();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

function showDocument(id: string) {
  return renderSection(<DocumentDetail />, {
    route: `/documents/${id}`,
    path: "/documents/:id",
  });
}

describe("the documents index", () => {
  it("lists the selected person's loose files and their studies", () => {
    renderSection(<DocumentsIndex />, { route: "/documents" });
    expect(screen.getByRole("link", { name: /lipid-panel-2026-05\.pdf/ })).toBeTruthy();
    expect(screen.getByRole("link", { name: /Left knee MRI/ }).textContent).toContain("1 file");
    // The DICOM slice belongs to the study, so it isn't repeated in the loose-file list.
    expect(screen.queryByRole("link", { name: /knee-mri-0001\.dcm/ })).toBeNull();
  });

  it("sends a search result straight to that file", () => {
    renderSection(<DocumentsIndex />, {
      route: `/documents?doc=${PDF.id}`,
      path: "/documents",
    });
    expect(screen.getByTestId("route").textContent).toBe(`/documents/${PDF.id}`);
  });

  it("has no accessibility violations", async () => {
    const { container } = renderSection(<DocumentsIndex />, { route: "/documents" });
    await expectNoAxeViolations(container);
  });
});

describe("one document", () => {
  it("shows a custom name while downloads and previews keep the original path and extension", () => {
    ingest(["documents", 0, { rows: FIXTURES.documents.map((d) =>
      d.id === PDF.id ? { ...d, display_name: "Sleep test results" } : d,
    ) }]);
    const { container } = showDocument(PDF.id);
    expect(screen.getByRole("heading", { name: "Sleep test results" })).toBeTruthy();
    const download = container.querySelector<HTMLAnchorElement>("a[download]");
    expect(download?.getAttribute("download")).toBe(`${PDF.id}.pdf`);
    expect(download?.getAttribute("href")).toBe(PDF.file_path);
    expect(container.querySelector("iframe")?.getAttribute("src")).toBe(PDF.file_path);
  });

  it("links at the archive's own path for the file, verbatim", () => {
    const { container } = showDocument(PDF.id);
    const download = container.querySelector<HTMLAnchorElement>("a[download]");
    expect(download?.getAttribute("href")).toBe(PDF.file_path);
    expect(download?.getAttribute("download")).toBe(`${PDF.id}.pdf`);
    // …and the same path is what the embed points at.
    expect(container.querySelector("iframe")?.getAttribute("src")).toBe(PDF.file_path);
    expect(screen.getByText(PDF.file_path as string)).toBeTruthy();
  });

  it("renders an image with real alternative text", () => {
    showDocument(IMAGE.id);
    const img = screen.getByRole("img", { name: /rash-2021-02\.png/ });
    expect(img.getAttribute("src")).toBe(IMAGE.file_path);
  });

  it("shows the exporter's pre-rendered still for a scan", () => {
    showDocument(DICOM.id);
    const preview = screen.getByRole("img", { name: "Preview of knee-mri-0001.dcm" });
    expect(preview.getAttribute("src")).toBe(
      `viewer/previews/${DICOM.id}.png`,
    );
  });

  it("says WHY there is no preview, in the exporter's own words", () => {
    render(<DicomPreview doc={DICOM} preview={{ skipped: "an unsupported transfer syntax" }} />);
    expect(
      screen.getByText(
        "No preview was generated for this scan — an unsupported transfer syntax.",
      ),
    ).toBeTruthy();
  });

  it("still says so when the archive carries no preview entry at all", () => {
    render(<DicomPreview doc={DICOM} />);
    expect(screen.getByText("No preview was generated for this scan.")).toBeTruthy();
  });

  it("explains itself when the archive lists no such document", () => {
    showDocument("00000000-0000-4000-8000-00000000dead");
    expect(screen.getByText("This archive has no document with that address")).toBeTruthy();
  });
});

describe("a study", () => {
  it("shows one tile per slice, each opening the file", () => {
    renderSection(<CollectionDetail />, {
      route: `/collections/${COLLECTION.id}`,
      path: "/collections/:id",
    });
    const tile = screen.getByRole("link", { name: /knee-mri-0001\.dcm/ });
    expect(tile.getAttribute("href")).toBe(`/documents/${DICOM.id}`);
  });
});

describe("a forwarded email filed from the Inbox", () => {
  // Filing an Inbox item makes ONE collection ("Forwarded email · <date>", type `email`) that
  // holds the email itself (`email-<date>.eml`) and each attachment. The archive
  // carries them like any other files. A file:// page can't read an .eml's bytes, so the email
  // is offered as a download rather than previewed (tracked as an issue).
  const FILED = {
    ...COLLECTION,
    id: "0a0b0309-0000-4000-8000-000000000309",
    name: "Forwarded email · 30 Sep 2026",
    document_type: "email",
    collection_date: "2026-09-30",
    document_count: 2,
  } satisfies typeof COLLECTION;
  const EMAIL = {
    ...PDF,
    id: "0a0b0209-0000-4000-8000-000000000209",
    filename: "email-2026-09-30.eml",
    content_type: "message/rfc822",
    size_bytes: 412,
    document_type: "email",
    document_date: "2026-09-30",
    collection_id: FILED.id,
    linked_record_ids: [],
    file_path: `documents/${PDF.member_id}/0a0b0209-0000-4000-8000-000000000209.eml`,
    file_content_type: "message/rfc822",
  } satisfies typeof PDF;
  const ATTACHMENT = {
    ...PDF,
    id: "0a0b0210-0000-4000-8000-000000000210",
    filename: "cholesterol.pdf",
    document_date: "2026-09-30",
    collection_id: FILED.id,
    linked_record_ids: [],
    file_path: `documents/${PDF.member_id}/0a0b0210-0000-4000-8000-000000000210.pdf`,
  } satisfies typeof PDF;

  beforeEach(() => {
    // Re-deliver part 0 of each shard with the filed rows appended. Using the same part number
    // REPLACES the fixture rows rather than adding a second copy of them.
    ingest(["collections", 0, { rows: [...FIXTURES.collections, FILED] }]);
    ingest(["documents", 0, { rows: [...FIXTURES.documents, EMAIL, ATTACHMENT] }]);
  });

  it("lists the filed email as a collection labelled Email", () => {
    renderSection(<DocumentsIndex />, { route: "/documents" });
    const card = screen.getByRole("link", { name: /Forwarded email · 30 Sep 2026/ });
    expect(card.textContent).toContain("Email");
    expect(card.textContent).toContain("2 files");
    // Its files belong to the collection, so the loose-file list doesn't repeat them.
    expect(screen.queryByRole("link", { name: /email-2026-09-30\.eml/ })).toBeNull();
  });

  it("shows the email and its attachment as tiles, never as a scan with no preview", () => {
    renderSection(<CollectionDetail />, {
      route: `/collections/${FILED.id}`,
      path: "/collections/:id",
    });
    expect(
      screen.getByRole("link", { name: /email-2026-09-30\.eml/ }).getAttribute("href"),
    ).toBe(`/documents/${EMAIL.id}`);
    expect(screen.getByRole("link", { name: /cholesterol\.pdf/ }).getAttribute("href")).toBe(
      `/documents/${ATTACHMENT.id}`,
    );
    expect(screen.queryAllByText(/No preview was generated for this scan/)).toHaveLength(0);
  });

  it("keeps image and DICOM previews in mixed collections", () => {
    ingest(["documents", 0, {
      rows: [
        ...FIXTURES.documents.filter((doc) => doc.id !== IMAGE.id && doc.id !== DICOM.id),
        EMAIL,
        ATTACHMENT,
        { ...IMAGE, collection_id: FILED.id },
        { ...DICOM, collection_id: FILED.id },
      ],
    }]);
    renderSection(<CollectionDetail />, {
      route: `/collections/${FILED.id}`,
      path: "/collections/:id",
    });
    expect(screen.getByRole("img", { name: IMAGE.filename }).getAttribute("src")).toBe(
      IMAGE.file_path,
    );
    expect(screen.getByRole("img", { name: `Preview of ${DICOM.filename}` }).getAttribute("src")).toBe(
      `viewer/previews/${DICOM.id}.png`,
    );
    expect(screen.queryAllByText(/No preview was generated for this scan/)).toHaveLength(0);
  });

  it("offers the original .eml at its archive path, labelled Email", () => {
    const { container } = showDocument(EMAIL.id);
    expect(screen.getByText(/^Email · /)).toBeTruthy();
    const download = container.querySelector<HTMLAnchorElement>("a[download]");
    expect(download?.getAttribute("href")).toBe(EMAIL.file_path);
    expect(download?.getAttribute("download")).toBe(`${EMAIL.id}.eml`);
    expect(container.querySelector("embed")).toBeNull();
    expect(screen.getByText("This file cannot be previewed. Download it to open it with a compatible app.")).toBeTruthy();
  });

  it("has no accessibility violations on the collection page", async () => {
    const { container } = renderSection(<CollectionDetail />, {
      route: `/collections/${FILED.id}`,
      path: "/collections/:id",
    });
    await expectNoAxeViolations(container);
  });
});

// Record links and condition filters from the archive's own shards.
describe("records linked to a document or study", () => {
  const study = FIXTURES.collections[0];
  const slice = FIXTURES.documents.find((d) => d.collection_id === study.id)!;
  const linked = FIXTURES.records.find((r) => r.member_id === study.member_id)!;
  const eczema = FIXTURES.records.find((r) => r.title === "Eczema")!;

  it("opens the study's record at its person-addressed History card", () => {
    ingest(["collections", 0, { rows: [{ ...study, linked_record_ids: [linked.id] }] }]);
    ingest(["documents", 0, { rows: [{ ...slice, linked_record_ids: [linked.id] }] }]);
    renderSection(<CollectionDetail />, { route: `/collections/${study.id}`, path: "/collections/:id" });
    expect(screen.getByRole("link", { name: new RegExp(linked.title) }).getAttribute("href"))
      .toBe(`/history?member=${linked.member_id}&record=${linked.id}`);
  });

  it("labels a document's records as the app does and ignores another person's or a missing ID", () => {
    ingest(["documents", 0, { rows: [{ ...PDF, linked_record_ids: [linked.id, eczema.id, "no-such-record"] }] }]);
    showMember(eczema.member_id);
    showDocument(PDF.id);
    const section = screen.getByRole("region", { name: "Linked records" });
    expect(within(section).getAllByRole("link").map((a) => a.textContent)).toEqual(["Asthma · Maya Rivera"]);
  });

  it("an older archive's study, without the field, links nothing and fails nothing", () => {
    const { linked_record_ids: _omitted, ...oldStudy } = study;
    void _omitted;
    ingest(["collections", 0, { rows: [oldStudy] }]);
    renderSection(<CollectionDetail />, { route: `/collections/${study.id}`, path: "/collections/:id" });
    expect(screen.queryByRole("region", { name: "Linked records" })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("names a missing original and offers no file link for any row without bytes", () => {
    const { container } = renderSection(<DocumentsIndex />, { route: "/documents" });
    const pending = screen.getByRole("link", { name: /referral-2026-07\.pdf/ });
    expect(pending.textContent).toContain(SCAN_PENDING_LABEL);
    act(() => {
      ingest(["documents", 0, { rows: [{ ...PDF, file_path: null, file_available: false }] }]);
    });
    expect(screen.getByRole("link", { name: /lipid-panel-2026-05\.pdf/ }).textContent).toContain(FILE_UNAVAILABLE_LABEL);
    expect(container.querySelector("a[download]")).toBeNull();
  });
});

describe("the documents index's condition filter", () => {
  const chips = () =>
    within(screen.getByRole("group", { name: "Filter by condition" }))
      .getAllByRole("button")
      .map((b) => b.textContent);

  function Picker() {
    const { setMemberId } = useMemberScope();
    return (
      <>
        <button type="button" onClick={() => setMemberId(null)}>Show everyone</button>
        <button type="button" onClick={() => setMemberId(THEO)}>Show Theo</button>
        <DocumentsIndex />
      </>
    );
  }

  it("offers only the shown person's conditions; everyone's name their person", () => {
    showMember(null);
    renderSection(<DocumentsIndex />, { route: "/documents" });
    expect(chips()).toEqual(["All", "Asthma · Maya Rivera", "Eczema · Theo Rivera"]);
    cleanup();
    showMember(THEO);
    renderSection(<DocumentsIndex />, { route: "/documents" });
    expect(chips()).toEqual(["All", "Eczema"]);
  });

  it("dates a person's repeated title", () => {
    const asthma = FIXTURES.records[0];
    ingest(["records", 0, { rows: [
      { ...asthma, occurred_on: "2020-04-03" },
      { ...asthma, id: "asthma-again", title: " asthma ", occurred_on: null },
    ] }]);
    renderSection(<DocumentsIndex />, { route: "/documents" });
    expect(chips()).toEqual(["All", `Asthma · ${formatDate("2020-04-03")}`, "asthma · Date unknown"]);
  });

  it("filters the study card and loose files on their own links, and drops a stale choice", () => {
    renderSection(<Picker />, { route: "/documents" });
    fireEvent.click(screen.getByRole("button", { name: "Asthma" }));
    // The study is linked; the lipid panel and the private letter are; the referral is not.
    expect(screen.getByRole("link", { name: /Left knee MRI/ })).toBeTruthy();
    expect(screen.getByRole("link", { name: /lipid-panel-2026-05\.pdf/ })).toBeTruthy();
    expect(screen.getByRole("link", { name: /asthma-plan-letter-2026-02\.pdf/ })).toBeTruthy();
    expect(screen.queryByRole("link", { name: /referral-2026-07\.pdf/ })).toBeNull();
    // Switching person: Maya's Asthma is not on offer for Theo, so it no longer filters.
    fireEvent.click(screen.getByRole("button", { name: "Show Theo" }));
    expect(screen.getByRole("button", { name: "All" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("link", { name: /rash-2021-02\.png/ })).toBeTruthy();
  });

  it("says a failed record read failed, and Retry reads it again", () => {
    resetArchive();
    ingest(["boot", 0, fixtureBoot()]);
    for (const [key, rows] of Object.entries(FIXTURES)) {
      if (key !== "records" && rows.length) ingest([key, 0, { rows }]);
    }
    renderSection(<DocumentsIndex />, { route: "/documents" });
    act(() => {
      document.head.querySelector("script[src$='records-000.js']")!.dispatchEvent(new Event("error"));
    });
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("Could not load condition filters. Try again.");
    act(() => {
      fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    });
    act(() => {
      ingest(["records", 0, { rows: FIXTURES.records }]);
    });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(chips()).toEqual(["All", "Asthma"]);
  });
});
