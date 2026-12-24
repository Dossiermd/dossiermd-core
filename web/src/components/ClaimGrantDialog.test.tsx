import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import { ClaimGrantDialog } from "./ClaimGrantDialog";
import { proofOf } from "@/test/passwordProof";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));

vi.mock("@/providers/AuthProvider", async () => ({ ...await vi.importActual<typeof import("@/providers/AuthProvider")>("@/providers/AuthProvider"), useAuth: () => ({ user: { id: "issuer" } }) }));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, listMemberships: vi.fn(), twofaStatus: vi.fn(), createClaimGrant: vi.fn(), revokeClaimGrants: vi.fn(), stepUpPasskeyBegin: vi.fn() } };
});
vi.mock("@simplewebauthn/browser", () => ({ startAuthentication: vi.fn(async () => ({ id: "cred" })) }));
const candidate: import("@/lib/types").Membership = { user_id: "claimant", email: "alex@example.test", display_name: "Alex", role: "member", pending_role: null, email_status: "verified", is_self: false, member_id: null };
beforeEach(() => {
  vi.mocked(api.listMemberships).mockReset().mockResolvedValue([
    candidate, { ...candidate, user_id: "issuer" }, { ...candidate, user_id: "viewer", role: "viewer" },
    { ...candidate, user_id: "unchecked", email_status: "unchecked" }, { ...candidate, user_id: "pending", pending_role: "member" },
  ]);
  vi.mocked(api.twofaStatus).mockReset().mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  vi.mocked(api.createClaimGrant).mockReset().mockResolvedValue({ id: "g1", token: "one-use-secret", expires_at: "2026-10-19T00:00:00Z" });
  vi.mocked(api.revokeClaimGrants).mockReset().mockResolvedValue(undefined);
});
afterEach(cleanup);
function dialog(open = true, client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return <QueryClientProvider client={client}><ClaimGrantDialog familyId="f1" memberId="m1" open={open} onOpenChange={vi.fn()} /></QueryClientProvider>;
}
it("selects only another verified write-role login, sends credentials, and keeps the code out of caches", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(dialog(true, client));
  const login = await screen.findByLabelText("Login");
  await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(2));
  fireEvent.change(login, { target: { value: "claimant" } });
  fireEvent.change(screen.getByLabelText("Your password"), { target: { value: "secret" } });
  const submit = screen.getByRole("button", { name: "Create claim code" });
  expect((submit as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(await screen.findByLabelText("Authentication code"), { target: { value: "123456" } });
  fireEvent.click(submit);
  expect(await screen.findByDisplayValue("one-use-secret")).toBeTruthy();
  expect(api.createClaimGrant).toHaveBeenCalledWith("f1", "m1", { claimant_user_id: "claimant", current_password: "", ...proofOf("secret"), totp_code: "123456" }, { stepUp: undefined });
  expect(JSON.stringify(client.getQueryCache().getAll().map(q => q.state.data))).not.toContain("one-use-secret");
  expect(client.getMutationCache().getAll()).toHaveLength(0);
  view.rerender(dialog(false, client));
  view.rerender(dialog(true, client));
  expect(screen.queryByDisplayValue("one-use-secret")).toBeNull();
  expect((screen.getByLabelText("Your password") as HTMLInputElement).value).toBe("");
  fireEvent.click(screen.getByRole("button", { name: "Cancel claim permissions" }));
  fireEvent.click(await screen.findByRole("button", { name: "Cancel permissions" }));
  await screen.findByText("Unused claim codes have been cancelled.");
  expect(api.revokeClaimGrants).toHaveBeenCalledWith("f1", "m1");
});
it.each(["empty", "roster failure", "factor failure", "factor pending"])("cannot mint on %s", async (failure) => {
  if (failure === "empty") vi.mocked(api.listMemberships).mockResolvedValue([]);
  if (failure === "roster failure") vi.mocked(api.listMemberships).mockRejectedValue(new Error("offline"));
  if (failure === "factor failure") vi.mocked(api.twofaStatus).mockRejectedValue(new Error("offline"));
  if (failure === "factor pending") vi.mocked(api.twofaStatus).mockImplementation(() => new Promise(() => {}));
  render(dialog());
  fireEvent.change(await screen.findByLabelText("Your password"), { target: { value: "secret" } });
  expect((screen.getByRole("button", { name: "Create claim code" }) as HTMLButtonElement).disabled).toBe(true);
  expect(api.createClaimGrant).not.toHaveBeenCalled();
  if (failure === "empty") await screen.findByText("There is no other verified login that can claim this person. Invite them to this family and confirm their access first.");
  if (failure === "factor failure") await screen.findByText("Couldn't check two-factor authentication. Try again.");
});
it("maps structured refusals and clears entered credentials on refusal", async () => {
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.mocked(api.createClaimGrant).mockRejectedValue(new ApiError(409, "raw server message", { code: "person_has_login" }));
  render(dialog());
  await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(2));
  fireEvent.change(screen.getByLabelText("Login"), { target: { value: "claimant" } });
  fireEvent.change(screen.getByLabelText("Your password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Create claim code" }));
  await screen.findByText("That person is already linked to another login.");
  expect(screen.queryByText("raw server message")).toBeNull();
  expect((screen.getByLabelText("Your password") as HTMLInputElement).value).toBe("");
});

it("publishes the one-time result under React StrictMode", async () => {
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  const { StrictMode } = await import("react");
  render(<StrictMode>{dialog()}</StrictMode>);
  await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(2));
  fireEvent.change(screen.getByLabelText("Login"), { target: { value: "claimant" } });
  fireEvent.change(screen.getByLabelText("Your password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Create claim code" }));
  expect(await screen.findByDisplayValue("one-use-secret")).toBeTruthy();
});

it("rechecks factor enrollment after a known credential refusal", async () => {
  vi.mocked(api.twofaStatus).mockResolvedValueOnce({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false }).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  vi.mocked(api.createClaimGrant).mockRejectedValue(new ApiError(400, "invalid two-factor code"));
  render(dialog());
  await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(2));
  fireEvent.change(screen.getByLabelText("Login"), { target: { value: "claimant" } });
  fireEvent.change(screen.getByLabelText("Your password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Create claim code" }));
  expect(await screen.findByLabelText("Authentication code")).toBeTruthy();
  expect((screen.getByRole("button", { name: "Create claim code" }) as HTMLButtonElement).disabled).toBe(true);
});

it.each([429, 503])("retains entered credentials on admission refusal %s", async status => {
  vi.mocked(api.createClaimGrant).mockRejectedValue(new ApiError(status, "Try again shortly"));
  render(dialog());
  await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(2));
  fireEvent.change(screen.getByLabelText("Login"), { target: { value: "claimant" } });
  fireEvent.change(screen.getByLabelText("Your password"), { target: { value: "secret" } });
  fireEvent.change(await screen.findByLabelText("Authentication code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByRole("button", { name: "Create claim code" }));
  await waitFor(() => expect(api.createClaimGrant).toHaveBeenCalledTimes(1));
  expect(screen.getByLabelText("Your password")).toHaveProperty("value", "secret");
  expect(screen.getByLabelText("Authentication code")).toHaveProperty("value", "123456");
});

// A passkey-only issuer mints with the passkey as well as the password.
it("after passkey_required, the next mint runs the passkey ceremony and sends the assertion", async () => {
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.mocked(api.stepUpPasskeyBegin).mockResolvedValue({ handle: "h-claim", options: {} } as never);
  vi.mocked(api.createClaimGrant).mockRejectedValueOnce(new ApiError(400, "Use your passkey to confirm it's you.", { code: "passkey_required", message: "Use your passkey to confirm it's you." }, true));
  render(dialog());
  const login = await screen.findByLabelText("Login");
  await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(2));
  fireEvent.change(login, { target: { value: "claimant" } });
  fireEvent.change(screen.getByLabelText("Your password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Create claim code" }));
  expect(await screen.findByText("Use your passkey to confirm it's you.")).toBeTruthy();
  // The typed password survives the refusal (as on Android/iOS): the next Create adds the passkey.
  expect(screen.getByLabelText("Your password")).toHaveProperty("value", "secret");
  fireEvent.click(screen.getByRole("button", { name: "Create claim code" }));
  expect(await screen.findByDisplayValue("one-use-secret")).toBeTruthy();
  expect(api.stepUpPasskeyBegin).toHaveBeenCalledWith({ purpose: "reauth", family_id: "f1" });
  expect(vi.mocked(api.createClaimGrant).mock.calls[1][2]).toMatchObject({ current_password: "", ...proofOf("secret"), passkey_handle: "h-claim", passkey_assertion: { id: "cred" } });
});

// A ceremony that cannot begin sent nothing, says so definitely and keeps the password.
it("a passkey ceremony that cannot begin is a definite refusal and sends nothing", async () => {
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.mocked(api.stepUpPasskeyBegin).mockRejectedValue(new ApiError(503, "busy", undefined, true));
  vi.mocked(api.createClaimGrant).mockRejectedValueOnce(new ApiError(400, "Use your passkey to confirm it's you.", { code: "passkey_required", message: "Use your passkey to confirm it's you." }, true));
  render(dialog());
  await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(2));
  fireEvent.change(screen.getByLabelText("Login"), { target: { value: "claimant" } });
  fireEvent.change(screen.getByLabelText("Your password"), { target: { value: "secret" } });
  fireEvent.click(screen.getByRole("button", { name: "Create claim code" }));
  await screen.findByText("Use your passkey to confirm it's you.");
  fireEvent.click(screen.getByRole("button", { name: "Create claim code" }));
  expect(await screen.findByText("Could not confirm it's you. Try again.")).toBeTruthy();
  expect(api.createClaimGrant).toHaveBeenCalledTimes(1);
  expect(screen.getByLabelText("Your password")).toHaveProperty("value", "secret");
});
