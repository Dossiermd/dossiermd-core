import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthContext } from "@/providers/AuthProvider";
import { api, ApiError } from "@/lib/api";
import { ERASURE_COPY, noOwnerWarning } from "@/lib/erasure";
import { AccountActions } from "./SettingsPage";
import { LoginPage } from "./LoginPage";
import { proofOf } from "@/test/passwordProof";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));
// Replace the global Storybook mutation proxy with controlled receipt responses.
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    api: { ...actual.api, closeAccount: vi.fn(), getCloseAccountPreview: vi.fn(), twofaStatus: vi.fn(), stepUpPasskeyBegin: vi.fn() },
  };
});
vi.mock("@simplewebauthn/browser", () => ({ startAuthentication: vi.fn(async () => ({ id: "cred" })) }));
const logout = vi.fn();
function SignedOutScreen() {
  const location = useLocation();
  return <><LoginPage /><output>{location.pathname}{location.search}</output></>;
}
async function openDialog(client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })) {
  render(<QueryClientProvider client={client}>
    <AuthContext.Provider value={{ logout } as unknown as React.ContextType<typeof AuthContext>}>
      <MemoryRouter initialEntries={["/settings"]}>
        <Routes>
          <Route path="/settings" element={<AccountActions />} />
          <Route path="/login" element={<SignedOutScreen />} />
        </Routes>
      </MemoryRouter>
    </AuthContext.Provider>
  </QueryClientProvider>);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Close account…" }));
  return user;
}
async function clickMode(user: ReturnType<typeof userEvent.setup>, name: RegExp) {
  const password = await screen.findByLabelText("Your password") as HTMLInputElement;
  if (!password.value && !password.disabled) await user.type(password, "password123");
  await user.click(screen.getByRole("button", { name }));
}
beforeEach(() => {
  logout.mockClear();
  vi.mocked(api.closeAccount).mockReset();
  vi.mocked(api.twofaStatus).mockReset().mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.mocked(api.getCloseAccountPreview).mockReset().mockResolvedValue({ erase: [], shared: [] });
});

describe("close preview and shared-family choices", () => {
  const shared = {
    family_id: "f1", name: "Doe family", is_last_owner: false, left_without_owner: false,
    candidates: [{ user_id: "u2", display_name: "Robin" }],
  };
  it("previews solely-used counts and sends the selected shared-family choice", async () => {
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({
      erase: [{ family_id: "solo", name: "Personal family", members: 2, records: 3, documents: 4 }],
      shared: [shared],
    });
    vi.mocked(api.closeAccount).mockResolvedValue({ closed: true, shared_data: "keep", families_erased: 1, shares_revoked: 0, request_id: "r1" });
    const user = await openDialog();
    expect(await screen.findByText("Personal family")).toBeTruthy();
    expect(screen.getByText("2 people · 3 records · 4 documents")).toBeTruthy();
    expect(screen.getByText("Doe family")).toBeTruthy();
    await user.click(screen.getByRole("radio", { name: "Nothing stays — remove me completely" }));
    await user.type(screen.getByLabelText("Your password"), "password123");
    await clickMode(user, /Leave shared copies in place/);
    await waitFor(() => expect(api.closeAccount).toHaveBeenCalledWith("keep", {
      password: "", ...proofOf("password123"), totp_code: undefined,
      shared_families: [{ family_id: "f1", stays: "nothing", accept_no_owner: false }],
    }));
    expect(logout).toHaveBeenCalledTimes(1);
  });

  it("requires a new owner for an explicitly chosen last-owned shared family", async () => {
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ ...shared, is_last_owner: true }] });
    const user = await openDialog();
    await user.click(await screen.findByRole("radio", { name: "Only my name stays" }));
    expect((screen.getByRole("button", { name: /Leave shared copies in place/ }) as HTMLButtonElement).disabled).toBe(true);
    await user.selectOptions(screen.getByLabelText("New owner"), "u2");
    await user.type(screen.getByLabelText("Your password"), "password123");
    vi.mocked(api.closeAccount).mockResolvedValue({ closed: true, shared_data: "keep", families_erased: 0, shares_revoked: 0, request_id: "r1" });
    await clickMode(user, /Leave shared copies in place/);
    await waitFor(() => expect(api.closeAccount).toHaveBeenCalledWith("keep", {
      password: "", ...proofOf("password123"), totp_code: undefined,
      shared_families: [{ family_id: "f1", stays: "placeholder", accept_no_owner: false, new_owner_user_id: "u2" }],
    }));
  });

  it("warns about each family left without an owner and sends that it was accepted", async () => {
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ ...shared, left_without_owner: true, candidates: [] }, { ...shared, family_id: "f2", name: "Smith family" }] });
    vi.mocked(api.closeAccount).mockResolvedValue({ closed: true, shared_data: "keep", families_erased: 0, shares_revoked: 0, request_id: "r1" });
    const user = await openDialog();
    expect(within(await screen.findByRole("group", { name: "Doe family" })).getByText(noOwnerWarning("Doe family"))).toBeTruthy();
    expect(screen.queryByText(noOwnerWarning("Smith family"))).toBeNull();
    await user.type(screen.getByLabelText("Your password"), "password123");
    await clickMode(user, /Leave shared copies in place/);
    await waitFor(() => expect(api.closeAccount).toHaveBeenCalledWith("keep", expect.objectContaining({
      shared_families: [{ family_id: "f1", stays: "everything", accept_no_owner: true }, { family_id: "f2", stays: "everything", accept_no_owner: false }],
    })));
  });

  it("shows the warning after the server refuses to leave a family without an owner", async () => {
    vi.mocked(api.getCloseAccountPreview).mockResolvedValueOnce({ erase: [], shared: [shared] })
      .mockResolvedValue({ erase: [], shared: [{ ...shared, left_without_owner: true, candidates: [] }] });
    vi.mocked(api.closeAccount).mockRejectedValue(new ApiError(409, "no_owner_left"));
    const user = await openDialog();
    await screen.findByText("Doe family");
    await user.type(screen.getByLabelText("Your password"), "password123");
    await clickMode(user, /Leave shared copies in place/);
    expect(await screen.findByText(ERASURE_COPY.noOwnerLeft)).toBeTruthy();
    expect(await screen.findByText(noOwnerWarning("Doe family"))).toBeTruthy();
    expect(logout).not.toHaveBeenCalled();
  });

  it("blocks closing on a failed preview and lets the user retry the read", async () => {
    vi.mocked(api.getCloseAccountPreview).mockRejectedValueOnce(new Error("Offline"))
      .mockResolvedValueOnce({ erase: [], shared: [shared] });
    const user = await openDialog();
    await screen.findByRole("alert");
    expect(screen.queryByRole("button", { name: /Leave shared copies in place/ })).toBeNull();
    expect(api.closeAccount).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("radio", { name: "Everything stays with the family" })).toBeTruthy();
  });

  it("keeps the choices for two shared families independent and requires a password when everything stays", async () => {
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [shared, { ...shared, family_id: "f2", name: "Smith family" }] });
    vi.mocked(api.closeAccount).mockResolvedValue({ closed: true, shared_data: "keep", families_erased: 0, shares_revoked: 0, request_id: "r1" });
    const user = await openDialog();
    const doe = within(await screen.findByRole("group", { name: "Doe family" }));
    const smith = within(screen.getByRole("group", { name: "Smith family" }));
    await user.click(doe.getByRole("radio", { name: "Only my name stays" }));
    expect((smith.getByRole("radio", { name: "Everything stays with the family" }) as HTMLInputElement).checked).toBe(true);
    await user.click(doe.getByRole("radio", { name: "Everything stays with the family" }));
    expect(screen.getByLabelText("Your password")).toBeTruthy();
    await clickMode(user, /Leave shared copies in place/);
    await waitFor(() => expect(api.closeAccount).toHaveBeenCalledWith("keep", { password: "", ...proofOf("password123"), totp_code: undefined, shared_families: [{ family_id: "f1", stays: "everything", accept_no_owner: false }, { family_id: "f2", stays: "everything", accept_no_owner: false }] }));
  });

  it("keeps a new_owner_required refusal inline instead of suggesting closure happened", async () => {
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [shared] });
    vi.mocked(api.closeAccount).mockRejectedValue(new ApiError(422, "new_owner_required"));
    const user = await openDialog();
    await screen.findByText("Doe family");
    await clickMode(user, /Leave shared copies in place/);
    expect(await screen.findByText("Choose a new owner for each family where you are the last owner.")).toBeTruthy();
    expect(screen.queryByText(/account closure may already have completed/)).toBeNull();
    expect(logout).not.toHaveBeenCalled();
  });

  it("retries the exact submitted payload when a refreshed preview reorders the same memberships", async () => {
    const other = { ...shared, family_id: "f2", name: "Smith family" };
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ ...shared, is_last_owner: true }, other] });
    vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
    vi.mocked(api.closeAccount).mockRejectedValueOnce(new Error("Request timed out"))
      .mockResolvedValueOnce({ closed: true, shared_data: "revoke", families_erased: 0, shares_revoked: 0, request_id: "r1" });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const user = await openDialog(client);
    const doe = within(await screen.findByRole("group", { name: "Doe family" }));
    await user.click(doe.getByRole("radio", { name: "Nothing stays — remove me completely" }));
    await user.selectOptions(doe.getByLabelText("New owner"), "u2");
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.type(await screen.findByLabelText("Authentication code"), "123456");
    await clickMode(user, /Revoke everything I shared/);
    await screen.findByText(/account closure may already have completed/);
    expect(client.getMutationCache().getAll().every((mutation) => mutation.state.variables === undefined)).toBe(true);

    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [other, { ...shared, name: "Doe renamed", is_last_owner: true }] });
    await act(async () => client.invalidateQueries({ queryKey: ["close-account-preview"] }));
    expect(await screen.findByRole("group", { name: "Doe renamed" })).toBeTruthy();
    expect(screen.getByText(/account closure may already have completed/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.closeAccount).mock.calls).toEqual([
      ["revoke", { password: "", ...proofOf("password123"), totp_code: "123456", shared_families: [{ family_id: "f1", stays: "nothing", accept_no_owner: false, new_owner_user_id: "u2" }, { family_id: "f2", stays: "everything", accept_no_owner: false }] }],
      ["revoke", { password: "", ...proofOf("password123"), totp_code: "123456", shared_families: [{ family_id: "f1", stays: "nothing", accept_no_owner: false, new_owner_user_id: "u2" }, { family_id: "f2", stays: "everything", accept_no_owner: false }] }],
    ]);
  });

  it("returns to editable confirmation when refreshed membership adds a last-owner requirement and replaces a family", async () => {
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [shared, { ...shared, family_id: "f2", name: "Old family" }] });
    vi.mocked(api.closeAccount).mockRejectedValueOnce(new Error("Connection lost"))
      .mockResolvedValueOnce({ closed: true, shared_data: "keep", families_erased: 0, shares_revoked: 0, request_id: "r1" });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const user = await openDialog(client);
    await user.click(within(await screen.findByRole("group", { name: "Doe family" })).getByRole("radio", { name: "Nothing stays — remove me completely" }));
    await user.type(screen.getByLabelText("Your password"), "password123");
    await clickMode(user, /Leave shared copies in place/);
    await screen.findByText(/account closure may already have completed/);

    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ ...shared, is_last_owner: true }, { ...shared, family_id: "f3", name: "New family" }] });
    await act(async () => client.invalidateQueries({ queryKey: ["close-account-preview"] }));
    expect(await screen.findByRole("group", { name: "New family" })).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Old family" })).toBeNull();
    // An effect clears the notice after the refreshed choices render.
    await waitFor(() => expect(screen.queryByText(/account closure may already have completed/)).toBeNull());
    expect((screen.getByLabelText("New owner") as HTMLSelectElement).disabled).toBe(false);
    expect((screen.getByLabelText("Your password") as HTMLInputElement).disabled).toBe(false);
    expect((screen.getByRole("button", { name: "Confirm and close account" }) as HTMLButtonElement).disabled).toBe(true);
    await user.selectOptions(screen.getByLabelText("New owner"), "u2");
    await user.click(within(screen.getByRole("group", { name: "Doe family" })).getByRole("radio", { name: "Only my name stays" }));
    await user.click(screen.getByRole("button", { name: "Confirm and close account" }));
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.closeAccount).mock.calls[1]).toEqual(["keep", { password: "", ...proofOf("password123"), totp_code: undefined, shared_families: [{ family_id: "f1", stays: "placeholder", accept_no_owner: false, new_owner_user_id: "u2" }, { family_id: "f3", stays: "everything", accept_no_owner: false }] }]);
  });

  it.each(["last owner", "added family", "removed family", "solely-used family", "owner candidates"])("leaves ambiguous mode when only %s changes in the refreshed preview", async (change) => {
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ ...shared, is_last_owner: change === "owner candidates" }] });
    vi.mocked(api.closeAccount).mockRejectedValue(new Error("Connection lost"));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const user = await openDialog(client);
    await screen.findByText("Doe family");
    if (change === "owner candidates") await user.selectOptions(screen.getByLabelText("New owner"), "u2");
    await clickMode(user, /Leave shared copies in place/);
    await screen.findByText(/account closure may already have completed/);

    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({
      erase: change === "solely-used family" ? [{ family_id: "solo", name: "Personal family", members: 1, records: 0, documents: 0 }] : [],
      shared: change === "removed family" ? [] : change === "added family" ? [shared, { ...shared, family_id: "f2", name: "New family" }]
        : [{ ...shared, is_last_owner: change === "last owner" || change === "owner candidates", candidates: change === "owner candidates" ? [{ user_id: "u3", display_name: "Sam" }] : shared.candidates }],
    });
    await act(async () => client.invalidateQueries({ queryKey: ["close-account-preview"] }));
    await screen.findByText("Your family memberships changed. Review the updated choices and confirm again.");
    expect(screen.queryByText(/account closure may already have completed/)).toBeNull();
    if (change === "last owner") expect((screen.getByLabelText("New owner") as HTMLSelectElement).disabled).toBe(false);
    if (change === "owner candidates") {
      expect((screen.getByLabelText("New owner") as HTMLSelectElement).disabled).toBe(false);
      expect((screen.getByRole("button", { name: /Leave shared copies in place/ }) as HTMLButtonElement).disabled).toBe(true);
      await user.selectOptions(screen.getByLabelText("New owner"), "u3");
      expect((screen.getByRole("button", { name: /Leave shared copies in place/ }) as HTMLButtonElement).disabled).toBe(false);
    }
    if (change !== "removed family") expect((within(screen.getByRole("group", { name: "Doe family" })).getByRole("radio", { name: "Everything stays with the family" }) as HTMLInputElement).disabled).toBe(false);
    expect(api.closeAccount).toHaveBeenCalledTimes(1);
  });

  it.each([[409, "membership_changed"], [422, "new_owner_required"]] as const)("returns to editable confirmation after an ambiguous retry is refused with %s %s", async (status, code) => {
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [shared] });
    vi.mocked(api.closeAccount).mockRejectedValueOnce(new Error("Connection lost"))
      .mockImplementationOnce(async () => {
        vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [{ ...shared, is_last_owner: true }] });
        throw new ApiError(status, code);
      });
    const user = await openDialog();
    await screen.findByText("Doe family");
    await clickMode(user, /Leave shared copies in place/);
    await screen.findByText(/account closure may already have completed/);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    const owner = await screen.findByLabelText("New owner");
    expect(screen.queryByText(/account closure may already have completed/)).toBeNull();
    expect((owner as HTMLSelectElement).disabled).toBe(false);
    expect((screen.getByRole("radio", { name: "Everything stays with the family" }) as HTMLInputElement).disabled).toBe(false);
    await user.selectOptions(owner, "u2");
    expect((screen.getByRole("button", { name: /Leave shared copies in place/ }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("retains the submitted family choices and share mode after an unknown outcome", async () => {
    vi.mocked(api.getCloseAccountPreview).mockResolvedValue({ erase: [], shared: [shared] });
    vi.mocked(api.closeAccount).mockRejectedValueOnce(new Error("Offline"))
      .mockResolvedValueOnce({ closed: true, shared_data: "keep", families_erased: 0, shares_revoked: 0, request_id: "r1" });
    const user = await openDialog();
    await screen.findByText("Doe family");
    await clickMode(user, /Leave shared copies in place/);
    await screen.findByRole("alert");
    await clickMode(user, /Revoke everything I shared/);
    expect(api.closeAccount).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.closeAccount).mock.calls).toEqual([
      ["keep", { password: "", ...proofOf("password123"), totp_code: undefined, shared_families: [{ family_id: "f1", stays: "everything", accept_no_owner: false }] }],
      ["keep", { password: "", ...proofOf("password123"), totp_code: undefined, shared_families: [{ family_id: "f1", stays: "everything", accept_no_owner: false }] }],
    ]);
  });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
describe("actual account closure", () => {
  it("signs out to the login screen with the async closure notice after acceptance", async () => {
    vi.mocked(api.closeAccount).mockResolvedValue({
      closed: true, shared_data: "keep", families_erased: 1, shares_revoked: 0,
      request_id: "close-request",
    });
    const user = await openDialog();
    await clickMode(user, /Leave shared copies in place/);
    expect(await screen.findByText("Your account is closed. Deletion finishes within minutes.")).toBeTruthy();
    expect(screen.getByText("/login?closed=1")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeTruthy();
    expect(logout).toHaveBeenCalledTimes(1);
  });
  it("requires a true receipt and retains the keep choice for retry", async () => {
    const close = vi.spyOn(api, "closeAccount")
      .mockResolvedValueOnce({ closed: false, shared_data: "keep", families_erased: 0, shares_revoked: 0, request_id: "close-request" })
      .mockResolvedValueOnce({ closed: true, shared_data: "keep", families_erased: 0, shares_revoked: 0, request_id: "close-request" });
    const user = await openDialog();
    await clickMode(user, /Leave shared copies in place/);
    await screen.findByRole("alert");
    expect(logout).not.toHaveBeenCalled();
    expect(screen.getByText("Your choice: leave shared copies in place.")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    expect(close.mock.calls).toEqual([["keep", { password: "", ...proofOf("password123"), totp_code: undefined, shared_families: [] }], ["keep", { password: "", ...proofOf("password123"), totp_code: undefined, shared_families: [] }]]);
  });
  it("keeps failure visible and retries revoke without changing payload", async () => {
    const close = vi.spyOn(api, "closeAccount")
      .mockRejectedValueOnce(new Error("Connection lost"))
      .mockResolvedValueOnce({ closed: true, shared_data: "revoke", families_erased: 0, shares_revoked: 2, request_id: "close-request" });
    const user = await openDialog();
    await clickMode(user, /Revoke everything I shared/);
    await screen.findByRole("alert");
    expect(logout).not.toHaveBeenCalled();
    expect(screen.getByText(/account closure may already have completed/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    expect(close.mock.calls).toEqual([["revoke", { password: "", ...proofOf("password123"), totp_code: undefined, shared_families: [] }], ["revoke", { password: "", ...proofOf("password123"), totp_code: undefined, shared_families: [] }]]);
  });
  it("blocks duplicate choices and close controls while pending", async () => {
    let resolve!: (
      receipt: {
        closed: boolean;
        shared_data: "revoke" | "keep";
        families_erased: number;
        shares_revoked: number;
        request_id: string;
      },
    ) => void;
    const close = vi.spyOn(api, "closeAccount").mockImplementation(() => new Promise((done) => { resolve = done; }));
    const user = await openDialog();
    await clickMode(user, /Leave shared copies in place/);
    await clickMode(user, /Revoke everything I shared/);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "Close" }));
    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(close).toHaveBeenCalledTimes(1);
    expect(logout).not.toHaveBeenCalled();
    await act(async () => resolve({ closed: true, shared_data: "keep", families_erased: 0, shares_revoked: 0, request_id: "close-request" }));
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
  });
});

describe("closure credential refusals", () => {
  it.each([
    [400, "password_required", "Enter your password to close your account, even when your family keeps its data."],
    [400, "current password is incorrect", "That password didn't match."],
    [400, "invalid two-factor code", "Invalid code. Try again."],
    [400, "two-factor code is required", "Enter the 6-digit code from your app or a recovery code."],
    [429, "too many attempts", "Too many security checks. Try again later."],
    [409, "reauthentication_required: confirm this action again", "Your sign-in settings changed. Enter your password and code again."],
  ] as const)("keeps %s %s retryable and never signs out", async (status, detail, copy) => {
    vi.mocked(api.closeAccount).mockRejectedValue(new ApiError(status, detail));
    const user = await openDialog();
    await user.type(await screen.findByLabelText("Your password"), "hunter2");
    await clickMode(user, /Leave shared copies in place/);
    await screen.findByText(copy, { selector: "[role=alert] *, [role=alert]" }).catch(() => screen.findAllByText(copy));
    expect(screen.queryByText(/account closure may already have completed/)).toBeNull();
    expect(logout).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeTruthy();
  });
});

it("asks for credentials before shared-only everything-stays closure", async () => {
  const user = await openDialog();
  const password = await screen.findByLabelText("Your password");
  const keep = screen.getByRole("button", { name: /Leave shared copies in place/ });
  expect((keep as HTMLButtonElement).disabled).toBe(true);
  expect(api.closeAccount).not.toHaveBeenCalled();
  await user.type(password, "password123");
  await user.click(keep);
  await waitFor(() => expect(api.closeAccount).toHaveBeenCalledWith("keep", { password: "", ...proofOf("password123"), totp_code: undefined, shared_families: [] }));
});

it.each(["pending", "failed", "enabled"])("blocks closure while factor status is %s or missing its code", async (state) => {
  if (state === "pending") vi.mocked(api.twofaStatus).mockImplementation(() => new Promise(() => {}));
  if (state === "failed") vi.mocked(api.twofaStatus).mockRejectedValue(new Error("offline"));
  if (state === "enabled") vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  const user = await openDialog();
  await user.type(await screen.findByLabelText("Your password"), "password123");
  expect((screen.getByRole("button", { name: /Leave shared copies in place/ }) as HTMLButtonElement).disabled).toBe(true);
  expect(api.closeAccount).not.toHaveBeenCalled();
  if (state === "failed") expect(await screen.findByText("Couldn't check two-factor authentication. Try again.")).toBeTruthy();
});

it("refreshes factor status when enrollment changes after opening closure", async () => {
  vi.mocked(api.twofaStatus).mockResolvedValueOnce({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false }).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  vi.mocked(api.closeAccount).mockRejectedValue(new ApiError(400, "invalid two-factor code"));
  const user = await openDialog();
  await user.type(await screen.findByLabelText("Your password"), "secret");
  await user.click(screen.getByRole("button", { name: /Leave shared copies in place/ }));
  expect(await screen.findByLabelText("Authentication code")).toBeTruthy();
  expect(logout).not.toHaveBeenCalled();
});

it("ignores a late accepted closure after switching the signed-in account", async () => {
  let resolve!: (receipt: Awaited<ReturnType<typeof api.closeAccount>>) => void;
  vi.mocked(api.closeAccount).mockImplementation(() => new Promise(done => { resolve = done; }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const scenario = (id: string) => <QueryClientProvider client={client}><AuthContext.Provider value={{ user: { id }, logout } as unknown as React.ContextType<typeof AuthContext>}><MemoryRouter><AccountActions /></MemoryRouter></AuthContext.Provider></QueryClientProvider>;
  const view = render(scenario("old-login"));
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Close account…" }));
  await user.type(await screen.findByLabelText("Your password"), "secret");
  await user.click(screen.getByRole("button", { name: /Leave shared copies in place/ }));
  await waitFor(() => expect(api.closeAccount).toHaveBeenCalledTimes(1));
  view.rerender(scenario("new-login"));
  await act(async () => resolve({ closed: true, shared_data: "keep", families_erased: 0, shares_revoked: 0, request_id: "old-request" }));
  expect(logout).not.toHaveBeenCalled();
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("allows an unused recovery code and sends the trimmed factor", async () => {
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  const user = await openDialog();
  const factor = await screen.findByLabelText("Authentication code");
  expect(factor.getAttribute("inputmode")).not.toBe("numeric");
  await user.type(screen.getByLabelText("Your password"), "secret");
  await user.type(factor, "  unused-recovery-code  ");
  await user.click(screen.getByRole("button", { name: /Leave shared copies in place/ }));
  await waitFor(() => expect(api.closeAccount).toHaveBeenCalledWith("keep", { password: "", ...proofOf("secret"), totp_code: "unused-recovery-code", shared_families: [] }));
});

// A passkey-only account closes with its passkey as well as the password.
it("after passkey_required, the next close runs the passkey ceremony and sends the assertion", async () => {
  vi.mocked(api.stepUpPasskeyBegin).mockResolvedValue({ handle: "h-close", options: {} } as never);
  vi.mocked(api.closeAccount)
    .mockRejectedValueOnce(new ApiError(400, "Use your passkey to confirm it's you.", { code: "passkey_required", message: "Use your passkey to confirm it's you." }, true))
    .mockResolvedValue({ closed: true, shared_data: "keep", families_erased: 0, shares_revoked: 0, request_id: "r1" });
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })}>
    <AuthContext.Provider value={{ logout, user: { id: "u1", units: [{ id: "fam-1" }] } } as unknown as React.ContextType<typeof AuthContext>}>
      <MemoryRouter initialEntries={["/settings"]}><Routes>
        <Route path="/settings" element={<AccountActions />} />
        <Route path="/login" element={<SignedOutScreen />} />
      </Routes></MemoryRouter>
    </AuthContext.Provider>
  </QueryClientProvider>);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Close account…" }));
  await clickMode(user, /Leave shared copies in place/);
  expect(await screen.findByText("Use your passkey to confirm it's you.")).toBeTruthy();
  await clickMode(user, /Leave shared copies in place/);
  await waitFor(() => expect(api.closeAccount).toHaveBeenCalledTimes(2));
  expect(api.stepUpPasskeyBegin).toHaveBeenCalledWith({ purpose: "reauth", family_id: "fam-1" });
  expect(vi.mocked(api.closeAccount).mock.calls[1][1]).toMatchObject({ password: "", ...proofOf("password123"), passkey_handle: "h-close", passkey_assertion: { id: "cred" } });
});
