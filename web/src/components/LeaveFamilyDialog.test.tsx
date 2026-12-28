import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import axe from "axe-core";
import { api, ApiError } from "@/lib/api";
import { ERASURE_COPY, noOwnerWarning } from "@/lib/erasure";
import { LeaveFamilyDialog } from "./LeaveFamilyDialog";
import { LeaveFamilyResultProvider } from "@/providers/LeaveFamilyResultProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { startAuthentication } from "@simplewebauthn/browser";
import { proofOf } from "@/test/passwordProof";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));

const refreshUser = vi.fn();
const setActiveUnitId = vi.fn();
vi.mock("@/providers/AuthProvider", async () => ({ ...await vi.importActual<typeof import("@/providers/AuthProvider")>("@/providers/AuthProvider"), useAuth: () => ({ refreshUser }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ setActiveUnitId }) }));
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, leaveFamily: vi.fn(), twofaStatus: vi.fn(), getErasureRequest: vi.fn(), stepUpPasskeyBegin: vi.fn() } };
});
vi.mock("@simplewebauthn/browser", () => ({ startAuthentication: vi.fn() }));

const labels = [
  "Everything stays with the family",
  "Only my name stays",
  "My name and hereditary conditions stay",
  "Nothing stays — remove me completely",
];
let client: QueryClient;
async function openDialog(isLastOwner = false, leftWithoutOwner = false) {
  render(<QueryClientProvider client={client}>
    <LeaveFamilyResultProvider>
      <LeaveFamilyDialog familyId="f1" familyName="Doe family" isLastOwner={isLastOwner} leftWithoutOwner={leftWithoutOwner}
        candidates={[{ user_id: "u2", display_name: "Robin" }]} />
    </LeaveFamilyResultProvider>
  </QueryClientProvider>);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Leave family…" }));
  return user;
}
beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  vi.clearAllMocks();
  refreshUser.mockResolvedValue(undefined);
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  vi.mocked(api.leaveFamily).mockResolvedValue({ request_id: "r1" });
  vi.mocked(api.getErasureRequest).mockResolvedValue({
    id: "r1", scope: "person", status: "accepted", accepted_at: "2026-10-04T12:00:00Z", completed_at: null,
  });
});
afterEach(() => { cleanup(); client.clear(); });

describe("LeaveFamilyDialog", () => {
  it.each([
    ["current password is incorrect", "That password didn't match."],
    ["two-factor code is required", "Enter the 6-digit code from your app or a recovery code."],
    ["invalid two-factor code", "Invalid code. Try again."],
  ])("keeps reauth 400 (%s) inline without adopting a leave", async (detail, message) => {
    vi.mocked(api.leaveFamily).mockRejectedValueOnce(new ApiError(400, detail));
    const user = await openDialog();
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", message);
    expect(screen.getByRole("dialog", { name: "Leave Doe family?" })).toBeTruthy();
    expect((screen.getByLabelText("Your password") as HTMLInputElement).value).toBe("password123");
    expect(refreshUser).not.toHaveBeenCalled();
    expect(setActiveUnitId).not.toHaveBeenCalled();
  });

  it.each(["Escape", "outside", "X"])("keeps an unacknowledged recovery phrase after %s", async (action) => {
    vi.mocked(api.leaveFamily).mockResolvedValue({ request_id: null, copy_family_id: "f2", recovery_code: "quasar nimbus falcon" });
    const user = await openDialog();
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await screen.findByText("quasar");
    if (action === "Escape") await user.keyboard("{Escape}");
    else if (action === "outside") {
      // Radix installs its outside listener on the next tick and defers dismissal until click.
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
      await act(async () => {
        fireEvent.pointerDown(document.body, { button: 0, pointerType: "mouse" });
        fireEvent.click(document.body);
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    }
    else await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByText("quasar")).toBeTruthy();
    expect(refreshUser).not.toHaveBeenCalled();
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(setActiveUnitId).toHaveBeenCalledWith("f2"));
  });

  it("adopts a reprovisioned family through the accepted leave result", async () => {
    vi.mocked(api.leaveFamily).mockResolvedValue({ request_id: null, new_family_id: "personal-new" });
    const user = await openDialog();
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await screen.findByText("You have left Doe family.");
    await user.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(setActiveUnitId).toHaveBeenCalledWith("personal-new"));
  });

  it("renders the four exact choices, a named dialog and a labelled password, with accessible controls", async () => {
    await openDialog();
    for (const label of labels) expect(screen.getByRole("radio", { name: label })).toBeTruthy();
    expect(screen.getByRole("dialog", { name: "Leave Doe family?" })).toBeTruthy();
    expect(screen.getByLabelText("Your password")).toBeTruthy();
    expect(screen.queryByLabelText("New owner")).toBeNull();
    expect((await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } })).violations).toEqual([]);
  });

  it("requires a successor only for the last owner and sends every leave choice", async () => {
    vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
    const user = await openDialog(true);
    await user.click(screen.getByRole("radio", { name: labels[3] }));
    await user.click(screen.getByRole("switch", { name: "Take a copy into a new personal family" }));
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.type(await screen.findByLabelText("Authentication code"), "123456");
    expect((screen.getByRole("button", { name: "Leave family" }) as HTMLButtonElement).disabled).toBe(true);
    await user.selectOptions(screen.getByLabelText("New owner"), "u2");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await waitFor(() => expect(api.leaveFamily).toHaveBeenCalledWith("f1", {
      stays: "nothing", take_copy: true, accept_no_owner: false, new_owner_user_id: "u2", password: "", ...proofOf("password123"), totp_code: "123456",
    }));
  });

  it("warns before leaving a family without an owner, and says so to the server", async () => {
    const user = await openDialog(false, true);
    expect(screen.getByText(noOwnerWarning("Doe family"))).toBeTruthy();
    expect(screen.queryByLabelText("New owner")).toBeNull();
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await waitFor(() => expect(api.leaveFamily).toHaveBeenCalledWith("f1", expect.objectContaining({ accept_no_owner: true })));
  });

  it("shows the warning when the server finds the last possible owner gone, and accepts only on the next press", async () => {
    vi.mocked(api.leaveFamily).mockRejectedValueOnce(new ApiError(409, "no_owner_left"));
    const user = await openDialog();
    expect(screen.queryByText(noOwnerWarning("Doe family"))).toBeNull();
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    expect(await screen.findByText(noOwnerWarning("Doe family"))).toBeTruthy();
    expect(screen.getByText(ERASURE_COPY.noOwnerLeft)).toBeTruthy();
    expect(vi.mocked(api.leaveFamily).mock.calls[0][1].accept_no_owner).toBe(false);
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await screen.findByText("You have left Doe family.");
    expect(vi.mocked(api.leaveFamily).mock.calls[1][1].accept_no_owner).toBe(true);
  });

  it("shows a copied family's recovery phrase once alongside pending status, then refreshes on dismissal", async () => {
    vi.mocked(api.leaveFamily).mockResolvedValue({ request_id: "r1", copy_family_id: "f2", recovery_code: "quasar nimbus falcon" });
    const user = await openDialog();
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    expect(await screen.findByText("quasar")).toBeTruthy();
    expect(screen.getByText("Deleting…")).toBeTruthy();
    expect(screen.queryByText("Deleted")).toBeNull();
    expect(refreshUser).not.toHaveBeenCalled();
    expect(client.getQueryCache().getAll().some((q) => JSON.stringify(q.state.data)?.includes("quasar"))).toBe(false);
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(refreshUser).toHaveBeenCalledTimes(1));
    expect(setActiveUnitId).toHaveBeenCalledWith("f2");
    await user.click(screen.getByRole("button", { name: "Leave family…" }));
    expect(screen.queryByText("quasar")).toBeNull();
    expect((screen.getByLabelText("Your password") as HTMLInputElement).value).toBe("");
  });

  it("accepts a no-person departure with no erasure request and does not poll a null id", async () => {
    vi.mocked(api.leaveFamily).mockResolvedValue({ request_id: null });
    const user = await openDialog();
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    expect(await screen.findByText("You have left Doe family.")).toBeTruthy();
    expect(screen.queryByText("Deleting…")).toBeNull();
    expect(api.getErasureRequest).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(refreshUser).toHaveBeenCalledTimes(1));
  });

  // A passkey-only account proves leave with its passkey too.
  it("runs the passkey ceremony after passkey_required and sends the assertion with the password", async () => {
    vi.mocked(api.leaveFamily).mockRejectedValueOnce(new ApiError(400, "", { code: "passkey_required", message: "Use your passkey to confirm it's you." }));
    vi.mocked(api.stepUpPasskeyBegin).mockResolvedValue({ handle: "h1", options: { challenge: "c" } } as never);
    vi.mocked(startAuthentication).mockResolvedValue({ id: "cred" } as never);
    const user = await openDialog();
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Use your passkey to confirm it's you.");
    expect(screen.getByText("You'll also confirm with your passkey.")).toBeTruthy();
    expect(api.stepUpPasskeyBegin).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await screen.findByText("You have left Doe family.");
    expect(api.stepUpPasskeyBegin).toHaveBeenCalledWith({ purpose: "reauth", family_id: "f1" });
    expect(vi.mocked(api.leaveFamily).mock.calls[1][1]).toMatchObject({ password: "", ...proofOf("password123"), passkey_handle: "h1", passkey_assertion: { id: "cred" } });
  });

  it("asks for the passkey up front on an account with a passkey and no authenticator app", async () => {
    vi.mocked(api.stepUpPasskeyBegin).mockResolvedValue({ handle: "h2", options: {} } as never);
    vi.mocked(startAuthentication).mockRejectedValueOnce(Object.assign(new Error("cancelled"), { name: "NotAllowedError" }));
    render(<AuthContext.Provider value={{ user: { mfa_enrolled: true, is_demo: false, units: [] } } as never}>
      <QueryClientProvider client={client}><LeaveFamilyResultProvider>
        <LeaveFamilyDialog familyId="f1" familyName="Doe family" isLastOwner={false} />
      </LeaveFamilyResultProvider></QueryClientProvider>
    </AuthContext.Provider>);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Leave family…" }));
    expect(await screen.findByText("You'll also confirm with your passkey.")).toBeTruthy();
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Passkey check was cancelled. Try again.");
    expect(api.leaveFamily).not.toHaveBeenCalled();
  });

  it("explains nothing_to_copy inline and lets an unclaimed login retry without a copy", async () => {
    vi.mocked(api.leaveFamily).mockRejectedValueOnce(new ApiError(422, "nothing_to_copy"))
      .mockResolvedValueOnce({ request_id: null });
    const user = await openDialog();
    await user.click(screen.getByRole("switch", { name: "Take a copy into a new personal family" }));
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    expect(await screen.findByRole("alert")).toHaveProperty("textContent", "You don't have a person record in this family to copy. Turn off the copy option to leave.");
    await user.click(screen.getByRole("switch", { name: "Take a copy into a new personal family" }));
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await screen.findByText("You have left Doe family.");
    expect(vi.mocked(api.leaveFamily).mock.calls[1][1].take_copy).toBe(false);
  });

  it("keeps the accepted result accessible until completion", async () => {
    const user = await openDialog();
    await user.click(screen.getByRole("radio", { name: labels[3] }));
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await screen.findByText("Deleting…");
    expect(screen.getByText(/Your data is being deleted/)).toBeTruthy();
    expect((await axe.run(document.body, { rules: { "color-contrast": { enabled: false } } })).violations).toEqual([]);
    await act(async () => client.setQueryData(["erasure-request", "r1"], {
      id: "r1", scope: "person", status: "completed", accepted_at: "2026-10-04T12:00:00Z", completed_at: "2026-10-04T12:00:03Z",
    }));
    expect(await screen.findByText("Deleted")).toBeTruthy();
    expect(screen.getByText(/Your data has been deleted/)).toBeTruthy();
  });

  it("blocks duplicate submission and dismissal while leave is pending", async () => {
    vi.mocked(api.leaveFamily).mockImplementation(() => new Promise(() => {}));
    const user = await openDialog();
    await user.type(screen.getByLabelText("Your password"), "password123");
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await user.click(screen.getByRole("button", { name: "Leave family" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(api.leaveFamily).toHaveBeenCalledTimes(1);
  });
});


it.each([
  ["current password is incorrect", "That password didn't match."],
  ["invalid two-factor code", "Invalid code. Try again."],
])("shows a retryable 400 credential refusal: %s", async (detail, copy) => {
  vi.mocked(api.leaveFamily).mockRejectedValueOnce(new ApiError(400, detail));
  const user = await openDialog();
  await user.type(screen.getByLabelText("Your password"), "wrong");
  await user.click(screen.getByRole("button", { name: /^Leave family$/ }));
  await screen.findByText(copy);
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect(refreshUser).not.toHaveBeenCalled();
});
