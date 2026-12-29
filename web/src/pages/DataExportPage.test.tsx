import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import type { UnitUsage, ExportJob } from "@/lib/types";
import axe from "axe-core";
import { afterEach, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { api, ApiError, sessionIdentity, LOCAL_PHI_CLEARED_EVENT, clearTokens } from "@/lib/api";
import { clearVaultCustody, storeJournalKey } from "@/lib/vaultCustody";
import { addJournalWords } from "@/lib/archiveJournal";
import { protectArchive } from "@/lib/archivePassphrase";
import { DataExportPage } from "./DataExportPage";
import journalArchive from "../../../tests/fixtures/archive_journal_v1.json";
import unlockPage from "../../../shared/dossiermd-unlock.html?raw";
vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() } }));
const owner = vi.hoisted(() => ({ id: "family", role: "member" }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: owner }) }));
vi.mock("@/providers/AuthProvider", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/providers/AuthProvider")>(),
  useAuth: () => ({ user: { id: "11111111-1111-4111-8111-111111111111", units: [{ id: "family", role: "member" }] } }),
}));
vi.mock("@/lib/featureFlags", () => ({ useOperatorFlag: () => () => true }));
vi.mock("@/components/EraseFamilyDialog", () => ({ EraseFamilyCard: () => null }));
vi.mock("@/components/ClaimSelfDialog", () => ({ ClaimSelfDialog: () => null }));
vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));
const decode = (text: string) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
const archiveFile = () => new File([decode(journalArchive.zip)], "a.zip", { type: "application/zip" });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.clearAllMocks(); owner.id = "family"; owner.role = "member"; });
function mount() { vi.spyOn(api, "unitUsage").mockResolvedValue({ archive_import_enabled: true } as never); vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false }); render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><DataExportPage /></MemoryRouter></QueryClientProvider>); }
it("does not reuse family's A import capability when B is selected", async () => {
  vi.spyOn(api, "unitUsage").mockImplementation(async familyId => ({ archive_import_enabled: familyId === "family" }) as never);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const app = () => <QueryClientProvider client={client}><MemoryRouter><DataExportPage /></MemoryRouter></QueryClientProvider>;
  const view = render(app());
  expect(await screen.findByLabelText("Import archive file")).toBeTruthy();
  owner.id = "B";
  view.rerender(app());
  expect(screen.queryByLabelText("Import archive file")).toBeNull();
  await waitFor(() => expect(api.unitUsage).toHaveBeenCalledWith("B"));
  expect(screen.queryByLabelText("Import archive file")).toBeNull();
});
it("offers both ways to bring data in, and only Integrations to a viewer", async () => {
  mount();
  const link = (name: RegExp) => screen.queryByRole("link", { name })?.getAttribute("href");
  expect(link(/^Import data/)).toBe("/import-data");
  expect(link(/^Integrations/)).toBe("/integrations");
  cleanup();
  owner.role = "viewer";
  mount();
  expect(link(/^Import data/)).toBeUndefined();
  expect(link(/^Integrations/)).toBe("/integrations");
});
it("asks for the agreement again when a protected archive becomes a readable one", async () => {
  mount();
  const consent = () => screen.getByRole("checkbox") as HTMLInputElement;
  expect(consent().labels?.[0].textContent).toContain("This archive is not encrypted");
  await userEvent.click(screen.getByText("Add a passphrase"));
  const input = screen.getByLabelText("Passphrase", { selector: "input#arc-pass" });
  await userEvent.type(input, "archive-secret");
  expect(consent().labels?.[0].textContent).toContain("I'll keep the file and its passphrase safe.");
  await userEvent.click(consent());
  expect(consent().checked).toBe(true);
  await userEvent.clear(input);
  expect(consent().labels?.[0].textContent).toContain("This archive is not encrypted");
  expect(consent().checked).toBe(false);
});
it("retains archive acknowledgement, passphrase and duplicate import file through proof cancellation", async () => {
  const download = vi.spyOn(api, "downloadArchive");
  let refuseImport: (error: unknown) => void = () => { };
  const file = archiveFile();
  const imported = vi.spyOn(api, "importArchive").mockImplementationOnce(() => new Promise((_resolve, reject) => { refuseImport = reject; }));
  mount();
  await userEvent.upload(await screen.findByLabelText("Import archive file"), file);
  await userEvent.click(screen.getByRole("checkbox"));
  await userEvent.click(screen.getByText("Add a passphrase"));
  const input = screen.getByLabelText("Passphrase", { selector: "input#arc-pass" });
  await userEvent.type(input, "archive-secret");
  const trigger = screen.getByRole("button", { name: /download my archive/i });
  await userEvent.click(trigger);
  await screen.findByRole("dialog", { name: "Confirm it's you" });
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(download).not.toHaveBeenCalled();
  expect((screen.getByRole("checkbox", { hidden: true }) as HTMLInputElement).checked).toBe(true);
  expect((input as HTMLInputElement).value).toBe("archive-secret");
  expect(imported).toHaveBeenCalledTimes(1);
  expect(screen.getByText("Download cancelled.")).toBeTruthy();
  await act(async () => refuseImport(new ApiError(409, "archive_already_imported")));
  imported.mockResolvedValueOnce({ counts: { members: 1 } } as never);
  await userEvent.click(await screen.findByRole("button", { name: "Import anyway" }));
  await waitFor(() => expect(imported).toHaveBeenCalledTimes(2));
  expect(imported.mock.calls[1]).toEqual(["family", file, "a.zip", true]);
});
it.each([404, 405])("pre-A proof %s keeps the page and sends no download", async (status) => { const before = sessionIdentity(); const download = vi.spyOn(api, "downloadBackup"); vi.spyOn(api, "stepUp").mockRejectedValue(new ApiError(status, "missing")); mount(); await userEvent.click(screen.getByRole("button", { name: /download encrypted backup/i })); await userEvent.type(await screen.findByLabelText("Current password"), "secret"); await userEvent.click(screen.getByRole("button", { name: "Confirm" })); await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull()); expect(download).not.toHaveBeenCalled(); expect(toast.error).toHaveBeenCalledWith("Update your server before downloading your data."); expect(sessionIdentity()).toBe(before); });
it.each([false, true])("fences the real download and restores its trigger when settled; owner changed=%s", async (changed) => {
  let finish: (result: {
    blob: Blob;
    filename: string;
  }) => void = () => { };
  vi.spyOn(api, "stepUp").mockResolvedValue({ step_up_token: "receipt-sentinel", expires_at: "2099-01-01T00:00:00Z" });
  const download = vi.spyOn(api, "downloadBackup").mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  const publish = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:file");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => { });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => { });
  mount();
  const trigger = screen.getByRole("button", { name: /download encrypted backup/i });
  await userEvent.click(trigger);
  await userEvent.type(await screen.findByLabelText("Current password"), "secret");
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await waitFor(() => expect(download).toHaveBeenCalledOnce());
  expect((trigger as HTMLButtonElement).disabled).toBe(true);
  if (changed)
    act(() => window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)));
  await act(async () => finish({ blob: new Blob(["file"]), filename: "backup.zip" }));
  await waitFor(() => expect((trigger as HTMLButtonElement).disabled).toBe(false));
  if (changed) {
    expect(publish).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  }
  else {
    expect(publish).toHaveBeenCalledOnce();
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  }
});
it("supports the API client's existing relative server base",()=>{
  vi.stubEnv("VITE_API_URL","/api");
  try { expect(()=>mount()).not.toThrow(); } finally {vi.unstubAllEnvs();}
});
it("focuses the real password field after factor status finishes loading",async()=>{
  let finish:(status:Awaited<ReturnType<typeof api.twofaStatus>>)=>void=()=>{};
  mount();vi.mocked(api.twofaStatus).mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}));
  await userEvent.click(screen.getByRole("button",{name:/download encrypted backup/i}));
  const input=await screen.findByLabelText("Current password");
  expect((input as HTMLInputElement).disabled).toBe(true);
  await act(async()=>finish({enabled:false,recovery_acknowledged:false,recovery_codes_remaining:0,has_passkey:false}));
  await waitFor(()=>expect((input as HTMLInputElement).disabled).toBe(false));
  expect(document.activeElement).toBe(input);
});
it("reopens once on real typed 428, announces it, and returns to the original trigger",async()=>{
  vi.spyOn(api,"stepUp").mockResolvedValue({step_up_token:"receipt",expires_at:"2099-01-01T00:00:00Z"});
  const download=vi.spyOn(api,"downloadBackup").mockRejectedValueOnce(new ApiError(428,"Confirm it's you before downloading your data.",{code:"recent_auth_required",purpose:"bulk_egress"},true)).mockResolvedValueOnce({blob:new Blob(["file"]),filename:"backup.zip"});
  vi.spyOn(URL,"createObjectURL").mockReturnValue("blob:file");vi.spyOn(URL,"revokeObjectURL").mockImplementation(()=>{});vi.spyOn(HTMLAnchorElement.prototype,"click").mockImplementation(()=>{});
  mount();const trigger=screen.getByRole("button",{name:/download encrypted backup/i});await userEvent.click(trigger);
  await userEvent.type(await screen.findByLabelText("Current password"),"secret");await userEvent.click(screen.getByRole("button",{name:"Confirm"}));
  const message=await screen.findByText("Confirm it's you before downloading your data.");expect(message.closest('[aria-live="polite"]')).not.toBeNull();
  await userEvent.type(await screen.findByLabelText("Current password"),"secret");await userEvent.click(screen.getByRole("button",{name:"Confirm"}));
  await waitFor(()=>expect(download).toHaveBeenCalledTimes(2));await waitFor(()=>expect(document.activeElement).toBe(trigger));expect(api.stepUp).toHaveBeenCalledTimes(2);expect(toast.success).toHaveBeenCalledTimes(1);
});
it("announces cancellation again after reopening the real prompt",async()=>{
  mount();const trigger=screen.getByRole("button",{name:/download encrypted backup/i});
  await userEvent.click(trigger);await userEvent.click(await screen.findByRole("button",{name:"Cancel"}));await screen.findByText("Download cancelled.");
  await waitFor(()=>expect((trigger as HTMLButtonElement).disabled).toBe(false));await userEvent.click(trigger);await screen.findByRole("dialog",{name:"Confirm it's you"});
  expect(screen.queryByText("Download cancelled.")).toBeNull();
  await userEvent.click(screen.getByRole("button",{name:"Cancel"}));expect(await screen.findByText("Download cancelled.")).toBeTruthy();
});


const portabilityStates: UnitUsage[] = [
  { billing_enabled: false, plan: "free", plan_status: "none", members_used: 2, member_seats: 3, users_used: 1, user_seats: 2, storage_used_bytes: 1024, storage_quota_bytes: 1000000, upload_limits: { file_bytes: 26214400, total_bytes: 104857600, files: 200 },
    preferred_taxonomy: "icd10" as const, nutrition_units: "metric" as const, default_private: false, hide_past_reminders: true, caregiver_digest_enabled: false, digest_email_enabled: false, archive_import_enabled: false, cancel_at_period_end: false,
    plan_summary: { mode: "early_access" as const, display_name: "Early access", included_features: [], excluded_features: [], upgrade_available: false, manage_available: false } },
].flatMap(base => [base,
  { ...base, billing_enabled: true, plan_summary: { ...base.plan_summary!, mode: "billing" as const, display_name: "Free plan" } },
  { ...base, billing_enabled: true, plan: "family", plan_status: "active", plan_summary: { ...base.plan_summary!, mode: "billing" as const, display_name: "Family plan", manage_available: true } },
  { ...base, billing_enabled: true, plan: "free", plan_status: "canceled", member_seats: 0, user_seats: 0, storage_quota_bytes: 0, upload_limits: { file_bytes: 26214400, total_bytes: 104857600, files: 200 }, plan_summary: { ...base.plan_summary!, mode: "billing" as const, display_name: "Free plan", upgrade_available: true } },
]);
const readyJob = (kind: "archive" | "backup"): ExportJob => ({ id: `ready-${kind}`, kind, status: "ready", filename: `${kind}.zip`, byte_size: 4, result: null, error: null, created_at: "2026-10-20T12:00:00Z", expires_at: "2099-01-01T00:00:00Z" });
function renderYourData(usage: UnitUsage = portabilityStates[0], jobs: ExportJob[] = []) {
  owner.role = "owner";
  vi.spyOn(api, "unitUsage").mockResolvedValue(usage);
  vi.spyOn(api, "listExports").mockResolvedValue(jobs);
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.spyOn(api, "stepUp").mockResolvedValue({ step_up_token: "receipt-sentinel", expires_at: "2099-01-01T00:00:00Z" });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const node = () => <QueryClientProvider client={qc}><MemoryRouter><DataExportPage /></MemoryRouter></QueryClientProvider>;
  return { ...render(node()), node };
}
async function confirmProof() {
  fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: "secret" } });
  await waitFor(() => expect((screen.getByRole("button", { name: "Confirm" }) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
}
it("Your data explains the matching phrase, restore and distinct JSON/FHIR contents", async () => {
  const { container } = renderYourData();
  await screen.findByRole("button", { name: "Download encrypted backup" });
  expect(screen.getByText("An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts.")).toBeTruthy();
  expect(screen.getByText(/You cannot upload a backup to restore it yourself\./)).toBeTruthy();
  const disclosure = screen.getByRole("button", { name: "Advanced — JSON and FHIR" });
  expect(disclosure.getAttribute("aria-expanded")).toBe("false");
  disclosure.focus(); expect(document.activeElement).toBe(disclosure);
  fireEvent.click(disclosure);
  expect(disclosure.getAttribute("aria-expanded")).toBe("true");
  expect(screen.getByText("JSON includes people, relationships, medical records and document metadata, without original file bytes.")).toBeTruthy();
  expect(screen.getByText("FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /download.*(json|fhir)|choose a file/i })).toBeNull();
  expect((await axe.run(container, { rules: { "color-contrast": { enabled: false } } })).violations).toEqual([]);
});
for (const [index, usage] of portabilityStates.entries()) {
  it.each(["archive", "backup", "prepare-archive", "prepare-backup", "job-archive", "job-backup"])(`plan state ${index}: %s cancellation and captured success`, async control => {
    const kind = control.endsWith("backup") ? "backup" : "archive";
    const result = { blob: new Blob(["file"]), filename: `${kind}.zip` };
    const archive = vi.spyOn(api, "downloadArchive").mockResolvedValue(result);
    const backup = vi.spyOn(api, "downloadBackup").mockResolvedValue(result);
    const prepare = vi.spyOn(api, "requestExport").mockResolvedValue(readyJob(kind));
    const job = vi.spyOn(api, "downloadExportJob").mockResolvedValue(result);
    const publish = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:file");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    renderYourData(usage, control.startsWith("job") ? [readyJob(kind)] : []);
    if (control.includes("-")) fireEvent.click(screen.getByText("Taking too long? Prepare it in the background"));
    if (control === "archive") {
      fireEvent.click(screen.getByRole("checkbox"));
      fireEvent.click(screen.getByText("Add a passphrase"));
      fireEvent.change(screen.getByLabelText("Passphrase", { selector: "input#arc-pass" }), { target: { value: "captured-secret" } });
    }
    const label = control.startsWith("job") ? /^Download$/ : control.startsWith("prepare") ? new RegExp(`^Prepare ${kind}$`) : kind === "archive" ? "Download my archive" : "Download encrypted backup";
    const trigger = await screen.findByRole("button", { name: label });
    await waitFor(() => expect((trigger as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(trigger);
    await screen.findByRole("dialog", { name: "Confirm it's you" });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    for (const call of [archive, backup, prepare, job, publish]) expect(call).not.toHaveBeenCalled();
    await waitFor(() => expect((trigger as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(trigger); await confirmProof();
    const target = control === "archive" ? archive : control === "backup" ? backup : control.startsWith("prepare") ? prepare : job;
    await waitFor(() => expect(target).toHaveBeenCalledOnce());
    if (control === "archive") expect(archive).toHaveBeenCalledWith("family", { stepUpToken: "receipt-sentinel", memberIds: undefined });
    else if (control === "backup") expect(backup).toHaveBeenCalledWith("family", { stepUpToken: "receipt-sentinel" });
    else if (control.startsWith("prepare")) expect(prepare).toHaveBeenCalledWith("family", kind, { stepUpToken: "receipt-sentinel" });
    else expect(job).toHaveBeenCalledWith("family", `ready-${kind}`, { stepUpToken: "receipt-sentinel" });
    if (control.startsWith("prepare")) expect(publish).not.toHaveBeenCalled();
    else await waitFor(() => expect(publish).toHaveBeenCalledOnce(), { timeout: 10_000 });
  });
}
it.each(["archive", "backup"] as const)("expired proof downloads the same ready %s job without a second preparation", async kind => {
  let now = Date.parse("2026-10-20T12:00:00Z");
  vi.spyOn(Date, "now").mockImplementation(() => now);
  const prepare = vi.spyOn(api, "requestExport").mockResolvedValue(readyJob(kind));
  const download = vi.spyOn(api, "downloadExportJob").mockResolvedValue({ blob: new Blob(["file"]), filename: "file.zip" });
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:file"); vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {}); vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  renderYourData();
  vi.mocked(api.stepUp).mockImplementation(async () => ({ step_up_token: "receipt", expires_at: new Date(now + 300000).toISOString() }));
  fireEvent.click(screen.getByText("Taking too long? Prepare it in the background"));
  const trigger = await screen.findByRole("button", { name: `Prepare ${kind}` });
  await waitFor(() => expect((trigger as HTMLButtonElement).disabled).toBe(false)); fireEvent.click(trigger);
  await confirmProof(); await waitFor(() => expect(prepare).toHaveBeenCalledOnce());
  vi.mocked(api.listExports).mockResolvedValue([readyJob(kind)]);
  // Open the same section again to read the now-ready job using its existing query.
  fireEvent.click(screen.getByText("Taking too long? Prepare it in the background"));
  fireEvent.click(screen.getByText("Taking too long? Prepare it in the background"));
  const ready = await screen.findByRole("button", { name: "Download" });
  now += 300000; fireEvent.click(ready);
  await screen.findByRole("dialog", { name: "Confirm it's you" });
  expect(download).not.toHaveBeenCalled(); await confirmProof();
  await waitFor(() => expect(download).toHaveBeenCalledWith("family", `ready-${kind}`, { stepUpToken: "receipt" }));
  expect(prepare).toHaveBeenCalledOnce(); expect(api.stepUp).toHaveBeenCalledTimes(2);
});

it.each(["proof", "download"])("family switch during pending %s cannot publish the captured archive", async pending => {
  let finishProof!: (result: Awaited<ReturnType<typeof api.stepUp>>) => void;
  let finishDownload!: (result: Awaited<ReturnType<typeof api.downloadArchive>>) => void;
  const download = vi.spyOn(api, "downloadArchive").mockImplementation(() => new Promise(resolve => { finishDownload = resolve; }));
  const publish = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:file");
  const { rerender, node } = renderYourData();
  if (pending === "proof") vi.mocked(api.stepUp).mockImplementation(() => new Promise(resolve => { finishProof = resolve; }));
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(screen.getByRole("button", { name: "Download my archive" }));
  await confirmProof();
  await waitFor(() => expect(api.stepUp).toHaveBeenCalledOnce());
  if (pending === "download") await waitFor(() => expect(download).toHaveBeenCalledOnce());
  owner.id = "other-family";
  rerender(node());
  await act(async () => {
    if (pending === "proof") finishProof({ step_up_token: "stale", expires_at: "2099-01-01T00:00:00Z" });
    else finishDownload({ blob: new Blob(["file"]), filename: "archive.zip" });
  });
  if (pending === "proof") expect(download).not.toHaveBeenCalled();
  expect(publish).not.toHaveBeenCalled();
  expect(toast.success).not.toHaveBeenCalled();
});

it.each([429, 503])("proof %s preserves the archive draft and session without releasing data", async status => {
  const before = sessionIdentity();
  const download = vi.spyOn(api, "downloadArchive");
  renderYourData();
  vi.mocked(api.stepUp).mockRejectedValue(new ApiError(status, "Try again later."));
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(screen.getByText("Add a passphrase"));
  const passphrase = screen.getByLabelText("Passphrase", { selector: "input#arc-pass" });
  fireEvent.change(passphrase, { target: { value: "keep-my-draft" } });
  fireEvent.click(screen.getByRole("button", { name: "Download my archive" }));
  await confirmProof();
  await screen.findByText(/Try again later|Try again in|temporarily unavailable/i);
  expect(download).not.toHaveBeenCalled();
  expect((passphrase as HTMLInputElement).value).toBe("keep-my-draft");
  expect((screen.getByRole("checkbox", { hidden: true }) as HTMLInputElement).checked).toBe(true);
  expect(sessionIdentity()).toBe(before);
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
});

it("deleting a prepared export uses the existing mutation without a bulk-egress proof", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  const realDeleteExport = actual.api.deleteExport;
  vi.spyOn(api, "deleteExport").mockImplementation(realDeleteExport);
  const requests: RequestInit[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) => {
    requests.push(init ?? {});
    return new Response(null, { status: 204 });
  });
  renderYourData(portabilityStates[3], [readyJob("archive")]);
  fireEvent.click(screen.getByText("Taking too long? Prepare it in the background"));
  fireEvent.click(await screen.findByRole("button", { name: "Delete export" }));
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(requests).toHaveLength(1));
  expect(requests[0].method).toBe("DELETE");
  expect(new Headers(requests[0].headers).has("X-Step-Up-Token")).toBe(false);
  expect(api.stepUp).not.toHaveBeenCalled();
  expect(screen.queryByRole("dialog", { name: "Confirm it's you" })).toBeNull();
});

it.each([
  [409, "export_authority_changed", "Prepare a new archive."],
  [404, "not found", "Could not build the archive."],
])("handles archive refusal %s ordinarily after step-up", async (status, detail, message) => {
  const download = vi.spyOn(api, "downloadArchive").mockRejectedValue(new ApiError(Number(status), String(detail)));
  vi.spyOn(api, "stepUp").mockResolvedValue({ step_up_token: "receipt", expires_at: "2099-01-01T00:00:00Z" });
  mount();
  const button = screen.getByRole("button", { name: "Download my archive" });
  expect(button.hasAttribute("disabled")).toBe(true);
  await userEvent.click(screen.getByRole("checkbox"));
  await userEvent.click(button);
  expect(download).not.toHaveBeenCalled();
  await userEvent.type(await screen.findByLabelText("Current password"), "secret");
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith(message));
  expect(toast.success).not.toHaveBeenCalled();
  expect(download).toHaveBeenCalledWith("family", { stepUpToken: "receipt", memberIds: undefined });
  expect(screen.getByRole("button", { name: "Download my archive" }).hasAttribute("disabled")).toBe(false);
});
it("saves the unlock page on its own, as built", async () => {
  const publish = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:page");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  mount();
  await userEvent.click(screen.getByRole("button", { name: "Save the unlock page" }));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect((click.mock.contexts[0] as HTMLAnchorElement).download).toBe("dossiermd-unlock.html");
  expect(await (publish.mock.calls[0][0] as Blob).text()).toBe(unlockPage);
  expect((publish.mock.calls[0][0] as Blob).type).toBe("application/octet-stream");
});
it.each(["archive-secret", ""])("a download with passphrase %j holds the person's own journal words, added here", async (passphrase) => {
  await storeJournalKey(journalArchive.user_id, Uint8Array.from(atob(journalArchive.vk_journal), (c) => c.charCodeAt(0)), { persistReload: false });
  owner.id = journalArchive.family_id;
  const archive = Uint8Array.from(atob(journalArchive.zip), (c) => c.charCodeAt(0));
  vi.spyOn(api, "stepUp").mockResolvedValue({ step_up_token: "receipt", expires_at: "2099-01-01T00:00:00Z" });
  const download = vi.spyOn(api, "downloadArchive").mockResolvedValue({ blob: new Blob([archive]), filename: "a.zip", unreadableDays: 1 });
  const publish = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:file");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  mount();
  await userEvent.click(screen.getByRole("checkbox"));
  if (passphrase) {
    await userEvent.click(screen.getByText("Add a passphrase"));
    await userEvent.type(screen.getByLabelText("Passphrase", { selector: "input#arc-pass" }), passphrase);
  }
  await userEvent.click(screen.getByRole("button", { name: /download my archive/i }));
  await userEvent.type(await screen.findByLabelText("Current password"), "secret");
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  const sealed = "1 journal or cycle day could not be opened, so it is not in this file. The README in the file says which day. The words of 1 journal entry could not be opened on this device, so they are not in this file.";
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Archive downloaded", {
    description: passphrase ? `${sealed} It needs the unlock page to open, so save that page too.` : sealed,
  }), { timeout: 10_000 });
  expect(JSON.stringify(download.mock.calls)).not.toContain("archive-secret");
  const saved = await (publish.mock.calls[0][0] as Blob).text();
  expect(saved.startsWith(passphrase ? "DMARC1" : "PK")).toBe(true);
  expect(saved.includes("Walked by the lake.")).toBe(!passphrase);
  await clearVaultCustody();
});
it("refuses a passphrase the archive format can't take before downloading anything", async () => {
  const download = vi.spyOn(api, "downloadArchive");
  mount();
  await userEvent.click(screen.getByRole("checkbox"));
  await userEvent.click(screen.getByText("Add a passphrase"));
  fireEvent.change(screen.getByLabelText("Passphrase", { selector: "input#arc-pass" }), { target: { value: "x".repeat(257) } });
  await userEvent.click(screen.getByRole("button", { name: /download my archive/i }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Use a passphrase of 8 to 256 characters, with no tabs, line breaks or unknown characters."));
  expect(download).not.toHaveBeenCalled();
});
it("imports a protected archive without its passphrase or the journal words in it", async () => {
  await storeJournalKey(journalArchive.user_id, decode(journalArchive.vk_journal), { persistReload: false });
  const { blob } = await addJournalWords(new Blob([decode(journalArchive.zip)]), journalArchive.family_id, journalArchive.user_id);
  expect(await blob.text()).toContain("Walked by the lake.");
  const protectedFile = new File([await protectArchive(blob, "archive-secret")], "a.zip.enc");
  const send = vi.spyOn(api, "importArchive").mockResolvedValue({ counts: {} } as never);
  mount();
  await userEvent.upload(await screen.findByLabelText("Import archive file"), protectedFile);
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This archive is passphrase-protected — enter its passphrase, then import again."));
  expect(send).not.toHaveBeenCalled();
  await userEvent.click(screen.getByText("The archive has a passphrase"));
  await userEvent.type(screen.getByLabelText("Archive passphrase"), "archive-secret");
  await userEvent.upload(screen.getByLabelText("Import archive file"), protectedFile);
  await waitFor(() => expect(send).toHaveBeenCalled(), { timeout: 10_000 });
  const [, sent, filename] = send.mock.calls[0];
  expect(filename).toBe("a.zip.enc");
  const body = await sent.text();
  expect(body.startsWith("PK")).toBe(true);
  expect(body).not.toContain("Walked by the lake.");
  expect(JSON.stringify(send.mock.calls)).not.toContain("archive-secret");
  clearVaultCustody();
});
it("doesn't send an import after the person who started it signed out", async () => {
  const send = vi.spyOn(api, "importArchive");
  mount();
  let opened = () => {};
  const file = archiveFile();
  vi.spyOn(file, "slice").mockImplementation(() => ({ arrayBuffer: () => new Promise<ArrayBuffer>((done) => { opened = () => done(new ArrayBuffer(28)); }) }) as Blob);
  await userEvent.upload(await screen.findByLabelText("Import archive file"), file);
  await waitFor(() => expect(file.slice).toHaveBeenCalled());
  vi.mocked(file.slice).mockRestore();
  clearTokens();
  opened();
  await waitFor(() => expect((screen.getByRole("button", { name: /Choose a file/ }) as HTMLButtonElement).disabled).toBe(false));
  expect(send).not.toHaveBeenCalled();
  expect(toast.error).not.toHaveBeenCalled();
});
