import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ImportPreviewCard } from "@/components/ImportPreviewCard";
import { SharingAccessCard } from "@/components/SharingAccessCard";
import { UploadCollectionDialog } from "@/components/UploadCollectionDialog";
import { api } from "@/lib/api";
import type { DocumentMeta, ImportPreview, ImportRun, MedicalRecord, Member } from "@/lib/types";
import { ConfirmSenderPage } from "@/pages/ConfirmSenderPage";
import { DocumentsPage } from "@/pages/DocumentsPage";
import { ForgotPasswordPage } from "@/pages/ForgotPasswordPage";
import { UnitContext } from "@/providers/UnitProvider";
import { dropCapability, landOn } from "@/test/capability";
import { cleanupFlagHarness, renderFlagHarness } from "@/test/featureFlagHarness";

vi.mock("@/components/record-explanations/UnderstandRecordButton", () => ({
  UnderstandRecordButton: () => null,
}));
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: { id: "user-1" } }),
}));

const alex = {
  id: "alex",
  display_name: "Alex Morgan",
  relationship_label: null,
  sex: null,
  birth_year: null,
  birth_date: null,
  is_deceased: false,
  deceased_on: null,
  deceased_on_approximate: false,
  blood_type: null,
  is_self: true,
  user_id: "user-1",
  has_photo: false,
  linked_unit_name: null,
} as Member;

afterEach(() => {
  cleanup();
  cleanupFlagHarness();
  dropCapability();
  vi.restoreAllMocks();
});

describe("first uploads, imports and links", () => {
  it("DocumentsPage distinguishes filtered empty results from having no documents and clears filters", async () => {
    const doc = {
      id: "doc-1",
      member_id: "alex",
      collection_id: null,
      filename: "blood-panel.pdf",
      display_name: "Annual blood panel",
      content_type: "application/pdf",
      size_bytes: 1200,
      scan_status: "clean",
      document_type: "lab_report",
      document_date: "2026-06-01",
      exclude_from_processing: false,
      parse_status: "skipped",
      extracted_count: 0,
      created_at: "2026-06-01T10:00:00Z",
      linked_record_ids: [],
      tags: [],
    } as DocumentMeta;

    vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
    vi.spyOn(api, "listMembers").mockResolvedValue([alex]);
    vi.spyOn(api, "unitUsage").mockResolvedValue({ member_seats: null, user_seats: null, members: 1, users: 1 } as never);
    vi.spyOn(api, "listNotifications").mockResolvedValue([]);
    vi.spyOn(api, "listCollections").mockResolvedValue([]);
    vi.spyOn(api, "listRecords").mockResolvedValue([] as MedicalRecord[]);
    vi.spyOn(api, "listDocuments").mockImplementation(async (_family, filters) =>
      filters?.document_type && filters.document_type !== "lab_report" ? [] : [doc],
    );

    renderFlagHarness(<DocumentsPage />, { domains: true, path: "/documents?member=alex" });
    expect(await screen.findByText("Annual blood panel")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Filter by type"), { target: { value: "imaging" } });
    expect(await screen.findByText("No documents match these filters")).toBeTruthy();
    expect(screen.queryByText("No documents yet")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(await screen.findByText("Annual blood panel")).toBeTruthy();
  });

  it("DocumentsPage tells a person without documents to add one, not to clear a filter they never set", async () => {
    const other = { id: "doc-2", member_id: "sam", filename: "a.pdf", document_date: "2026-06-01", tags: [] } as unknown as DocumentMeta;
    vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
    vi.spyOn(api, "listMembers").mockResolvedValue([alex, { ...alex, id: "sam", display_name: "Sam" }]);
    vi.spyOn(api, "unitUsage").mockResolvedValue({ member_seats: null, user_seats: null, members: 2, users: 1 } as never);
    vi.spyOn(api, "listNotifications").mockResolvedValue([]);
    vi.spyOn(api, "listCollections").mockResolvedValue([]);
    vi.spyOn(api, "listRecords").mockResolvedValue([] as MedicalRecord[]);
    vi.spyOn(api, "listDocuments").mockImplementation(async (_family, filters) =>
      filters?.member_id === "alex" ? [] : [other],
    );
    renderFlagHarness(<><Link to="/documents?member=alex">Alex only</Link><DocumentsPage /></>, { domains: true, path: "/documents?member=sam" });
    // The page starts on the newest year of the first person's documents.
    await waitFor(() => expect((screen.getByLabelText("Filter by year") as HTMLSelectElement).value).toBe("2026"));
    fireEvent.click(screen.getByRole("link", { name: "Alex only" }));
    expect(await screen.findByText("No documents yet")).toBeTruthy();
    expect(screen.queryByText("No documents match these filters")).toBeNull();
  });

  it("DocumentsPage counts scan collections as documents when a filter hides them", async () => {
    vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
    vi.spyOn(api, "listMembers").mockResolvedValue([alex]);
    vi.spyOn(api, "unitUsage").mockResolvedValue({ member_seats: null, user_seats: null, members: 1, users: 1 } as never);
    vi.spyOn(api, "listNotifications").mockResolvedValue([]);
    vi.spyOn(api, "listCollections").mockResolvedValue([
      { id: "col-1", member_id: "alex", name: "Knee MRI", document_type: "imaging", document_count: 12, created_at: "2026-06-01T10:00:00Z", linked_record_ids: [] },
    ] as never);
    vi.spyOn(api, "listRecords").mockResolvedValue([{ id: "cond-1", member_id: "alex", record_type: "condition", title: "Asthma" }] as MedicalRecord[]);
    vi.spyOn(api, "listDocuments").mockResolvedValue([]);
    renderFlagHarness(<DocumentsPage />, { domains: true, path: "/documents?member=alex" });
    expect(await screen.findByText("Knee MRI")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "Asthma" }));
    expect(await screen.findByText("No documents match these filters")).toBeTruthy();
  });

  it("UploadCollectionDialog states accurate storage encryption, plain copy, proper pluralisation, and inline validation", async () => {
    vi.spyOn(api, "unitUsage").mockResolvedValue({
      default_private: false,
      upload_limits: { file_bytes: 25 * 1024 * 1024, total_bytes: 100 * 1024 * 1024, files: 200 },
    } as never);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <UploadCollectionDialog familyId="fam-1" members={[alex]} open onOpenChange={() => {}} />
      </QueryClientProvider>,
    );

    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toContain("encrypted before they’re stored");
    expect(dialog.textContent).not.toContain("encrypted before upload");
    expect(dialog.textContent).not.toContain("DICOM");

    fireEvent.submit(dialog.querySelector("form")!);
    expect(await within(dialog).findByText("Choose a folder or files to upload.")).toBeTruthy();

    const fileInput = dialog.querySelector("#col-files")!;
    fireEvent.change(fileInput, { target: { files: [new File(["x"], "scan.zip")] } });
    expect(within(dialog).getByText("1 file selected")).toBeTruthy();
    expect(within(dialog).getByRole("button", { name: "Upload 1 file" })).toBeTruthy();
    expect(within(dialog).queryByText("Choose a folder or files to upload.")).toBeNull();
  });

  it("ForgotPasswordPage includes email autofill, plain-English code hint, and role=status confirmation", async () => {
    vi.spyOn(api, "requestPasswordReset").mockResolvedValue(undefined as never);
    render(
      <MemoryRouter>
        <ForgotPasswordPage />
      </MemoryRouter>,
    );

    const emailInput = screen.getByLabelText("Email") as HTMLInputElement;
    expect(emailInput.autocomplete).toBe("email");
    expect(
      screen.getByText(/Leave this blank unless you were asked to wait/),
    ).toBeTruthy();

    await userEvent.type(emailInput, "pat@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Send reset link" }));
    const status = await screen.findByRole("status");
    expect(status.textContent).toContain("pat@example.com");
  });

  it("ImportPreviewCard offers View readings after a committed import", () => {
    const onViewReadings = vi.fn();
    const preview = {
      run_id: "run-1",
      member_id: "alex",
      format: "csv",
      filename: "bp.csv",
      staged: 3,
      duplicates: 0,
      skipped: 0,
      rows: 3,
      truncated: 0,
      series: [],
      issues: [],
      rejected: [],
      normalised_units: {},
      format_certain: true,
    } as unknown as ImportPreview;
    const result = {
      id: "run-1",
      created: 3,
      duplicates: 0,
      skipped: 0,
      rows: 3,
      truncated: 0,
      status: "committed",
      filename: "bp.csv",
      created_at: "2026-06-01T10:00:00Z",
    } as unknown as ImportRun;

    render(
      <ImportPreviewCard
        preview={preview}
        result={result}
        members={[alex]}
        formats={[{ value: "csv", label: "Generic CSV" }]}
        onMemberChange={() => {}}
        onFormatChange={() => {}}
        onCommit={() => {}}
        onDone={() => {}}
        onViewReadings={onViewReadings}
      />,
    );

    const viewBtn = screen.getByRole("button", { name: "View readings" });
    fireEvent.click(viewBtn);
    expect(onViewReadings).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { name: "Import another file" })).toBeTruthy();
  });

  it("ConfirmSenderPage provides clear next-step links after confirmation", async () => {
    vi.spyOn(api, "verifyTrustedSender").mockResolvedValue({ confirmed: true });
    const { cleanPath } = landOn("/confirm-sender#token=tok_abcdefghijklmnop");
    render(
      <MemoryRouter initialEntries={[cleanPath]}>
        <ConfirmSenderPage />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Confirm address" }));
    expect(await screen.findByText("Address confirmed")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Go to inbox" }).getAttribute("href")).toBe("/inbox");
  });

  it("SharingAccessCard confirms Clear all past shares and names the item in Revoke confirmation", async () => {
    const clearSpy = vi.spyOn(api, "clearShareHistory").mockResolvedValue(undefined as never);
    vi.spyOn(api, "sharesOverview").mockResolvedValue({
      items: [
        {
          kind: "document_link",
          id: "link-1",
          title: "Cardiology referral.pdf",
          subtitle: "Document link",
          status: "active",
          created_at: "2026-06-01T10:00:00Z",
          can_revoke: true,
        },
        {
          kind: "document_link",
          id: "link-old",
          title: "Old X-ray.pdf",
          subtitle: "Document link",
          status: "expired",
          created_at: "2026-01-01T10:00:00Z",
        },
      ],
      report_schedules: [],
    } as never);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <UnitContext.Provider
          value={{
            units: [{ id: "fam-1", name: "Morgan", role: "owner", member_count: 1 } as never],
            activeUnit: { id: "fam-1", name: "Morgan", role: "owner", member_count: 1 } as never,
            setActiveUnitId: () => {},
          }}
        >
          <SharingAccessCard />
        </UnitContext.Provider>
      </QueryClientProvider>,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Revoke" }));
    const revokeDialog = await screen.findByRole("dialog", { name: /Revoke access\?/ });
    expect(revokeDialog.textContent).toContain("Cardiology referral.pdf");
    fireEvent.click(within(revokeDialog).getByRole("button", { name: "Cancel" }));

    fireEvent.click(screen.getByText("Past shares (1)"));
    fireEvent.click(await screen.findByRole("button", { name: "Clear all" }));
    expect(clearSpy).not.toHaveBeenCalled();

    const clearDialog = await screen.findByRole("dialog", { name: "Clear all past shares?" });
    expect(clearDialog.textContent).toContain("Active shares aren't affected.");
    fireEvent.click(within(clearDialog).getByRole("button", { name: "Clear all" }));
    await waitFor(() => expect(clearSpy).toHaveBeenCalledWith("fam-1"));
  });
});
