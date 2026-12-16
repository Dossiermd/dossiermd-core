import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import type { RecapItem } from "@/lib/onboardingRecap";
import type { Member } from "@/lib/types";
import { StarterRecapContext } from "./contexts";
import { MoreDocumentsStep } from "./MoreDocumentsStep";

const api = vi.hoisted(() => ({ uploadDocument: vi.fn(), listImportRuns: vi.fn() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()), api,
}));
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: { id: "u1", unit_system: "metric" }, refreshUser: vi.fn() }),
}));

const self = { id: "self-1", display_name: "Jamie", is_self: true } as Member;
const recap: RecapItem[] = [];

beforeEach(() => {
  recap.length = 0;
  api.uploadDocument.mockReset().mockResolvedValue([{ id: "doc-1" }]);
  api.listImportRuns.mockReset().mockResolvedValue({
    runs: [], limits: { max_import_rows: 10000, max_parse_rows: 20000, max_upload_mb: 1 },
  });
  vi.mocked(toast.error).mockClear();
});
afterEach(cleanup);

function renderStep(onDone = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <StarterRecapContext.Provider value={(item) => recap.push(item)}>
        <MoreDocumentsStep familyId="f1" self={self} onDone={onDone} />
      </StarterRecapContext.Provider>
    </QueryClientProvider>,
  );
  return onDone;
}
const choose = (name: string, bytes = 1) =>
  fireEvent.change(screen.getByLabelText("File"), { target: { files: [new File([new Uint8Array(bytes)], name)] } });
const upload = () => fireEvent.click(screen.getByRole("button", { name: /^save$/i }));
const keyOf = (call: unknown[]) => (call[2] as { idempotencyKey: string }).idempotencyKey;

describe("MoreDocumentsStep", () => {
  it("uploads the chosen file for the signed-in person and records it in the recap", async () => {
    renderStep();
    choose("letter.pdf");
    fireEvent.change(screen.getByLabelText("Name (optional)"), { target: { value: " Sleep test " } });
    upload();
    await waitFor(() => expect(api.uploadDocument).toHaveBeenCalledTimes(1));
    expect(api.uploadDocument.mock.calls[0][0]).toBe("f1");
    expect(api.uploadDocument.mock.calls[0][1]).toMatchObject({
      member_id: "self-1", document_type: "letter", display_name: "Sleep test",
    });
    expect(keyOf(api.uploadDocument.mock.calls[0])).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    await screen.findByText("1 document uploaded.");
    expect(recap).toEqual([{ kind: "document", id: "doc-1", label: "Sleep test", href: "/documents/doc-1" }]);
  });

  it("Add another resets the form for a second upload; Done finishes the step", async () => {
    const onDone = renderStep();
    choose("one.pdf");
    upload();
    fireEvent.click(await screen.findByRole("button", { name: "Add another" }));
    expect((screen.getByLabelText("File") as HTMLInputElement).files?.length ?? 0).toBe(0);
    expect((screen.getByLabelText("Name (optional)") as HTMLInputElement).value).toBe("");
    choose("two.pdf");
    upload();
    await screen.findByText("2 documents uploaded.");
    const keys = api.uploadDocument.mock.calls.map(keyOf);
    expect(keys[1]).not.toBe(keys[0]);
    expect(recap.map((r) => r.label)).toEqual(["one.pdf", "two.pdf"]);
    expect(onDone).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("refuses a file over the upload cap before sending it", async () => {
    renderStep();
    await waitFor(() => expect(api.listImportRuns).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 10));
    choose("mri.pdf", 2 * 1024 * 1024);
    upload();
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(String(vi.mocked(toast.error).mock.calls[0][0])).toMatch(/mri\.pdf.*1\.0 MB/);
    expect(api.uploadDocument).not.toHaveBeenCalled();
  });

  it("retries a lost answer with the same key", async () => {
    api.uploadDocument.mockReset().mockRejectedValueOnce(new Error("offline")).mockResolvedValue([]);
    renderStep();
    choose("letter.pdf");
    upload();
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.uploadDocument).toHaveBeenCalledTimes(2));
    const [a, b] = api.uploadDocument.mock.calls.map(keyOf);
    expect(b).toBe(a);
  });

  it("a 4xx shows the server's message and keeps the chosen file", async () => {
    api.uploadDocument.mockReset().mockRejectedValue(new ApiError(422, "That file type is not supported."));
    renderStep();
    choose("x.bin");
    upload();
    expect(await screen.findByText(/That file type is not supported\./)).toBeTruthy();
    expect((screen.getByLabelText("File") as HTMLInputElement).files?.[0]?.name).toBe("x.bin");
  });
  it("a password-protected file is pointed to Documents (this step has no password field)", async () => {
    api.uploadDocument.mockReset().mockRejectedValue(new ApiError(400, "needs password", { code: "password_required" }));
    renderStep();
    choose("locked.pdf");
    upload();
    expect(await screen.findByText(/password-protected\. Use Documents to upload it with its password\./)).toBeTruthy();
  });
});
