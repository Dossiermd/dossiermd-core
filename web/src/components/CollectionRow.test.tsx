import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { CollectionRow } from "./CollectionRow";
import { api, ApiError } from "@/lib/api";
import { SCAN_BLOCKED_ERROR, SCAN_PENDING_HINT } from "@/lib/fileScan";
import type { DocumentCollection } from "@/lib/types";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";

vi.mock("@/lib/featureFlags", () => ({ useFeatureFlags: () => () => true }));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock("@/components/CornerstoneViewer", () => ({ CornerstoneViewer: () => <i data-testid="cs" /> }));
vi.mock("@/components/DicomSeriesViewer", () => ({ DicomSeriesViewer: () => <i data-testid="ds" /> }));
vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

const col = {
  id: "c1", member_id: "m1", name: "Knee MRI", document_type: "imaging", collection_date: null,
  document_count: 3, size_bytes: 10, created_at: "2026-09-01T00:00:00Z", linked_record_ids: [],
} as DocumentCollection;

const renderRow = (scanStatus?: string | null, collection: DocumentCollection = col) =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <CollectionRow familyId="fam" collection={collection} scanStatus={scanStatus} />
      </MemoryRouter>
    </QueryClientProvider>,
  );

afterEach(() => vi.restoreAllMocks());

describe("CollectionRow scan gating", () => {
  it("disables viewer, share and zip download with the hint while pending", () => {
    renderRow("pending");
    expect(screen.queryByTestId("cs")).toBeNull();
    expect(screen.queryByTestId("ds")).toBeNull();
    for (const name of [/advanced viewer for knee mri/i, /share knee mri/i, /download knee mri/i]) {
      const b = screen.getByRole("button", { name }) as HTMLButtonElement;
      expect(b.disabled).toBe(true);
      expect(b.ownerDocument.getElementById(b.getAttribute("aria-describedby")!)?.textContent).toBe(
        SCAN_PENDING_HINT,
      );
    }
  });

  it("does not approve missing collection status", () => {
    renderRow(undefined);
    expect(screen.queryByTestId("cs")).toBeNull();
    expect((screen.getByRole("button", { name: /download knee mri/i }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows the mapped scan copy when the zip download is refused", async () => {
    vi.spyOn(api, "downloadCollection").mockRejectedValue(new ApiError(410, SCAN_BLOCKED_ERROR));
    renderRow("clean");
    fireEvent.click(screen.getByRole("button", { name: /download knee mri/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(SCAN_BLOCKED_ERROR));
  });
});

describe("CollectionRow for a filed email", () => {
  const email = { ...col, id: "c2", name: "Forwarded email · 15 Oct 2026", document_type: "email", document_count: 2 } as DocumentCollection;

  it("opens the collection page, not the DICOM viewers", () => {
    renderRow(undefined, email);
    expect(screen.queryByTestId("ds")).toBeNull();
    expect(screen.queryByTestId("cs")).toBeNull();
    expect(screen.queryByRole("button", { name: /advanced viewer/i })).toBeNull();
    expect(screen.getByRole("link", { name: email.name }).getAttribute("href")).toBe("/collections/c2");
    expect(screen.getByText(/2 files/)).toBeTruthy();
  });
});


describe("CollectionRow account dates", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "America/New_York" });
  });
  afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

  it.each([["2026-06-22", "3 images · 22/06/2026 · 10 B", "3 images · 06/22/2026 · 10 B"], [null, "3 images · 10 B", "3 images · 10 B"], ["2026-02-29", "3 images · Date unavailable · 10 B", "3 images · Date unavailable · 10 B"]])(
    "formats optional civil dates and updates the mounted row: %s", (date, gb, us) => {
      renderRow(undefined, { ...col, collection_date: date });
      expect(screen.getByText(gb!)).toBeTruthy();
      act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }, { locale: "en-GB", timezone: "UTC" }));
      expect(screen.getByText(us!)).toBeTruthy();
    },
  );
});

it("generated collection saves keep the producer zip suffix", async () => {
  const id = "00000000-0000-0000-0000-000000000024";
  const raw = new Blob(["archive"], {type: "text/html"});
  vi.spyOn(api, "downloadCollection").mockResolvedValue(raw);
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  renderRow("clean", {...col, id, name: "result.html"});
  fireEvent.click(screen.getByRole("button", {name: "Download result.html"}));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect((click.mock.contexts[0] as HTMLAnchorElement).download).toBe(`${id}.zip`);
});
