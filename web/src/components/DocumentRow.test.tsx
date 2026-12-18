import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DocumentRow } from "./DocumentRow";
import { api } from "@/lib/api";
import { SCAN_PENDING_HINT } from "@/lib/fileScan";
import type { DocumentMeta } from "@/lib/types";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";

const flags = vi.hoisted(() => ({ extraction: true }));
vi.mock("@/lib/featureFlags", () => ({ useFeatureFlags: () => (key: string) => key !== "lab_extraction" || flags.extraction }));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
// The "Understand this record" button (record explanations) reads the signed-in user and its own
// queries; not what is under test here.
vi.mock("@/components/record-explanations/UnderstandRecordButton", () => ({
  UnderstandRecordButton: () => null,
}));

const document = {
  id: "document-1",
  member_id: "person-2",
  collection_id: null,
  filename: "results.pdf",
  content_type: "application/pdf",
  size_bytes: 1000,
  scan_status: "clean",
  document_type: "lab_report",
  document_date: "2026-09-01",
  exclude_from_processing: false,
  parse_status: "parsed",
  extracted_count: 3,
  created_at: "2026-09-01T00:00:00Z",
  linked_record_ids: [],
  tags: [],
} as DocumentMeta;

describe("DocumentRow extraction link", () => {
  it("carries the document owner into the review flow", () => {
    const queryClient = new QueryClient();
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <DocumentRow familyId="family-1" doc={document} />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByRole("link", { name: /review 3 readings/i }).getAttribute("href")).toBe(
      "/documents/extract?doc=document-1&member=person-2",
    );
  });

  it("says the text was read, never that a report has no results, and keeps a review entry point", () => {
    render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
      <DocumentRow familyId="family-1" doc={{ ...document, extracted_count: 0 }} />
    </MemoryRouter></QueryClientProvider>);
    expect(screen.getByText("Text read")).toBeTruthy();
    expect(screen.queryByText(/No results recognised/)).toBeNull();
    expect(screen.getByRole("link", { name: "Review document results" }).getAttribute("href")).toBe(
      "/documents/extract?doc=document-1&member=person-2",
    );
  });

  it("offers manual entry when automatic suggestions are unavailable", () => {
    flags.extraction = false;
    try {
      render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
        <DocumentRow familyId="family-1" doc={document} />
      </MemoryRouter></QueryClientProvider>);
      expect(screen.getByText("Text read")).toBeTruthy();
      expect(screen.getByRole("link", { name: "Add lab results" }).getAttribute("href")).toBe("/documents/document-1");
      expect(screen.queryByRole("link", { name: /Review 3 readings/ })).toBeNull();
    } finally { flags.extraction = true; }
  });
});

// Once the readings are reviewed the row stops inviting a review, but can still reopen it.
describe("DocumentRow note on a letter", () => {
  it("never shows lab wording on a letter with no suggestions", () => {
    render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
      <DocumentRow familyId="family-1" doc={{ ...document, document_type: "letter", extracted_count: 0 }} />
    </MemoryRouter></QueryClientProvider>);
    expect(screen.getByText("Text read")).toBeTruthy();
    expect(screen.queryByText(/No results recognised|lab results by hand/)).toBeNull();
  });
});

describe("DocumentRow after the readings are reviewed", () => {
  it("shows a quiet reviewed link instead of the review prompt", () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <DocumentRow
            familyId="family-1"
            doc={{ ...document, extraction_reviewed_at: "2026-09-02T10:00:00Z" }}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.queryByRole("link", { name: /review 3 readings/i })).toBeNull();
    expect(screen.getByRole("link", { name: /readings reviewed/i }).getAttribute("href")).toBe(
      "/documents/extract?doc=document-1&member=person-2",
    );
  });
});

// Background virus check: pending -> badge + disabled controls, no request;
// blocked -> "Removed" with the controls hidden.
describe("DocumentRow scan state", () => {
  const renderRow = (scan_status: DocumentMeta["scan_status"]) =>
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <DocumentRow familyId="family-1" doc={{ ...document, scan_status }} />
        </MemoryRouter>
      </QueryClientProvider>,
    );

  it("disables download with the hint while pending and makes no request", () => {
    const spy = vi.spyOn(api, "downloadDocument");
    renderRow("pending");
    expect(screen.getAllByText(/Checking file…/).length).toBeGreaterThan(0);
    const button = screen.getByRole("button", { name: /download results\.pdf/i });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    const describedBy = button.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    expect(button.ownerDocument.getElementById(describedBy!)?.textContent).toBe(SCAN_PENDING_HINT);
    fireEvent.click(button);
    expect(spy).not.toHaveBeenCalled();
    spy.mockRestore();
  });

  it("disables Share with the hint while pending", () => {
    renderRow("pending");
    const share = screen.getByRole("button", { name: /share results\.pdf/i });
    expect((share as HTMLButtonElement).disabled).toBe(true);
    const describedBy = share.getAttribute("aria-describedby");
    expect(share.ownerDocument.getElementById(describedBy!)?.textContent).toBe(SCAN_PENDING_HINT);
  });

  it("hides Share when blocked", () => {
    renderRow("blocked");
    expect(screen.queryByRole("button", { name: /share results\.pdf/i })).toBeNull();
  });

  it("shows Removed and hides the download control when blocked", () => {
    renderRow("blocked");
    expect(screen.getAllByText(/Removed/).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: /download results\.pdf/i })).toBeNull();
  });

  it("shows no scan badge for a clean file", () => {
    renderRow("clean");
    expect(screen.queryByText(/Checking file…/)).toBeNull();
    expect(
      (screen.getByRole("button", { name: /download results\.pdf/i }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });
});


describe("DocumentRow account dates", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "America/New_York" });
  });
  afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

  it.each([["2026-06-22", "22/06/2026 · ", "06/22/2026 · "], [null, "", ""], ["2026-02-29", "Date unavailable · ", "Date unavailable · "]])(
    "formats optional civil dates and updates the mounted metadata: %s", (date, gb, us) => {
      render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
        <DocumentRow familyId="family-1" doc={{ ...document, document_date: date }} />
      </MemoryRouter></QueryClientProvider>);
      const metadata = () => screen.getByText(/1000 B · /);
      expect(metadata().textContent).toBe(`${gb}1000 B · Parsed`);
      act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }, { locale: "en-GB", timezone: "UTC" }));
      expect(metadata().textContent).toBe(`${us}1000 B · Parsed`);
    },
  );
});


it.each(["result.svg", "result.html"])("saves %s as opaque binary", async (filename) => {
  const id = "00000000-0000-0000-0000-000000000024";
  const bytes = new Blob(["<svg onload=\"alert('FS_EXEC')\"></svg>"], { type: "image/png" });
  const fetch = vi.spyOn(api, "downloadDocument").mockResolvedValue(bytes);
  const url = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:safe-save");
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  try {
    render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
      <DocumentRow familyId="family-1" doc={{ ...document, id, filename, scan_status: "clean" }} />
    </MemoryRouter></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: `Download ${filename}` }));
    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    expect((click.mock.contexts[0] as HTMLAnchorElement).download).toBe(`${id}.bin`);
    const saved = url.mock.calls[0][0] as Blob;
    expect(saved.type).toBe("application/octet-stream");
    expect(await saved.text()).toBe(await bytes.text());
  } finally { fetch.mockRestore(); url.mockRestore(); click.mockRestore(); }
});

it("does not publish a download after the row leaves", async () => {
  let resolve!: (blob: Blob) => void;
  vi.spyOn(api, "downloadDocument").mockReturnValue(new Promise(r => { resolve = r; }));
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  const view = render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    <DocumentRow familyId="family-1" doc={document} />
  </MemoryRouter></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", {name: `Download ${document.filename}`}));
  view.unmount();
  resolve(new Blob(["%PDF-1.7"], {type: "application/pdf"}));
  await new Promise(r => setTimeout(r, 30));
  expect(click).not.toHaveBeenCalled();
});

// A missing original offers no Share and no Download — not even a disabled
// "still being checked" one — whatever its stored scan state (the real ShareLinkDialog).
describe("DocumentRow missing original", () => {
  it.each(["pending", "clean", "blocked"])("offers no byte or share action (%s)", (status) => {
    render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
      <DocumentRow familyId="family-1" doc={{ ...document, scan_status: status, file_available: false } as DocumentMeta} />
    </MemoryRouter></QueryClientProvider>);
    expect(screen.queryByRole("button", { name: /^Download / })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Share / })).toBeNull();
    expect(screen.queryByText(SCAN_PENDING_HINT)).toBeNull();
    expect(screen.getByText("Original not included")).toBeTruthy();
  });

  it("still offers Download and Share for an available file", () => {
    render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
      <DocumentRow familyId="family-1" doc={document} />
    </MemoryRouter></QueryClientProvider>);
    expect(screen.getByRole("button", { name: /^Download / })).toBeTruthy();
    expect(screen.getByRole("button", { name: /^Share / })).toBeTruthy();
  });
});

// The row's explicit action is the canonical preparation — one direct call per tap.
describe("DocumentRow preparation", () => {
  it("prepares once on a double tap and never retries by itself", async () => {
    let finish!: (value: DocumentMeta) => void;
    const reparse = vi.spyOn(api, "reparseDocument").mockReturnValue(new Promise(resolve => { finish = resolve; }));
    try {
      render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
        <DocumentRow familyId="family-1" doc={{ ...document, parse_status: "failed", extracted_count: 0 }} />
      </MemoryRouter></QueryClientProvider>);
      const button = screen.getByRole("button", { name: /^Re-parse / });
      fireEvent.click(button);
      fireEvent.click(button);
      expect(reparse).toHaveBeenCalledTimes(1);
      expect(reparse).toHaveBeenCalledWith("family-1", "document-1");
      await act(async () => finish({ ...document, parse_status: "pending" }));
      await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
      expect(reparse).toHaveBeenCalledTimes(1);
    } finally {
      reparse.mockRestore();
    }
  });
});
