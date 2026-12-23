import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import type { UploadLimits } from "@/lib/useUploadLimits";
import type { DocumentMeta, Member } from "@/lib/types";
import { UploadCollectionDialog } from "./UploadCollectionDialog";
import { UploadDocumentDialog } from "./UploadDocumentDialog";

// Idempotency keys and upload caps. An upload whose response is lost looks exactly like one that never ran,
// so the person presses Upload again: without an Idempotency-Key that is a second encrypted copy
// of the file (and a second OCR run). And the server can only refuse an over-limit file after it
// has read the whole multipart body — on a slow link, minutes of upload for a 413 — so a file
// over the server's cap is refused before anything is sent.

const state = vi.hoisted(() => ({
  uploadDocument: vi.fn(),
  uploadCollection: vi.fn(),
  unitUsage: vi.fn(),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "user-1" } }) }));
vi.mock("@/lib/api", () => ({
  sessionEpoch: () => 0,
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
  ApiError: class ApiError extends Error {
    constructor(
      public status: number,
      message: string,
      public detail?: unknown,
      public isApiResponse = false,
    ) {
      super(message);
    }
  },
  api: {
    uploadDocument: state.uploadDocument,
    uploadCollection: state.uploadCollection,
    unitUsage: state.unitUsage,
  },
}));

const members = [{ id: "person-1", display_name: "Alice", is_self: true }] as Member[];
const MB = 1024 * 1024;
const fileOf = (name: string, bytes: number) => new File([new Uint8Array(bytes)], name);
const usageWith = (limits: Partial<UploadLimits> = {}) => ({
  default_private: false, upload_limits: { file_bytes: 25 * MB, total_bytes: 100 * MB, files: 200, ...limits },
});

function renderWith(
  ui: React.ReactElement,
  queryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  }),
) {
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

/** Let the cap read (and anything else pending) resolve before the first submit. */
const settle = () => new Promise((r) => setTimeout(r, 10));

type DocCall = [string, { file: File }, { idempotencyKey?: string } | undefined];
const docCalls = () => state.uploadDocument.mock.calls as DocCall[];

const openDocument = () => {
  fireEvent.click(screen.getByRole("button", { name: /upload document/i }));
  return screen.getByRole("dialog");
};
const pick = (dialog: HTMLElement, selector: string, files: File[]) =>
  fireEvent.change(dialog.querySelector(selector)!, { target: { files } });
// Submitted directly: jsdom's constraint validation can't see a FileList set from a test, so a
// click on Upload would stop at the file input's `required`.
const uploadDocument = (dialog: HTMLElement) => fireEvent.submit(dialog.querySelector("form")!);

beforeEach(() => {
  state.uploadDocument.mockReset();
  state.uploadCollection.mockReset();
  state.unitUsage.mockReset().mockResolvedValue(usageWith());
  vi.mocked(toast.error).mockClear();
});

describe("UploadDocumentDialog cached lists", () => {
  it("adds the document to plain and paginated lists once and confirms the upload", async () => {
    const row = (id: string) => ({ id, filename: `${id}.pdf`, scan_status: "clean" }) as DocumentMeta;
    const plain = ["documents", "fam"];
    const picker = ["documents", "fam", "person-1", "explanation-picker"];
    const qc = new QueryClient();
    qc.setQueryData(plain, [row("old")]);
    qc.setQueryData(picker, { pages: [[row("old")], [row("replayed")]], pageParams: [0, 200] });
    state.uploadDocument.mockResolvedValue([row("new"), row("replayed")]);
    renderWith(<UploadDocumentDialog familyId="fam" members={members} />, qc);
    const dialog = openDocument();
    pick(dialog, 'input[type="file"]', [fileOf("new.pdf", 10)]);
    await settle();
    uploadDocument(dialog);
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    expect(qc.getQueryData(plain)).toEqual([row("new"), row("replayed"), row("old")]);
    expect(qc.getQueryData(picker)).toEqual({ pages: [[row("new"), row("old")], [row("replayed")]], pageParams: [0, 200] });
  });
});

describe("UploadDocumentDialog create key (canonical attempt)", () => {
  const retry = () => fireEvent.click(screen.getByRole("button", { name: "Retry" }));

  it("aDocumentRetryAfterANetworkErrorReusesTheKey", async () => {
    state.uploadDocument.mockRejectedValueOnce(new Error("offline")).mockResolvedValue([]);
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />);

    const dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("letter.pdf", 10)]);
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(1));
    await screen.findByText(/We couldn't confirm whether this was saved/);
    retry();
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(2));

    const [first, second] = docCalls();
    expect(first[2]?.idempotencyKey).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(second[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
    expect(second[1]).toBe(first[1]);
  });

  it("sendsTheOptionalNameAndOmitsItWhenBlank", async () => {
    state.uploadDocument.mockResolvedValue([]);
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />);

    const dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("987hsdf98.pdf", 10)]);
    fireEvent.change(within(dialog).getByLabelText("Name (optional)"), { target: { value: "  Sleep test results " } });
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(1));
    expect(state.uploadDocument.mock.calls[0][1]).toMatchObject({ display_name: "Sleep test results" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const again = openDocument();
    await settle();
    expect((within(again).getByLabelText("Name (optional)") as HTMLInputElement).value).toBe("");
    pick(again, "#doc-file", [fileOf("plain.pdf", 10)]);
    uploadDocument(again);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(2));
    expect(state.uploadDocument.mock.calls[1][1].display_name).toBeUndefined();
  });

  it("aLostAnswerLocksTheFileAndOnlyALeaveStartsANewUpload", async () => {
    // Replaying the first file's receipt for a second, different file would report the second
    // one as uploaded while only the first is stored — so the file is locked until the attempt
    // is resolved, and a different file is a deliberate new upload after leaving.
    state.uploadDocument.mockRejectedValue(new Error("offline"));
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />);

    let dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("letter.pdf", 10)]);
    uploadDocument(dialog);
    await screen.findByText(/We couldn't confirm whether this was saved/);
    expect(dialog.querySelector("#doc-file")!.matches(":disabled")).toBe(true);
    uploadDocument(dialog);
    expect(state.uploadDocument).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(dialog, { key: "Escape" });
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("scan.pdf", 20)]);
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(2));

    const [first, second] = docCalls();
    expect(second[2]?.idempotencyKey).toBeTruthy();
    expect(second[2]?.idempotencyKey).not.toBe(first[2]?.idempotencyKey);
  });

  it("aNewDocumentAfterAnUploadGetsANewKey", async () => {
    state.uploadDocument.mockResolvedValue([]);
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />);

    let dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("letter.pdf", 10)]);
    uploadDocument(dialog);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("letter.pdf", 10)]);
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(2));

    const [first, second] = docCalls();
    expect(second[2]?.idempotencyKey).toBeTruthy();
    expect(second[2]?.idempotencyKey).not.toBe(first[2]?.idempotencyKey);
  });

  it("aDefinitiveAnswerDropsTheKey", async () => {
    // A 404 is a replay of a document deleted since (409: the key belongs elsewhere): no Retry of
    // that key is offered; after review a new entry uploads under a fresh key.
    state.uploadDocument.mockRejectedValueOnce(new ApiError(404, "not found", undefined, true)).mockResolvedValue([]);
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />);

    const dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("letter.pdf", 10)]);
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Start a new entry" }));
    fireEvent.click(await screen.findByRole("button", { name: "Start new entry" }));
    await waitFor(() => expect(dialog.querySelector("#doc-file")!.matches(":disabled")).toBe(false));
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(2));

    const [first, second] = docCalls();
    expect(second[2]?.idempotencyKey).toBeTruthy();
    expect(second[2]?.idempotencyKey).not.toBe(first[2]?.idempotencyKey);
  });

  it("a429KeepsTheUploadKey", async () => {
    // A rate-limit (or an edge 429) is answered before the key is reserved; after a lost first
    // attempt that may have stored the file, a fresh key would store it a second time.
    state.uploadDocument
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new ApiError(429, "slow down"))
      .mockResolvedValue([]);
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />);

    const dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("letter.pdf", 10)]);
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(1));
    await screen.findByRole("button", { name: "Retry" });
    retry();
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(2));
    await waitFor(() => expect((screen.getByRole("button", { name: "Retry" }) as HTMLButtonElement).disabled).toBe(false));
    retry();
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(3));

    const keys = docCalls().map((c) => c[2]?.idempotencyKey);
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).toBe(keys[0]);
  });

  it("aPasswordRefusalIsCorrectedUnderTheSameKey", async () => {
    // A definite 422 stored nothing: the password field unlocks and the corrected upload carries
    // the original key with the same file.
    state.uploadDocument.mockRejectedValueOnce(new ApiError(422, "password_required")).mockResolvedValue([]);
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />);

    const dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("locked.pdf", 10)]);
    uploadDocument(dialog);
    const field = await screen.findByLabelText("Document password");
    expect((field as HTMLInputElement).disabled).toBe(false);
    fireEvent.change(field, { target: { value: "fictional-secret" } });
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(2));

    const [first, second] = docCalls() as unknown as [string, { file: File; password?: string }, { idempotencyKey?: string }][];
    expect(second[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
    expect(second[1].file).toBe(first[1].file);
    expect(second[1].password).toBe("fictional-secret");
  });

  // A definite pre-write refusal stored nothing, so the form reopens
  // for a correction under the same key instead of locking with a Retry of the same bad input.
  it("aWrongZipPasswordIsCorrectedUnderTheSameKey", async () => {
    state.uploadDocument
      .mockRejectedValueOnce(new ApiError(400, "zip", { code: "zip_password_invalid", message: "Wrong ZIP password" }, true))
      .mockResolvedValue([]);
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />);

    const dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("records.zip", 10)]);
    uploadDocument(dialog);
    const field = await screen.findByLabelText("Document password");
    expect((field as HTMLInputElement).disabled).toBe(false);
    expect(screen.getByText("Incorrect password — please try again.")).toBeTruthy();
    fireEvent.change(field, { target: { value: "fictional-zip-secret" } });
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(2));

    const [first, second] = docCalls() as unknown as [string, { file: File; password?: string }, { idempotencyKey?: string }][];
    expect(second[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
    expect(second[1].password).toBe("fictional-zip-secret");
  });

  it.each([400, 413, 415])("aDefinite%sRefusalUnlocksTheFileUnderTheSameKey", async (status) => {
    state.uploadDocument
      .mockRejectedValueOnce(new ApiError(status, "Fictional refusal", { code: "unreadable", message: "Fictional refusal" }, true))
      .mockResolvedValue([]);
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />);

    const dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("broken.pdf", 10)]);
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(dialog.querySelector("#doc-file")!.matches(":disabled")).toBe(false));
    const replacement = fileOf("fixed.pdf", 10);
    pick(dialog, "#doc-file", [replacement]);
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(2));

    const [first, second] = docCalls();
    expect(second[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
    expect(second[1].file).toBe(replacement);
  });

  // A gateway's (non-JSON) 400/413 is not DossierMD's refusal and
  // proves nothing about the write, so the upload stays locked with Retry of the same file and key.
  it.each([400, 413])("aNonJson%sKeepsTheUploadLocked", async (status) => {
    state.uploadDocument.mockRejectedValueOnce(new ApiError(status, "Gateway page", undefined, false)).mockResolvedValue([]);
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />);

    const dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("letter.pdf", 10)]);
    uploadDocument(dialog);
    await screen.findByRole("button", { name: "Retry" });
    expect(dialog.querySelector("#doc-file")!.matches(":disabled")).toBe(true);
    retry();
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(2));

    const [first, second] = docCalls();
    expect(second[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
    expect(second[1]).toBe(first[1]);
  });

  it("aReplayedDocumentIsNotListedTwice", async () => {
    // A replay returns the document the lost attempt stored — usually already in the list via SSE
    // or a reconnect refetch. Prepending it again showed it twice under one React key.
    const doc = { id: "doc-1", filename: "letter.pdf" } as DocumentMeta;
    const queryClient = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    queryClient.setQueryData<DocumentMeta[]>(["documents", "family-1"], [doc]);
    state.uploadDocument.mockResolvedValue([doc]);
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />, queryClient);

    const dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("letter.pdf", 10)]);
    uploadDocument(dialog);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    expect(queryClient.getQueryData<DocumentMeta[]>(["documents", "family-1"])).toEqual([doc]);
  });
});

describe("UploadCollectionDialog definite refusal", () => {
  it("aRefusedStudyReopensForANewFileUnderTheSameKey", async () => {
    state.uploadCollection
      .mockRejectedValueOnce(new ApiError(415, "Fictional type refusal", { code: "unsupported", message: "Fictional type refusal" }, true))
      .mockResolvedValue({ id: "col-1", name: "Fictional scans", document_count: 1, documents: [] });
    renderWith(<UploadCollectionDialog familyId="family-1" members={members} />);

    fireEvent.click(screen.getByRole("button", { name: /upload scan/i }));
    const dialog = screen.getByRole("dialog");
    await settle();
    pick(dialog, "#col-files", [fileOf("slice1.bin", 10)]);
    fireEvent.click(within(dialog).getByRole("button", { name: /^upload/i }));
    await waitFor(() => expect(state.uploadCollection).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(dialog.querySelector("#col-files")!.matches(":disabled")).toBe(false));
    pick(dialog, "#col-files", [fileOf("slice1.dcm", 10)]);
    fireEvent.click(within(dialog).getByRole("button", { name: /^upload/i }));
    await waitFor(() => expect(state.uploadCollection).toHaveBeenCalledTimes(2));

    const [first, second] = state.uploadCollection.mock.calls as unknown as [string, { files: File[] }, { idempotencyKey?: string }][];
    expect(second[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
    expect(second[1].files[0].name).toBe("slice1.dcm");
  });
});

describe("Keep private while the family's default loads", () => {
  const newClient = () => new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
  const toggle = () => screen.getByRole("switch", { name: "Keep private" }) as HTMLButtonElement;
  const isOn = () => toggle().getAttribute("aria-checked") === "true";
  const uploadButton = () => within(screen.getByRole("dialog")).getByRole("button", { name: "Upload" }) as HTMLButtonElement;
  const open = (qc = newClient()) => {
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />, qc);
    const dialog = openDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Privacy" }));
    pick(dialog, "#doc-file", [fileOf("letter.pdf", 10)]);
    return dialog;
  };
  const sentPrivacy = async (dialog: HTMLElement) => {
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(1));
    return state.uploadDocument.mock.calls[0][1].exclude_from_processing;
  };
  beforeEach(() => {
    state.uploadDocument.mockResolvedValue([]);
  });

  it.each([null, { default_private: false }])("holds, private, until a slow default answers (cached: %j)", async (cached) => {
    let answer!: (usage: { default_private: boolean }) => void;
    state.unitUsage.mockReturnValue(new Promise((ok) => { answer = ok; }));
    const qc = newClient();
    if (cached) qc.setQueryData(["usage", "family-1"], cached);
    const dialog = open(qc);
    await settle();
    expect([isOn(), toggle().disabled, uploadButton().disabled]).toEqual([true, true, true]);
    uploadDocument(dialog);
    await settle();
    expect(state.uploadDocument).not.toHaveBeenCalled();

    await act(async () => answer({ default_private: true }));
    await waitFor(() => expect(uploadButton().disabled).toBe(false));
    expect(isOn()).toBe(true);
    expect(await sentPrivacy(dialog)).toBe(true);
  });

  it("stays private when the default can't be read, whatever was cached", async () => {
    state.unitUsage.mockRejectedValue(new Error("offline"));
    const qc = newClient();
    qc.setQueryData(["usage", "family-1"], { default_private: false });
    const dialog = open(qc);
    await waitFor(() => expect(uploadButton().disabled).toBe(false));
    expect([isOn(), toggle().disabled]).toEqual([true, false]);
    expect(await sentPrivacy(dialog)).toBe(true);
  });

  it("a cancelled shared read never passes off the old cached answer as new", async () => {
    let answer!: (usage: { default_private: boolean }) => void;
    state.unitUsage.mockReturnValue(new Promise((ok) => { answer = ok; }));
    const qc = newClient();
    qc.setQueryData(["usage", "family-1"], { default_private: false });
    open(qc);
    await settle();
    // Settings does this before it saves a family preference.
    await act(async () => { await qc.cancelQueries({ queryKey: ["usage", "family-1"] }); });
    expect([isOn(), uploadButton().disabled]).toEqual([true, true]);
    await act(async () => answer({ default_private: true }));
    await waitFor(() => expect(uploadButton().disabled).toBe(false));
    expect(isOn()).toBe(true);
  });

  it("turns on when the family turns the setting on while the form is open", async () => {
    const qc = newClient();
    open(qc);
    await waitFor(() => expect(toggle().disabled).toBe(false));
    expect(isOn()).toBe(false);
    await act(async () => { qc.setQueryData(["usage", "family-1"], { default_private: true }); });
    await waitFor(() => expect(isOn()).toBe(true));
    // It never goes off again by itself.
    await act(async () => { qc.setQueryData(["usage", "family-1"], { default_private: false }); });
    expect(isOn()).toBe(true);
  });

  it("a lost upload keeps showing what Retry sends", async () => {
    state.uploadDocument.mockRejectedValue(new Error("offline"));
    const qc = newClient();
    const dialog = open(qc);
    await waitFor(() => expect(uploadButton().disabled).toBe(false));
    pick(dialog, "#doc-file", [fileOf("letter.pdf", 10)]);
    uploadDocument(dialog);
    await screen.findByRole("button", { name: "Retry" });
    await act(async () => { qc.setQueryData(["usage", "family-1"], { default_private: true }); });
    expect(isOn()).toBe(false);
  });

  it("a refused upload is sent again only as the form shows it", async () => {
    state.uploadDocument.mockRejectedValueOnce(new ApiError(422, "unreadable", undefined, true));
    const dialog = open();
    await waitFor(() => expect(uploadButton().disabled).toBe(false));
    uploadDocument(dialog);
    await screen.findByRole("alert");
    fireEvent.click(toggle());
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    uploadDocument(dialog);
    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(2));
    expect(state.uploadDocument.mock.calls[1][1].exclude_from_processing).toBe(true);
    expect(docCalls()[1][2]?.idempotencyKey).toBe(docCalls()[0][2]?.idempotencyKey);
  });

  it("a slow answer never undoes a newer private one", async () => {
    let answer!: (usage: { default_private: boolean }) => void;
    state.unitUsage.mockReturnValue(new Promise((ok) => { answer = ok; }));
    const qc = newClient();
    open(qc);
    await settle();
    await act(async () => { qc.setQueryData(["usage", "family-1"], { default_private: true }); });
    await act(async () => answer({ default_private: false }));
    expect([isOn(), toggle().disabled]).toEqual([true, false]);
    expect(qc.getQueryData(["usage", "family-1"])).toEqual({ default_private: true });
  });

  it("leaves an untouched off to the server", async () => {
    const dialog = open();
    await waitFor(() => expect(uploadButton().disabled).toBe(false));
    expect(isOn()).toBe(false);
    expect(await sentPrivacy(dialog)).toBeUndefined();
  });

  it.each([true, false])("keeps the person's own choice when a later answer differs: %s", async (choice) => {
    state.unitUsage.mockResolvedValue({ default_private: !choice });
    const qc = newClient();
    const dialog = open(qc);
    await waitFor(() => expect(toggle().disabled).toBe(false));
    fireEvent.click(toggle());
    await act(async () => { await qc.refetchQueries({ queryKey: ["usage", "family-1"] }); });
    expect(isOn()).toBe(choice);
    expect(await sentPrivacy(dialog)).toBe(choice);
  });

  it("reads the default again on each open, and forgets the last choice", async () => {
    open();
    await waitFor(() => expect(toggle().disabled).toBe(false));
    fireEvent.click(toggle());
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    state.unitUsage.mockReturnValue(new Promise(() => {}));
    openDocument();
    expect(uploadButton().disabled).toBe(true);
  });
});

describe("upload size pre-check", () => {
  /** The page frame has read the family's usage; the dialogs only watch it. */
  const withLimits = (limits: Partial<UploadLimits>) => {
    const qc = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
    qc.setQueryData(["usage", "family-1"], usageWith(limits));
    return qc;
  };

  it("anOversizedDocumentIsRefusedBeforeItIsSent", async () => {
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />, withLimits({ file_bytes: MB }));

    const dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("mri.pdf", 2 * MB)]);
    uploadDocument(dialog);

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(String(vi.mocked(toast.error).mock.calls[0][0])).toMatch(/mri\.pdf.*1\.0 MB/);
    expect(state.uploadDocument).not.toHaveBeenCalled();
  });

  it("anUnknownCapLeavesTheServerToDecide", async () => {
    state.uploadDocument.mockResolvedValue([]);
    renderWith(<UploadDocumentDialog familyId="family-1" members={members} />);

    const dialog = openDocument();
    await settle();
    pick(dialog, "#doc-file", [fileOf("mri.pdf", 2 * MB)]);
    uploadDocument(dialog);

    await waitFor(() => expect(state.uploadDocument).toHaveBeenCalledTimes(1));
  });

  it("anOversizedSliceIsRefusedBeforeTheStudyIsSent", async () => {
    renderWith(<UploadCollectionDialog familyId="family-1" members={members} />, withLimits({ file_bytes: MB }));

    fireEvent.click(screen.getByRole("button", { name: /upload scan/i }));
    const dialog = screen.getByRole("dialog");
    await settle();
    pick(dialog, "#col-files", [fileOf("slice1.dcm", 10), fileOf("slice2.dcm", 2 * MB)]);
    fireEvent.click(within(dialog).getByRole("button", { name: /^upload/i }));

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(String(vi.mocked(toast.error).mock.calls[0][0])).toMatch(/slice2\.dcm/);
    expect(state.uploadCollection).not.toHaveBeenCalled();
  });

  it.each([
    [{ files: 2 }, ["1.dcm", "2.dcm", "3.dcm"], /3 files.*up to 2\./],
    [{ total_bytes: 2 * MB }, ["1.dcm", "2.dcm", "3.dcm"], /3\.0 MB together.*up to 2\.0 MB/],
  ])("aStudyOverTheWholeUploadLimitIsRefusedBeforeItIsSent: %o", async (limits, names, message) => {
    renderWith(<UploadCollectionDialog familyId="family-1" members={members} />, withLimits(limits));

    fireEvent.click(screen.getByRole("button", { name: /upload scan/i }));
    const dialog = screen.getByRole("dialog");
    await settle();
    // The server skips an empty file, so it counts towards neither limit.
    pick(dialog, "#col-files", [...names.map((name) => fileOf(name, MB)), fileOf("empty.txt", 0)]);
    fireEvent.click(within(dialog).getByRole("button", { name: /^upload/i }));

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(String(vi.mocked(toast.error).mock.calls[0][0])).toMatch(message);
    expect(state.uploadCollection).not.toHaveBeenCalled();
  });
});
