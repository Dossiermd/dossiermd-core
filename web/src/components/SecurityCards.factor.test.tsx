import { establishSession as saveTokens } from "@/lib/browserSession.apiTestSupport";
import { vi } from "vitest";
vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("qrcode", () => ({ default: { toDataURL: vi.fn().mockResolvedValue("data:image/png;base64,") } }));
vi.mock("@simplewebauthn/browser", () => ({ startRegistration: vi.fn() }));

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { startRegistration } from "@simplewebauthn/browser";
import { toast } from "sonner";
import { api, ApiError, clearTokens, NetworkError } from "@/lib/api";
import { RECOVERY_NOT_SHOWN } from "@/lib/authMessages";
import { resetOfflineState } from "@/lib/offlineState";
import { FORM_WRITE_TIMEOUT_MS, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { PasskeysCard, TwoFactorCard } from "./SecurityCards";
import { passwordHashAccount } from "@/test/accountMode";
import { beforeEach as beforeEachAccountMode } from "vitest";
// These suites describe a password-hash account: the form sends its password as before.
beforeEachAccountMode(() => { passwordHashAccount(); });

function mount(card = <TwoFactorCard />, enabled = false, statusError?: Error) {
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled, recovery_acknowledged: false, recovery_codes_remaining: enabled ? 10 : 0, has_passkey: false });
  if (statusError) vi.mocked(api.twofaStatus).mockRejectedValue(statusError);
  vi.spyOn(api, "twofaSetup").mockResolvedValue({ secret: "retained-secret", uri: "otpauth://totp/DossierMD" });
  const client = new QueryClient({ defaultOptions: {
    queries: { retry: false, networkMode: "always" }, mutations: { networkMode: "always" },
  } });
  render(<QueryClientProvider client={client}><MemoryRouter>{card}</MemoryRouter></QueryClientProvider>);
  return client;
}

// Setup itself needs the current password; the same field carries into enable.
async function startSetup(password = "correct-password") {
  fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: password } });
  fireEvent.click(await screen.findByRole("button", { name: "Set up two-factor authentication" }));
}

async function enableFromSetup() {
  await startSetup();
  fireEvent.change(await screen.findByLabelText("Code from app"), { target: { value: "123456" } });
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "correct-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm & enable" }));
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  clearTokens();
  resetOfflineState();
});

it.each([
  new DOMException("already registered", "InvalidStateError"),
  Object.assign(new Error("already registered"), { code: "ERROR_AUTHENTICATOR_PREVIOUSLY_REGISTERED" }),
  new DOMException("insecure origin", "SecurityError"),
  new DOMException("cancelled", "NotAllowedError"),
])("distinguishes passkey registration errors (%s)", async (error) => {
  vi.spyOn(api, "listPasskeys").mockResolvedValue([]);
  vi.spyOn(api, "passkeyRegisterBegin").mockResolvedValue({} as never);
  const complete = vi.spyOn(api, "passkeyRegisterComplete");
  vi.mocked(startRegistration).mockRejectedValue(error);
  mount(<PasskeysCard />);
  const add = await screen.findByRole("button", { name: "Add a passkey" });
  await waitFor(() => expect(add).toHaveProperty("disabled", false));
  fireEvent.click(add);
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "correct-password" } });
  await waitFor(() => expect(screen.getByRole("button", { name: "Confirm & add passkey" })).toHaveProperty("disabled", false));
  fireEvent.click(screen.getByRole("button", { name: "Confirm & add passkey" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(error.name === "SecurityError"
    ? "Your browser couldn't create a passkey on this device. Check the browser's security settings and try again."
    : error.name === "NotAllowedError"
      ? "The passkey prompt was cancelled or timed out. Try again."
      : "This device already has a passkey for your account."));
  expect(complete).not.toHaveBeenCalled();
});

it("renders the native readable enable422 sentence", async () => {
  vi.spyOn(api, "twofaEnable").mockRejectedValue(new ApiError(422, "raw validation detail"));
  mount();
  await enableFromSetup();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Enter your current password and the 6-digit code from your app."));
});

it.each([new NetworkError(), new ApiError(503, "proxy")])("uses house unknown copy when the setup answer is lost (%s)", async (error) => {
  mount();
  vi.mocked(api.twofaSetup).mockRejectedValue(error);
  await startSetup();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(UNCONFIRMED_WRITE_MESSAGE));
  expect(screen.getByRole("button", { name: "Set up two-factor authentication" })).toHaveProperty("disabled", false);
});

it("renders the native readable disable422 sentence", async () => {
  vi.spyOn(api, "twofaDisable").mockRejectedValue(new ApiError(422, "raw validation detail"));
  mount(<TwoFactorCard />, true);
  fireEvent.change(await screen.findByLabelText("Disable — enter a current code"), { target: { value: "123456" } });
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "correct-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Disable" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Enter the 6-digit code from your app or a recovery code."));
  expect(api.twofaDisable).toHaveBeenCalledWith("123456", { current_password: "correct-password" });
});

it.each([true, false])("rereads a lost enable and keeps a truthful retry (server enabled: %s)", async (enabled) => {
  const enable = vi.spyOn(api, "twofaEnable").mockRejectedValueOnce(new NetworkError())
    .mockResolvedValue({ recovery_codes: ["fresh-code"], recovery_generation: "00000000-0000-4000-8000-000000000001" });
  mount();
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled, recovery_acknowledged: false, recovery_codes_remaining: enabled ? 10 : 0, has_passkey: false });
  await enableFromSetup();
  expect(await screen.findByText(UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
  expect(await screen.findByText(enabled
    ? "Two-factor authentication is on, but the recovery codes weren't received. Press Get recovery codes to replace them and see the codes that work."
    : "Two-factor authentication is off. Press Confirm & enable to try again.")).toBeTruthy();
  expect(api.twofaStatus).toHaveBeenCalledTimes(2);
  expect(api.twofaStatus).toHaveBeenLastCalledWith({ timeoutMs: 4_000 });
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "correct-password");
  expect(screen.getByText("retained-secret")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: enabled ? "Get recovery codes" : "Confirm & enable" }));
  expect(await screen.findByText("fresh-code")).toBeTruthy();
  expect(enable).toHaveBeenCalledTimes(2);
  expect(screen.queryByText(UNCONFIRMED_WRITE_MESSAGE)).toBeNull();
});

it("offers new recovery codes when the enable was saved but its codes were lost", async () => {
  const enable = vi.spyOn(api, "twofaEnable").mockResolvedValueOnce(null)
    .mockResolvedValue({ recovery_codes: ["fresh-code"], recovery_generation: "00000000-0000-4000-8000-000000000001" });
  mount();
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  await enableFromSetup();
  expect(await screen.findByText(RECOVERY_NOT_SHOWN)).toBeTruthy();
  expect(screen.queryByText("retained-secret")).toBeNull();
  fireEvent.change(await screen.findByLabelText("Code for new recovery codes"), { target: { value: "654321" } });
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "correct-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Get new recovery codes" }));
  expect(await screen.findByText("fresh-code")).toBeTruthy();
  expect(screen.queryByText(RECOVERY_NOT_SHOWN)).toBeNull();
  expect(enable).toHaveBeenCalledTimes(2);
});

it("does not claim enabled or disabled when the lost-enable status read fails", async () => {
  vi.spyOn(api, "twofaEnable").mockRejectedValue(new ApiError(503, "proxy"));
  mount();
  vi.mocked(api.twofaStatus).mockRejectedValue(new NetworkError());
  await enableFromSetup();
  expect(await screen.findByText("Two-factor status couldn't be checked. Connect to the internet and try again.")).toBeTruthy();
  expect(screen.queryByText(/Two-factor authentication is off/)).toBeNull();
  expect(screen.queryByText(/Two-factor authentication is on/)).toBeNull();
  expect(screen.getByRole("button", { name: "Confirm & enable" })).toHaveProperty("disabled", true);
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("button", { name: "Get recovery codes" })).toHaveProperty("disabled", false);
});

it("keeps recovery reachable after a lost enable followed by a refused retry", async () => {
  const enable = vi.spyOn(api, "twofaEnable").mockRejectedValueOnce(new NetworkError())
    .mockRejectedValueOnce(new ApiError(400, "Invalid code."))
    .mockResolvedValue({ recovery_codes: ["fresh-code"], recovery_generation: "00000000-0000-4000-8000-000000000001" });
  mount();
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  await enableFromSetup();
  const retry = await screen.findByRole("button", { name: "Get recovery codes" });
  await waitFor(() => expect(retry).toHaveProperty("disabled", false));
  fireEvent.click(retry);
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Invalid code."));
  expect(screen.getByText(UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "correct-password");
  fireEvent.change(screen.getByLabelText("Code from app"), { target: { value: "654321" } });
  await waitFor(() => expect(screen.getByRole("button", { name: "Get recovery codes" })).toHaveProperty("disabled", false));
  fireEvent.click(screen.getByRole("button", { name: "Get recovery codes" }));
  expect(await screen.findByText("fresh-code")).toBeTruthy();
  expect(enable).toHaveBeenLastCalledWith({ code: "654321", current_password: "correct-password" });
});

it("keeps normal status reads at 30 seconds, proof at four seconds, and security writes to the canonical 20-second deadline", async () => {
  const deadline = vi.spyOn(AbortSignal, "timeout");
  vi.stubGlobal("fetch", vi.fn().mockImplementation(() => new Response(JSON.stringify({ secret: "secret", uri: "uri", recovery_codes: [] }), {
    status: 200, headers: { "content-type": "application/json" },
  })));
  await api.twofaStatus();
  await api.twofaStatus({ timeoutMs: 4_000 });
  await api.twofaSetup({ current_password: "password" });
  expect(FORM_WRITE_TIMEOUT_MS).toBe(20_000);
  expect(deadline.mock.calls.map(([milliseconds]) => milliseconds)).toEqual([30_000, 4_000, 20_000]);
});

it("releases a pending enable at its deadline and reads back server truth", async () => {
  vi.spyOn(AbortSignal, "timeout").mockImplementation((milliseconds) => {
    const controller = new AbortController();
    setTimeout(() => controller.abort(), milliseconds);
    return controller.signal;
  });
  vi.stubGlobal("fetch", vi.fn().mockImplementation((_url, options: RequestInit) => new Promise((_resolve, reject) => {
    options.signal!.addEventListener("abort", () => reject(new DOMException("deadline", "AbortError")));
  })));
  await saveTokens({ access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer" });
  mount();
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  await startSetup("password");
  await screen.findByLabelText("Code from app");
  vi.useFakeTimers();
  fireEvent.change(screen.getByLabelText("Code from app"), { target: { value: "123456" } });
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "password" } });
  fireEvent.click(screen.getByRole("button", { name: "Confirm & enable" }));
  // The change's own deadline, then the refresh that asks what became of it.
  await act(async () => { await vi.advanceTimersByTimeAsync(20_000 + 30_000); });
  vi.useRealTimers();
  expect(await screen.findByRole("button", { name: "Get recovery codes" })).toHaveProperty("disabled", false);
  expect(screen.getByText(UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
  expect(api.twofaStatus).toHaveBeenCalledTimes(2);
});

it("uses the ordinary status read and renders a failed read with Retry instead of setup", async () => {
  mount(<TwoFactorCard />, false, new NetworkError());
  expect(await screen.findByText("Two-factor status couldn't be checked. Connect to the internet and try again.")).toBeTruthy();
  expect(api.twofaStatus).toHaveBeenCalledWith();
  expect(screen.queryByRole("button", { name: "Set up two-factor authentication" })).toBeNull();
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("button", { name: "Set up two-factor authentication" })).toBeTruthy();
  expect(api.twofaStatus).toHaveBeenLastCalledWith();
});

it("keeps the setup and typed fields through a normal refetch and an independent proof failure", async () => {
  vi.spyOn(api, "twofaEnable").mockRejectedValue(new NetworkError());
  const qc = mount();
  await startSetup();
  fireEvent.change(await screen.findByLabelText("Code from app"), { target: { value: "123456" } });
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "correct-password" } });
  let rejectProof!: (error: Error) => void;
  vi.mocked(api.twofaStatus).mockImplementation((opts) => opts?.timeoutMs
    ? new Promise((_resolve, reject) => { rejectProof = reject; })
    : Promise.resolve({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm & enable" }));
  await screen.findByText(UNCONFIRMED_WRITE_MESSAGE);
  expect(rejectProof).toBeTypeOf("function");
  await act(async () => { await qc.invalidateQueries({ queryKey: ["2fa-status"] }); });
  expect(api.twofaStatus).toHaveBeenLastCalledWith();
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "correct-password");
  expect(screen.getByLabelText("Code from app")).toHaveProperty("value", "123456");
  expect(screen.getByText("retained-secret")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Confirm & enable" })).toHaveProperty("disabled", true);
  await act(async () => { rejectProof(new NetworkError()); });
  await screen.findByText("Two-factor status couldn't be checked. Connect to the internet and try again.");
  expect(screen.queryByText(/Two-factor authentication is on/)).toBeNull();
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "correct-password");
  expect(api.twofaStatus).toHaveBeenCalledTimes(3);
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Get recovery codes" })).toHaveProperty("disabled", false));
  expect(api.twofaStatus).toHaveBeenLastCalledWith({ timeoutMs: 4_000 });
});

// --- Recovery step, explicit reissue, setup password -------------------------
// ↔ Android ui/TwoFactorSettingsTest.kt ↔ iOS TwoFactorRecoveryTests.swift.

const G2 = "00000000-0000-4000-8000-000000000002";

it("setup needs the current password and sends it", async () => {
  mount();
  const setup = await screen.findByRole("button", { name: "Set up two-factor authentication" });
  expect(setup).toHaveProperty("disabled", true);
  await startSetup("my-password");
  await screen.findByLabelText("Code from app");
  expect(api.twofaSetup).toHaveBeenCalledWith({ current_password: "my-password" });
});

it("finishes only the shown generation after the checkbox, and only on 204", async () => {
  vi.spyOn(api, "twofaEnable").mockResolvedValue({ recovery_codes: ["rc-one", "rc-two"], recovery_generation: G2 });
  const ack = vi.spyOn(api, "twofaAcknowledge").mockResolvedValue(undefined);
  mount();
  await enableFromSetup();
  expect(await screen.findByText("rc-one")).toBeTruthy();
  const finish = screen.getByRole("button", { name: "Finish" });
  expect(finish).toHaveProperty("disabled", true);
  fireEvent.click(screen.getByLabelText("I saved these recovery codes somewhere safe."));
  await waitFor(() => expect(screen.getByRole("button", { name: "Finish" })).toHaveProperty("disabled", false));
  fireEvent.click(screen.getByRole("button", { name: "Finish" }));
  await waitFor(() => expect(screen.queryByText("rc-one")).toBeNull());
  expect(ack).toHaveBeenCalledTimes(1);
  expect(ack).toHaveBeenCalledWith({ recovery_generation: G2, saved: true });
  expect(api.twofaEnable).toHaveBeenCalledTimes(1);
});

it("keeps the codes for an explicit retry after 503 and never re-enables", async () => {
  vi.spyOn(api, "twofaEnable").mockResolvedValue({ recovery_codes: ["rc-one"], recovery_generation: G2 });
  const ack = vi.spyOn(api, "twofaAcknowledge").mockRejectedValueOnce(new ApiError(503, "busy")).mockResolvedValue(undefined);
  mount();
  await enableFromSetup();
  await screen.findByText("rc-one");
  fireEvent.click(screen.getByLabelText("I saved these recovery codes somewhere safe."));
  fireEvent.click(await screen.findByRole("button", { name: "Finish" }));
  expect(await screen.findByText("We couldn't record that you saved these codes. They still work. Press Finish again.")).toBeTruthy();
  expect(screen.getByText("rc-one")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Finish" }));
  await waitFor(() => expect(screen.queryByText("rc-one")).toBeNull());
  expect(ack).toHaveBeenCalledTimes(2);
  expect(ack.mock.calls.every(([body]) => body.recovery_generation === G2)).toBe(true);
  expect(api.twofaEnable).toHaveBeenCalledTimes(1);
});

it("discards replaced codes on 409 and offers Get new recovery codes", async () => {
  vi.spyOn(api, "twofaEnable").mockResolvedValue({ recovery_codes: ["rc-one"], recovery_generation: G2 });
  vi.spyOn(api, "twofaAcknowledge").mockRejectedValue(new ApiError(409, "recovery_codes_replaced"));
  mount();
  await enableFromSetup();
  await screen.findByText("rc-one");
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  fireEvent.click(screen.getByLabelText("I saved these recovery codes somewhere safe."));
  fireEvent.click(await screen.findByRole("button", { name: "Finish" }));
  expect(await screen.findByText("These recovery codes were replaced. Get new recovery codes to see the ones that work.")).toBeTruthy();
  expect(screen.queryByText("rc-one")).toBeNull();
  expect(await screen.findByRole("button", { name: "Get new recovery codes" })).toBeTruthy();
  expect(api.twofaEnable).toHaveBeenCalledTimes(1);
});

it("never enables Finish without a generation from an old server", async () => {
  vi.spyOn(api, "twofaEnable").mockResolvedValue({ recovery_codes: ["rc-one"] } as never);
  mount();
  await enableFromSetup();
  await screen.findByText("rc-one");
  fireEvent.click(screen.getByLabelText("I saved these recovery codes somewhere safe."));
  expect(screen.getByRole("button", { name: "Finish" })).toHaveProperty("disabled", true);
});

it("reissues only on an explicit Get new recovery codes with fresh password and code", async () => {
  const enable = vi.spyOn(api, "twofaEnable").mockResolvedValue({ recovery_codes: ["rc-new"], recovery_generation: G2 });
  mount(<TwoFactorCard />, true);
  expect(await screen.findByText("New codes replace all earlier recovery codes.")).toBeTruthy();
  const get = screen.getByRole("button", { name: "Get new recovery codes" });
  expect(get).toHaveProperty("disabled", true);
  fireEvent.change(screen.getByLabelText("Code for new recovery codes"), { target: { value: "654321" } });
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "correct-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Get new recovery codes" }));
  expect(await screen.findByText("rc-new")).toBeTruthy();
  expect(enable).toHaveBeenCalledTimes(1);
  expect(enable).toHaveBeenCalledWith({ code: "654321", current_password: "correct-password" });
});

it("links the authenticator app only for an otpauth address", async () => {
  mount();
  await startSetup();
  expect((await screen.findByRole("link", { name: "Open in authenticator app" })).getAttribute("href"))
    .toBe("otpauth://totp/DossierMD");
  cleanup();
  mount();
  vi.mocked(api.twofaSetup).mockResolvedValue({ secret: "retained-secret", uri: "javascript:alert(1)" });
  await startSetup();
  expect(await screen.findByText("Or type the secret in manually:")).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Open in authenticator app" })).toBeNull();
});
