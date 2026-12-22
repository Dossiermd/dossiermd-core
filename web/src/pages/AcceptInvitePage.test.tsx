import { establishSession as saveTokens } from "@/lib/browserSession.apiTestSupport";
import { access as browserAccess } from "@/lib/browserSession.fixtures";
import { vi } from "vitest";

// The shared setup Proxy-mocks every mutation-named api method ("register…", "accept…"), so
// vi.spyOn can't reach them — spy on the real module instead.
vi.unmock("@/lib/api");

import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it } from "vitest";
import { api, ApiError, NetworkError, clearTokens } from "@/lib/api";
import { PERSON_RESERVED_COPY } from "@/lib/invites";
import type { InvitationLookup, Me } from "@/lib/types";
import { AuthContext } from "@/providers/AuthProvider";
import { AcceptInvitePage } from "./AcceptInvitePage";
import { dropCapability, landOn, TEST_HANDLE } from "@/test/capability";
import { passwordEraServer, passwordNeverSentServer } from "@/test/accountMode";
import { accountPolicy } from "@/components/AccountAcceptanceFields.fixtures";
import vectors from "../../../tests/fixtures/password_policy_errors.json";

// A fixed country so the create/graduate submit is enabled whatever the test machine's locale.
vi.mock("@/lib/countryGuess", () => ({ guessCountryCode: () => "GB" }));

const join: InvitationLookup = {
  valid: true,
  email: "sam@example.com",
  family_name: "Doe family",
  family_id: "invited-family",
  invited_name: "Sam Doe",
  kind: "join",
};

const graduation: InvitationLookup = {
  valid: true,
  email: "robin@example.com",
  family_name: "Doe family",
  invited_name: "Robin Doe",
  kind: "graduation",
};

function mount(lookup: InvitationLookup, policyRequest = Promise.resolve(accountPolicy), lookupError?: Error, entry = "/accept-invite#token=t", initialUser: Me | null = null, newMode = false) {
  // The password-era ceremony is what a server that is not in the new mode runs; the page reads
  // the mode before it sends a credential. The new mode is covered at the end of this file.
  if (newMode) passwordNeverSentServer(); else passwordEraServer();
  vi.spyOn(api, "accountPolicy").mockReturnValue(policyRequest);
  vi.spyOn(api, "lookupInvitation").mockResolvedValue(lookup);
  if (lookupError) vi.mocked(api.lookupInvitation).mockRejectedValueOnce(lookupError);
  vi.spyOn(api, "me").mockResolvedValue({ email: lookup.email, email_status: "unverified", units: [{ role: "viewer", pending_role: lookup.role }] } as never);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const { cleanPath } = landOn(entry); // capture + clear, then the one open
  const auth = {
    user: null,
    loading: false,
    login: vi.fn().mockResolvedValue(undefined),
    refreshUser: vi.fn().mockResolvedValue(undefined),
    completeTwofa: vi.fn().mockResolvedValue(undefined),
    completePasskeyFactor: vi.fn().mockResolvedValue(undefined),
    logout: vi.fn(),
    endSession: vi.fn(),
  };
  auth.login.mockImplementation(async () => { await auth.refreshUser(); });
  auth.completeTwofa.mockImplementation(async () => { await auth.refreshUser(); });
  function App() {
    const [user, setUser] = useState<Me | null>(initialUser);
    const [sessionUnverified, setSessionUnverified] = useState(false);
    auth.refreshUser.mockImplementation(async () => {
      try {
        setUser(await api.me());
        setSessionUnverified(false);
      } catch {
        setSessionUnverified(true);
      }
    });
    auth.endSession.mockImplementation(() => {
      setUser(null);
      setSessionUnverified(false);
    });
    return (
      <AuthContext.Provider value={{ ...auth, user, sessionUnverified } as never}>
        <MemoryRouter initialEntries={[cleanPath]}>
          <Routes>
            <Route path="/accept-invite" element={<AcceptInvitePage />} />
            <Route path="/" element={<p>Family records</p>} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    );
  }
  render(
    <QueryClientProvider client={qc}><App /></QueryClientProvider>,
  );
  return { ...auth, qc };
}

async function acceptAccountPolicy() {
  for (const statement of [accountPolicy.age_statement, accountPolicy.terms_statement, accountPolicy.health_consent_statement]) {
    await userEvent.click(await screen.findByRole("checkbox", { name: statement }));
  }
}

it("a password on a passkey account runs the assertion, then carries on to the invitation", async () => {
  const auth = mount(join, Promise.resolve(accountPolicy));
  auth.login.mockResolvedValue({ passkey: "factor-challenge" } as never);
  const completePasskeyFactor = auth.completePasskeyFactor;
  completePasskeyFactor.mockRejectedValueOnce(new DOMException("cancel", "NotAllowedError"));
  const start = vi.spyOn(api, "startInvitationAccept").mockResolvedValue({ challenge_id: "c1" } as never);
  await screen.findByLabelText("Email");
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect(await screen.findByText("Passkey check was cancelled. Try again.")).toBeTruthy();
  expect(start).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Use a passkey" }));
  await waitFor(() => expect(start).toHaveBeenCalled());
  expect(completePasskeyFactor).toHaveBeenCalledTimes(2);
  expect(completePasskeyFactor).toHaveBeenCalledWith("factor-challenge");
});

it.each(["create", "graduate", "login", "factor", "accept"])("holds the denied invitation %s action", async (action) => {
  const data = action === "graduate" ? graduation : join;
  const existing = action === "accept";
  const auth = mount(data, Promise.resolve(accountPolicy), undefined, undefined,
    existing ? { email: data.email, units: [] } as never : null);
  const error = new ApiError(429, "raw limit");
  let denied;
  if (action === "create") denied = vi.spyOn(api, "registerAndAccept").mockRejectedValue(error);
  else if (action === "graduate") denied = vi.spyOn(api, "registerAndGraduate").mockRejectedValue(error);
  else if (action === "login") denied = auth.login.mockRejectedValue(error);
  else if (action === "factor") {
    auth.login.mockResolvedValue("challenge" as never);
    denied = auth.completeTwofa.mockRejectedValue(error);
  } else denied = vi.spyOn(api, "startInvitationAccept").mockRejectedValue(error);
  await screen.findByLabelText("Email");
  if (action === "login" || action === "factor") await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
  if (!existing) fireEvent.change(screen.getByLabelText("Password"), { target: { value: "long current password" } });
  if (action === "create" || action === "graduate") await acceptAccountPolicy();
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  if (action === "factor") {
    fireEvent.change(await screen.findByLabelText("Authentication code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Verify" }));
  }
  expect(await screen.findByText("Too many attempts. Try again in 1 minute.")).toBeTruthy();
  expect(screen.getByRole("button", { name: action === "factor" ? "Verify" : "Continue" })).toHaveProperty("disabled", true);
  expect(denied).toHaveBeenCalledTimes(1);
  if (action !== "factor" && !existing) expect(screen.getByLabelText("Password")).toHaveProperty("value", "long current password");
});

afterEach(async () => {
  cleanup();
  onlineManager.setOnline(true);
  clearTokens();
  await new Promise((resolve) => setTimeout(resolve, 0)); // let the session boundary settle
  dropCapability();
  vi.restoreAllMocks();
});

const sent = { status: "verification_sent" as const, challenge_id: "11111111-1111-4111-8111-111111111111" };
const accepted = { kind: "accepted", ...browserAccess(1, "access") } as const;
const graduated = { ...accepted, kind: "graduated" as const, recovery_code: "one time recovery phrase", recovery_message: "Save your recovery phrase" };
const UNAVAILABLE = "This invitation is no longer available. Ask the person who invited you for a new link.";
const LOST = "Your account may have been created. Sign in to check, then create a new recovery phrase in Settings → Open security settings → Recovery phrase → Reissue recovery phrase.";

beforeEach(() => { localStorage.clear(); });

async function startCreate(graduate = false) {
  fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "recipient chooses this password" } });
  await acceptAccountPolicy();
  await userEvent.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByLabelText("6-digit code");
  expect(graduate ? api.registerAndGraduate : api.registerAndAccept).toHaveBeenCalledTimes(1);
}
async function confirmCode() {
  fireEvent.change(await screen.findByLabelText("6-digit code"), { target: { value: "123 456" } });
  await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
}
async function signIn() {
  await userEvent.click(await screen.findByRole("button", { name: "Sign in" }));
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "existing password" } });
  await userEvent.click(screen.getByRole("button", { name: "Continue" }));
}

it.each([join, graduation])("retains the $kind invitation on an inline password refusal at start", async (lookup) => {
  const method = lookup.kind === "graduation" ? "registerAndGraduate" : "registerAndAccept";
  const message = vectors.cases[0].expected!.message;
  const call = vi.spyOn(api, method).mockRejectedValue(new ApiError(422, message, { code: "password_contains_context", field: "password" }, true));
  const verify = vi.spyOn(api, "verifyInvitation");
  mount(lookup);
  const password = await screen.findByLabelText("Password");
  expect(document.getElementById(password.getAttribute("aria-describedby") ?? "")?.textContent).toBe(vectors.hint);
  expect(password.hasAttribute("minLength")).toBe(false);
  fireEvent.change(password, { target: { value: "short" } });
  await acceptAccountPolicy();
  const submit = screen.getByRole("button", { name: "Continue" });
  await userEvent.click(submit);
  expect((await screen.findByRole("alert")).textContent).toBe(message);
  expect(document.activeElement).toBe(password);
  expect(document.getElementById(password.getAttribute("aria-describedby") ?? "")?.textContent).toBe(message);
  expect(password).toHaveProperty("value", "short");
  expect(screen.getByLabelText("Name")).toHaveProperty("value", lookup.invited_name);
  expect(screen.getByLabelText("Country")).toHaveProperty("value", "United Kingdom");
  for (const checkbox of screen.getAllByRole("checkbox")) expect(checkbox).toHaveProperty("checked", true);
  await userEvent.click(submit);
  expect(call).toHaveBeenCalledTimes(2);
  expect(call).toHaveBeenLastCalledWith(TEST_HANDLE, expect.objectContaining({ password: "short", country: "GB" }));
  expect(call.mock.calls[1][1]).not.toHaveProperty("token");
  expect(verify).not.toHaveBeenCalled();
  expect(localStorage.getItem("mm-tokens")).toBeNull();
});

it("keeps existing-account invite login free of new-password guidance", async () => {
  mount(join);
  await userEvent.click(await screen.findByRole("button", { name: "Sign in" }));
  const password = screen.getByLabelText("Password");
  expect(password.getAttribute("autocomplete")).toBe("current-password");
  expect(password.hasAttribute("minLength")).toBe(false);
  expect(screen.queryByText(vectors.hint)).toBeNull();
});

it.each([join, graduation].map(lookup => ({ lookup, link: false })))(
  "returns $lookup.kind proof (link=$link) to the password field after a policy refusal", async ({ lookup, link }) => {
    const method = lookup.kind === "graduation" ? "registerAndGraduate" : "registerAndAccept";
    const start = vi.spyOn(api, method).mockResolvedValue(sent);
    const message = vectors.cases[0].expected!.message;
    const verify = vi.spyOn(api, "verifyInvitation").mockRejectedValue(new ApiError(422, message, { code: "password_too_common", field: "password" }, true));
    mount(lookup, undefined, undefined, link ? `/accept-invite#token=mailed-proof&challenge_id=${sent.challenge_id}` : undefined);
    if (link) {
      fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "recipient chooses this password" } });
      await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
    } else {
      await startCreate(lookup.kind === "graduation");
      await confirmCode();
    }
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    const password = screen.getByLabelText("Password");
    expect(document.activeElement).toBe(password);
    expect(password).toHaveProperty("value", "recipient chooses this password");
    expect(screen.queryByLabelText("6-digit code")).toBeNull();
    await screen.findByText("Choose a different password, then start again to get a new code.");
    expect(localStorage.getItem("mm-tokens")).toBeNull();
    fireEvent.change(password, { target: { value: "independent replacement phrase" } });
    for (const checkbox of screen.getAllByRole("checkbox")) {
      if (!(checkbox as HTMLInputElement).checked) await userEvent.click(checkbox);
    }
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByLabelText("6-digit code");
    expect(start).toHaveBeenLastCalledWith(TEST_HANDLE, expect.objectContaining({ password: "independent replacement phrase" }));
    expect(verify).toHaveBeenCalledTimes(1);
  },
);

it.each([join, graduation])("keeps a $kind proof link's policy refusal in place: no restart, no Start again", async (lookup) => {
  // A proof link carries no offer, so a refused ceremony password cannot start a new one.
  const restart = vi.spyOn(api, lookup.kind === "graduation" ? "registerAndGraduate" : "registerAndAccept");
  const message = vectors.cases[0].expected!.message;
  const verify = vi.spyOn(api, "verifyInvitation").mockRejectedValue(new ApiError(422, message, { code: "password_too_common", field: "password" }, true));
  mount(lookup, undefined, undefined, `/accept-invite#token=mailed-proof&challenge_id=${sent.challenge_id}`);
  fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "recipient chooses this password" } });
  await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
  expect((await screen.findByRole("alert")).textContent).toBe(message);
  expect(verify).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, { challenge_id: sent.challenge_id, password: "recipient chooses this password" });
  expect(restart).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Start again" })).toBeNull();
  expect(screen.getByText("To start again, open the invitation email again.")).toBeTruthy();
  expect(screen.queryByLabelText("6-digit code")).toBeNull();
});

it.each([join, graduation])("returns $kind resend policy refusals to the retained password editor", async (lookup) => {
  const method = lookup.kind === "graduation" ? "registerAndGraduate" : "registerAndAccept";
  const message = vectors.cases[0].expected!.message;
  const start = vi.spyOn(api, method).mockResolvedValueOnce(sent)
    .mockRejectedValue(new ApiError(422, message, { code: "password_contains_context", field: "password" }, true));
  mount(lookup);
  await startCreate(lookup.kind === "graduation");
  await userEvent.click(screen.getByRole("button", { name: "Didn't get it? Resend" }));
  expect((await screen.findByRole("alert")).textContent).toBe(message);
  expect(screen.getByLabelText("Password")).toHaveProperty("value", "recipient chooses this password");
  expect(document.activeElement).toBe(screen.getByLabelText("Password"));
  expect(screen.queryByLabelText("6-digit code")).toBeNull();
  expect(screen.getByText("Choose a different password, then start again to get a new code.")).toBeTruthy();
  expect(start).toHaveBeenCalledTimes(2);
  expect(localStorage.getItem("mm-tokens")).toBeNull();
});

it("shows the code step before it saves a session or reveals a phrase", async () => {
  vi.spyOn(api, "registerAndGraduate").mockResolvedValue(sent);
  const verify = vi.spyOn(api, "verifyInvitation").mockResolvedValue(graduated);
  mount(graduation);
  await startCreate(true);
  expect(verify).not.toHaveBeenCalled();
  expect(localStorage.getItem("mm-tokens")).toBeNull();
  expect(screen.queryByText("Save your recovery phrase")).toBeNull();
  await confirmCode();
  await screen.findByText("Save your recovery phrase");
  expect(verify).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, { challenge_id: sent.challenge_id, password: "recipient chooses this password", code: "123456" });
  expect(screen.getByText("recovery", { selector: "li span.font-medium" })).toBeTruthy();
  expect(localStorage.getItem("mm-tokens") ?? "").not.toContain("recipient");
  expect(localStorage.getItem("mm-tokens") ?? "").not.toContain("recovery phrase");
});

it("creates a join only after proof and uses the membership's actual pending role", async () => {
  vi.spyOn(api, "registerAndAccept").mockResolvedValue(sent);
  vi.spyOn(api, "verifyInvitation").mockResolvedValue(accepted);
  mount({ ...join, role: "owner" });
  vi.mocked(api.me).mockResolvedValue({ email: join.email, email_status: "verified", units: [{ id: join.family_id, role: "viewer", pending_role: "admin" }] } as never);
  await startCreate();
  await confirmCode();
  await screen.findByText("Invited as Admin");
  expect(screen.getByText("An owner must confirm your role. Until then, you can view this family's records but cannot change anything.")).toBeTruthy();
});

it.each(["member", "owner"])("preserves the completed join if profile read fails (%s)", async (role) => {
  vi.spyOn(api, "registerAndAccept").mockResolvedValue(sent);
  vi.spyOn(api, "verifyInvitation").mockResolvedValue(accepted);
  mount({ ...join, role } as InvitationLookup);
  vi.mocked(api.me).mockRejectedValue(new NetworkError());
  await startCreate(); await confirmCode();
  await screen.findByText(role === "owner" ? "Role waiting for confirmation" : "Family records");
  expect(api.verifyInvitation).toHaveBeenCalledTimes(1);
});

it("requires a password and an explicit click for a cross-device fragment; GET never verifies", async () => {
  const verify = vi.spyOn(api, "verifyInvitation").mockResolvedValue(graduated);
  mount(graduation, undefined, undefined, `/accept-invite#token=mailed-proof&challenge_id=${sent.challenge_id}`);
  expect(await screen.findByText("Enter the password you chose when you started this invitation.")).toBeTruthy();
  expect(verify).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Confirm and continue" })).toHaveProperty("disabled", true);
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "original password" } });
  await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
  await screen.findByText("Save your recovery phrase");
  // The proof link opened as a proof handle: no raw offer or proof in the body.
  expect(verify).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, { challenge_id: sent.challenge_id, password: "original password" });
});

it.each([
  "/accept-invite?token=o-sentinel",
  "/accept-invite#invite_token=o-sentinel",
  "/accept-invite#invite_token=o-sentinel&challenge_id=11111111-1111-4111-8111-111111111111&proof_token=p-sentinel&mode=create",
  "/accept-invite#token=o-sentinel&challenge_id=11111111-1111-4111-8111-111111111111&proof_token=p-sentinel",
])("refuses the retired invitation link %s without opening or previewing it", async (entry) => {
  const start = vi.spyOn(api, "registerAndAccept");
  const verify = vi.spyOn(api, "verifyInvitation");
  mount(join, undefined, undefined, entry);
  expect(await screen.findByText("This link format has expired. Ask for a new link.")).toBeTruthy();
  expect(screen.getByText("Ask the person who sent it to send you a new link.")).toBeTruthy();
  expect(api.lookupInvitation).not.toHaveBeenCalled();
  expect(start).not.toHaveBeenCalled();
  expect(verify).not.toHaveBeenCalled();
  expect(document.body.innerHTML).not.toMatch(/sentinel/);
  expect(localStorage.getItem("mm-tokens")).toBeNull();
});

it("lets an already-signed-in account explicitly confirm a mailed existing-account proof", async () => {
  const verify = vi.spyOn(api, "verifyInvitation");
  const accept = vi.spyOn(api, "acceptInvitation").mockResolvedValue({ role: "member" } as never);
  mount(join, undefined, undefined, `/accept-invite#token=mailed-proof&challenge_id=${sent.challenge_id}`, { email: join.email, units: [] } as never);
  await screen.findByText("Confirm your email to accept this invitation.");
  expect(accept).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
  await screen.findByText("Family records");
  expect(accept).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, { challenge_id: sent.challenge_id });
  expect(verify).not.toHaveBeenCalled();
});

it("accepts a mailed proof link with its handle after normal sign-in, starting no new ceremony", async () => {
  const start = vi.spyOn(api, "startInvitationAccept");
  const accept = vi.spyOn(api, "acceptInvitation").mockResolvedValue({ role: "member" } as never);
  const verify = vi.spyOn(api, "verifyInvitation");
  // The new proof-only mail: the proof token plus nonauthoritative challenge/mode hints.
  const auth = mount(join, undefined, undefined, `/accept-invite#token=proof-sentinel&challenge_id=${sent.challenge_id}`);
  await screen.findByText("Enter the password you chose when you started this invitation.");
  await signIn();
  expect(auth.login).toHaveBeenCalledExactlyOnceWith(join.email, "existing password");
  expect(start).not.toHaveBeenCalled();
  expect(accept).not.toHaveBeenCalled();
  await userEvent.click(await screen.findByRole("button", { name: "Confirm and continue" }));
  await screen.findByText("Family records");
  expect(accept).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, { challenge_id: sent.challenge_id });
  expect(JSON.stringify(accept.mock.calls)).not.toContain("proof-sentinel");
  expect(start).not.toHaveBeenCalled();
  expect(verify).not.toHaveBeenCalled();
});

it("offers explicit sign-in without an account hint, then waits for MFA and fresh inbox proof", async () => {
  const start = vi.spyOn(api, "startInvitationAccept").mockResolvedValue(sent);
  const accept = vi.spyOn(api, "acceptInvitation").mockResolvedValue({ role: "viewer", pending_role: "owner" } as never);
  const auth = mount(join);
  auth.login.mockResolvedValue("mfa-challenge" as never);
  auth.completeTwofa.mockRejectedValueOnce(new ApiError(400, "Invalid code. Try again."));
  await signIn();
  expect(start).not.toHaveBeenCalled();
  fireEvent.change(await screen.findByLabelText("Authentication code"), { target: { value: "000000" } });
  await userEvent.click(screen.getByRole("button", { name: "Verify" }));
  await screen.findByText("Invalid code. Try again.");
  expect(start).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Authentication code"), { target: { value: "654321" } });
  await userEvent.click(screen.getByRole("button", { name: "Verify" }));
  await screen.findByLabelText("6-digit code");
  expect(start).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE);
  expect(accept).not.toHaveBeenCalled();
  await confirmCode();
  await screen.findByText("Role waiting for confirmation");
  expect(accept).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, { challenge_id: sent.challenge_id, code: "123456" });
  expect(auth.login).toHaveBeenCalledTimes(1);
});

it("requires fresh inbox proof even for a signed-in verified account", async () => {
  vi.spyOn(api, "startInvitationAccept").mockResolvedValue(sent);
  const accept = vi.spyOn(api, "acceptInvitation").mockResolvedValue({ role: "member" } as never);
  mount(join, undefined, undefined, undefined, { email: join.email, email_status: "verified", units: [] } as never);
  await userEvent.click(await screen.findByRole("button", { name: "Continue" }));
  await screen.findByLabelText("6-digit code");
  expect(accept).not.toHaveBeenCalled();
  await confirmCode(); await screen.findByText("Family records");
});

it("a proved existing account returns to normal sign-in and still proves a fresh challenge", async () => {
  vi.spyOn(api, "registerAndAccept").mockResolvedValue(sent);
  vi.spyOn(api, "verifyInvitation").mockRejectedValue(new ApiError(409, "x", { code: "sign_in_required", message: "You already have an account. Sign in to accept this invitation." }));
  vi.spyOn(api, "startInvitationAccept").mockResolvedValue(sent);
  const auth = mount(join);
  await startCreate(); await confirmCode();
  await screen.findByText("You already have an account. Sign in to accept this invitation.");
  expect(auth.login).not.toHaveBeenCalled();
  expect(localStorage.getItem("mm-tokens")).toBeNull();
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "existing password" } });
  await userEvent.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByLabelText("6-digit code");
  expect(auth.login).toHaveBeenCalledExactlyOnceWith(join.email, "existing password");
  expect(api.startInvitationAccept).toHaveBeenCalledTimes(1);
});

it.each(["wrong", "expired", "consumed"])("shows the same bounded error for %s proof", async () => {
  vi.spyOn(api, "registerAndAccept").mockResolvedValue(sent);
  vi.spyOn(api, "verifyInvitation").mockRejectedValue(new ApiError(400, "x", { code: "code_invalid" }));
  mount(join); await startCreate(); await confirmCode();
  await screen.findByText("That code is wrong or has expired.");
  expect(screen.getByText("Codes expire after 30 minutes. Request a new code if yours has expired.")).toBeTruthy();
  expect(localStorage.getItem("mm-tokens")).toBeNull();
});

it.each([
  [400, "password_mismatch", "That password doesn't match this invitation. Check it, or start again to get a new code."],
  [400, "invitation_unavailable", UNAVAILABLE],
  [413, "invitation_record_too_large", "This record is too large to hand over in one step. Ask the person who invited you for help."],
  [409, "person_reserved", PERSON_RESERVED_COPY],
])("preserves the terminal %s/%s refusal after mail", async (status, code, message) => {
  vi.spyOn(api, "registerAndGraduate").mockResolvedValue(sent);
  vi.spyOn(api, "verifyInvitation").mockRejectedValue(new ApiError(status, message, { code, message }));
  mount(graduation); await startCreate(true); await confirmCode();
  await screen.findByText(message);
  expect(localStorage.getItem("mm-tokens")).toBeNull();
});

it("shows the invited email read-only and explains how to correct a typo", async () => {
  mount(join);
  expect(await screen.findByLabelText("Email")).toHaveProperty("disabled", true);
  expect(screen.getByText(`This invitation is for ${join.email}. If that address is wrong, ask the person who invited you for a new link.`)).toBeTruthy();
});

it("resend rotates the challenge and reconnect never repeats verification", async () => {
  vi.spyOn(api, "registerAndAccept").mockResolvedValueOnce(sent).mockResolvedValue({ ...sent, challenge_id: "newest-challenge" });
  const verify = vi.spyOn(api, "verifyInvitation").mockRejectedValue(new ApiError(400, "x", { code: "code_invalid" }));
  const { qc } = mount(join); await startCreate();
  await userEvent.click(screen.getByRole("button", { name: "Didn't get it? Resend" }));
  await screen.findByText("Check your inbox and use the newest code you've received. Delivery may be delayed or limited.");
  expect(screen.getByRole("button", { name: "Didn't get it? Resend" })).toHaveProperty("disabled", true);
  await confirmCode(); await screen.findByText("That code is wrong or has expired.");
  expect(verify).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, { challenge_id: "newest-challenge", password: "recipient chooses this password", code: "123456" });
  await act(async () => { onlineManager.setOnline(false); onlineManager.setOnline(true); await qc.invalidateQueries(); });
  expect(verify).toHaveBeenCalledTimes(1);
  expect(api.lookupInvitation).toHaveBeenCalledTimes(1);
  expect(JSON.stringify(qc.getQueryCache().getAll().map(q => q.state.data))).not.toContain("recipient chooses");
});

it("discloses graduation connection scope before requesting proof", async () => {
  mount({ ...graduation, keep_connected: true });
  await screen.findByText("Doe family will send your new family a connection request.");
  expect(screen.getByText("Accept the request and confirm the person on the Connections page before sharing starts.")).toBeTruthy();
  expect(screen.getByText(/hereditary/i)).toBeTruthy();
});

const UNKNOWN = "We couldn't confirm that. Try again — it's safe to repeat.";
const MAY_JOINED = "You may already have joined. Sign in to check.";
const HANDOVER_ACCOUNT = "This email address already has an account, so it can't receive a handover. Ask the person who invited you to send the handover to a different email address.";

it("never offers graduation sign-in and explains an already-registered handover address", async () => {
  vi.spyOn(api, "registerAndGraduate").mockResolvedValue(sent);
  vi.spyOn(api, "verifyInvitation").mockRejectedValue(new ApiError(409, "x", { code: "sign_in_required", message: HANDOVER_ACCOUNT }, true));
  const start = vi.spyOn(api, "startInvitationAccept");
  const auth = mount(graduation);
  await screen.findByLabelText("Password");
  expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull();
  await startCreate(true); await confirmCode();
  await screen.findByText(HANDOVER_ACCOUNT);
  expect(screen.queryByLabelText("6-digit code")).toBeNull();
  expect(screen.queryByLabelText("Password")).toBeNull();
  expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull();
  expect(auth.login).not.toHaveBeenCalled();
  expect(start).not.toHaveBeenCalled();
});

it.each([false, true])("preserves proof and password after a JSON 503 (graduation=%s)", async (graduate) => {
  vi.spyOn(api, graduate ? "registerAndGraduate" : "registerAndAccept").mockResolvedValue(sent);
  const verify = vi.spyOn(api, "verifyInvitation").mockRejectedValueOnce(new ApiError(503, "Please try later.", { code: "resource_busy", message: "Please try later." }, true))
    .mockResolvedValue(graduate ? graduated : accepted);
  mount(graduate ? graduation : join); await startCreate(graduate); await confirmCode();
  await screen.findByText("Please try later.");
  expect(screen.queryByText(LOST)).toBeNull();
  await confirmCode();
  await screen.findByText(graduate ? "Save your recovery phrase" : "Family records");
  expect(verify.mock.calls[1]).toEqual(verify.mock.calls[0]);
});

it.each([false, true])("retries an unknown outcome safely and succeeds (graduation=%s)", async (graduate) => {
  vi.spyOn(api, graduate ? "registerAndGraduate" : "registerAndAccept").mockResolvedValue(sent);
  const verify = vi.spyOn(api, "verifyInvitation").mockRejectedValueOnce(new NetworkError()).mockResolvedValue(graduate ? graduated : accepted);
  mount(graduate ? graduation : join); await startCreate(graduate); await confirmCode();
  await screen.findByText(UNKNOWN);
  expect(screen.getByLabelText("6-digit code")).toBeTruthy();
  await confirmCode();
  await screen.findByText(graduate ? "Save your recovery phrase" : "Family records");
  expect(verify.mock.calls[1]).toEqual(verify.mock.calls[0]);
});

it.each([false, true])("recognizes spent invitation only after an unknown attempt (graduation=%s)", async (graduate) => {
  vi.spyOn(api, graduate ? "registerAndGraduate" : "registerAndAccept").mockResolvedValue(sent);
  const verify = vi.spyOn(api, "verifyInvitation").mockRejectedValueOnce(new NetworkError())
    .mockRejectedValue(new ApiError(400, UNAVAILABLE, { code: "invitation_unavailable", message: UNAVAILABLE }, true));
  mount(graduate ? graduation : join); await startCreate(graduate); await confirmCode();
  await screen.findByText(UNKNOWN); await confirmCode();
  await screen.findByText(graduate ? LOST : MAY_JOINED);
  expect(screen.getByRole("link", { name: "Sign in" }).getAttribute("href")).toBe("/login");
  expect(verify).toHaveBeenCalledTimes(2);
});

it.each([false, true])("treats a non-JSON 5xx as unknown (graduation=%s)", async (graduate) => {
  vi.spyOn(api, graduate ? "registerAndGraduate" : "registerAndAccept").mockResolvedValue(sent);
  vi.spyOn(api, "verifyInvitation").mockRejectedValue(new ApiError(502, "Bad gateway"));
  mount(graduate ? graduation : join); await startCreate(graduate); await confirmCode();
  await screen.findByText(UNKNOWN);
  expect(screen.getByLabelText("6-digit code")).toBeTruthy();
});

it.each([false, true])("does not label a JSON refusal then spent invite as unknown success (graduation=%s)", async (graduate) => {
  vi.spyOn(api, graduate ? "registerAndGraduate" : "registerAndAccept").mockResolvedValue(sent);
  vi.spyOn(api, "verifyInvitation").mockRejectedValueOnce(new ApiError(503, "Please try later.", { message: "Please try later." }, true))
    .mockRejectedValue(new ApiError(400, UNAVAILABLE, { code: "invitation_unavailable", message: UNAVAILABLE }, true));
  mount(graduate ? graduation : join); await startCreate(graduate); await confirmCode();
  await screen.findByText("Please try later."); await confirmCode(); await screen.findByText(UNAVAILABLE);
  expect(screen.queryByText(graduate ? LOST : MAY_JOINED)).toBeNull();
});

it.each(["owner", null])("recovers a lost accept response using a fresh exact-family membership (%s)", async (pending_role) => {
  vi.spyOn(api, "startInvitationAccept").mockResolvedValue(sent);
  const accept = vi.spyOn(api, "acceptInvitation").mockRejectedValueOnce(new NetworkError()).mockRejectedValue(new ApiError(400, UNAVAILABLE, { code: "invitation_unavailable", message: UNAVAILABLE }));
  const auth = mount(join);
  vi.mocked(api.me).mockResolvedValueOnce({ email: join.email, units: [{ id: "other", role: "owner" }] } as never)
    .mockResolvedValue({ email: join.email, units: [{ id: join.family_id, role: pending_role ? "viewer" : "member", pending_role }] } as never);
  await signIn(); await confirmCode();
  await screen.findByText(UNKNOWN);
  await confirmCode();
  await screen.findByText(pending_role ? "Role waiting for confirmation" : "Family records");
  expect(accept).toHaveBeenCalledTimes(2);
  expect(auth.login).toHaveBeenCalledTimes(1);
});

it("does not infer success from a different family after a lost accept response", async () => {
  vi.spyOn(api, "startInvitationAccept").mockResolvedValue(sent);
  vi.spyOn(api, "acceptInvitation").mockRejectedValueOnce(new NetworkError()).mockRejectedValue(new ApiError(400, UNAVAILABLE, { code: "invitation_unavailable", message: UNAVAILABLE }));
  mount(join);
  vi.mocked(api.me).mockResolvedValue({ email: join.email, units: [{ id: "other", role: "owner" }] } as never);
  await signIn(); await confirmCode(); await screen.findByText(UNKNOWN);
  await confirmCode(); await screen.findByText(MAY_JOINED);
  expect(screen.queryByText("Family records")).toBeNull();
});

it.each([
  ["a DossierMD 404", new ApiError(404, "not found", undefined, true), "Invite unavailable"],
  ["an expired link handle", Object.assign(new Error("lost"), { status: 404, detail: { code: "capability_unavailable" } }), "Invite unavailable"],
  ["a proxy's 404 page", new ApiError(404, "not found"), "Couldn't check your invitation"],
  ["a rate limit", new ApiError(429, "slow down", undefined, true), "Too many attempts"],
  ["a server error", new ApiError(503, "down", undefined, true), "Couldn't check your invitation"],
])("%s on the invitation lookup reads as what it is", async (_name, error, title) => {
  mount(join, undefined, error);
  expect(await screen.findByText(title)).toBeTruthy();
  const retry = screen.queryByRole("button", { name: "Try again" });
  if (title === "Invite unavailable") { expect(retry).toBeNull(); return; }
  expect(screen.queryByText("Invite unavailable")).toBeNull();
  fireEvent.click(retry!);
  expect(await screen.findByLabelText("Password")).toBeTruthy();
});

it("restores a failed initial lookup on reconnect", async () => {
  mount(join, undefined, new NetworkError());
  await screen.findByText("Couldn't check your invitation");
  expect(screen.queryByText("Invite unavailable")).toBeNull();
  await act(async () => { onlineManager.setOnline(false); onlineManager.setOnline(true); });
  await screen.findByLabelText("Password");
  expect(api.lookupInvitation).toHaveBeenCalledTimes(2);
});

it("requires the ceremony password on a graduate's mailed link even with another active login", async () => {
  const accept = vi.spyOn(api, "acceptInvitation");
  const verify = vi.spyOn(api, "verifyInvitation").mockResolvedValue(graduated);
  mount(graduation, undefined, undefined, `/accept-invite#token=mailed-proof&challenge_id=${sent.challenge_id}`, { email: "sender@example.com", units: [] } as never);
  await screen.findByText("Enter the password you chose when you started this invitation.");
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "recipient password" } });
  await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
  await screen.findByText("Save your recovery phrase");
  expect(accept).not.toHaveBeenCalled();
  expect(verify).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, { challenge_id: sent.challenge_id, password: "recipient password" });
});

it("clears existing-account proof when the auth context ends the session", async () => {
  vi.spyOn(api, "startInvitationAccept").mockResolvedValue(sent);
  const accept = vi.spyOn(api, "acceptInvitation");
  const auth = mount(join, undefined, undefined, undefined, { email: join.email, units: [] } as never);
  await userEvent.click(await screen.findByRole("button", { name: "Continue" }));
  await screen.findByLabelText("6-digit code");
  act(() => auth.endSession());
  await screen.findByLabelText("Password");
  expect(screen.queryByLabelText("6-digit code")).toBeNull();
  expect(accept).not.toHaveBeenCalled();
});

it.each(["invalid challenge", "challenge expired, sign in again", "challenge already used, sign in again", "session expired, sign in again"])("restarts password sign-in for expired MFA: %s", async (message) => {
  const start = vi.spyOn(api, "startInvitationAccept").mockResolvedValue(sent);
  const auth = mount(join);
  auth.login.mockResolvedValue("challenge" as never);
  auth.completeTwofa.mockRejectedValueOnce(new ApiError(401, message));
  await signIn();
  fireEvent.change(await screen.findByLabelText("Authentication code"), { target: { value: "123456" } });
  await userEvent.click(screen.getByRole("button", { name: "Verify" }));
  await screen.findByText("This sign-in attempt is no longer valid. Sign in again.");
  expect(screen.getByLabelText("Password")).toBeTruthy();
  expect(start).not.toHaveBeenCalled();
});

it("tells a cross-device recipient who forgot the bound password to reopen the invitation", async () => {
  vi.spyOn(api, "verifyInvitation").mockRejectedValue(new ApiError(400, "x", {
    code: "password_mismatch", message: "That password doesn't match this invitation. Check it, or start again to get a new code.",
  }));
  const restart = vi.spyOn(api, "registerAndGraduate").mockResolvedValue(sent);
  mount(graduation, undefined, undefined, `/accept-invite#token=mailed-proof&challenge_id=${sent.challenge_id}`);
  fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "forgotten password" } });
  await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
  await screen.findByText("That password doesn't match this invitation. Check it, or start again to get a new code.");
  // The proof link carries no offer, so no new ceremony can start from it.
  expect(screen.queryByRole("button", { name: "Start again" })).toBeNull();
  expect(screen.getByText("To start again, open the invitation email again.")).toBeTruthy();
  expect(restart).not.toHaveBeenCalled();
});


it("uses a create-mode mailed link for anonymous verification even with the matching login", async () => {
  const accept = vi.spyOn(api, "acceptInvitation");
  const verify = vi.spyOn(api, "verifyInvitation").mockRejectedValue(new ApiError(409, "x", { code: "sign_in_required" }, true));
  mount(join, undefined, undefined, `/accept-invite#token=mailed-proof&challenge_id=${sent.challenge_id}&mode=create`, { email: join.email, units: [] } as never);
  fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "ceremony password" } });
  await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
  await screen.findByText("You already have an account. Sign in to accept this invitation.");
  expect(accept).not.toHaveBeenCalled();
  expect(verify).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, { challenge_id: sent.challenge_id, password: "ceremony password" });
});

it("asks a signed-out existing-mode link recipient to sign in, then accepts with the mailed proof", async () => {
  const accept = vi.spyOn(api, "acceptInvitation").mockResolvedValue({ role: "member" } as never);
  const verify = vi.spyOn(api, "verifyInvitation");
  const start = vi.spyOn(api, "startInvitationAccept");
  const auth = mount(join, undefined, undefined, `/accept-invite#token=mailed-proof&challenge_id=${sent.challenge_id}&mode=existing`);
  await screen.findByText("Sign in to the account that requested this code before you confirm.");
  expect(screen.queryByRole("button", { name: "Create account" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Confirm and continue" })).toBeNull();
  expect(accept).not.toHaveBeenCalled();
  expect(verify).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "existing password" } });
  await userEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect(auth.login).toHaveBeenCalledExactlyOnceWith(join.email, "existing password");
  await userEvent.click(await screen.findByRole("button", { name: "Confirm and continue" }));
  await screen.findByText("Family records");
  expect(start).not.toHaveBeenCalled();
  expect(accept).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, { challenge_id: sent.challenge_id });
  expect(verify).not.toHaveBeenCalled();
});


it.each([false, true])("keeps invitation proof and enforces confirmation retry (link=%s)", async (link) => {
  vi.spyOn(api, "registerAndAccept").mockResolvedValue(sent);
  const verify = vi.spyOn(api, "verifyInvitation").mockRejectedValue(new ApiError(429, "raw", undefined, true, undefined, 7));
  if (link) {
    mount(join, Promise.resolve(accountPolicy), undefined, `/accept-invite#token=secret&challenge_id=${sent.challenge_id}&mode=create`);
    fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "saved ceremony password" } });
    await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
  } else { mount(join); await startCreate(); await confirmCode(); }
  await screen.findByText("Too many attempts. Try again in 7 seconds.");
  expect(screen.getByRole("button", { name: "Confirm and continue" })).toHaveProperty("disabled", true);
  expect(verify).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("Your account may have been created.")).toBeNull();
});

it.each(["password", "factor"])("keeps the invitation wait after %s sign-in changes session ownership", async (method) => {
  const auth = mount(join);
  const denied = vi.spyOn(api, "startInvitationAccept").mockRejectedValue(new ApiError(429, "raw", undefined, true, undefined, 7));
  const complete = async () => {
    await saveTokens({ access_token: "signed-in-access", refresh_token: "signed-in-refresh", token_type: "bearer" });
    await auth.refreshUser();
  };
  if (method === "password") auth.login.mockImplementation(complete);
  else {
    auth.login.mockResolvedValue("challenge" as never);
    auth.completeTwofa.mockImplementation(complete);
  }
  await signIn();
  if (method === "factor") {
    fireEvent.change(await screen.findByLabelText("Authentication code"), { target: { value: "123456" } });
    await userEvent.click(screen.getByRole("button", { name: "Verify" }));
  }
  await screen.findByText("Too many attempts. Try again in 7 seconds.");
  expect(screen.getByRole("button", { name: "Continue" })).toHaveProperty("disabled", true);
  expect(denied).toHaveBeenCalledTimes(1);
});

it("ignores an invitation-start failure after its signed-in session ends", async () => {
  const auth = mount(join);
  let reject!: (error: Error) => void;
  const pending = vi.spyOn(api, "startInvitationAccept").mockImplementation(() => new Promise<never>((_, fail) => { reject = fail; }));
  auth.login.mockImplementation(async () => {
    await saveTokens({ access_token: "signed-in-access", refresh_token: "signed-in-refresh", token_type: "bearer" });
    await auth.refreshUser();
  });
  await signIn();
  await vi.waitFor(() => expect(pending).toHaveBeenCalledTimes(1));
  await act(async () => { clearTokens(); auth.endSession(); });
  await act(async () => { reject(new ApiError(429, "raw", undefined, true, undefined, 7)); });
  expect(screen.queryByText("Too many attempts. Try again in 7 seconds.")).toBeNull();
  // Ending the session drops the opened link with it: reopen the email.
  expect(await screen.findByText("Reopen the original email link, or enter the email code in DossierMD.")).toBeTruthy();
});


// --- a server whose logins never send their password -----------------------------------------
// The page reads the mode first. In the new mode the password stays in the browser: the server
// gets a blinded element and a ceremony secret, then the keys built in this tab with the mailed
// code. The password-era routes (`/auth/register-and-accept`, `/auth/invitations/verify`, which
// took the password) are never called. Driven against the in-test server half.
async function newModeServer(lookup: InvitationLookup) {
  const { FakeOpaqueServer } = await import("@/test/opaqueServer");
  const { setServerKeyConfirmHandler } = await import("@/lib/vaultCustody");
  const { primeServerPasswordMode } = await import("@/lib/useServerPasswordMode");
  primeServerPasswordMode(undefined); // nothing is assumed: the page asks the server
  const server = new FakeOpaqueServer();
  const familyId = "00000000-0000-4000-8000-00000000f001";
  server.addFamily(familyId);
  server.inviteHandle = TEST_HANDLE;
  server.invitation = { email: lookup.email!, family_id: familyId, kind: lookup.kind === "graduation" ? "graduation" : "join", available: true };
  setServerKeyConfirmHandler(() => true);
  vi.stubGlobal("fetch", vi.fn(server.fetch));
  // Only the page's own reads are answered here; the mode and the ceremony go to the server.
  vi.spyOn(api, "accountPolicy").mockResolvedValue(accountPolicy);
  vi.spyOn(api, "lookupInvitation").mockResolvedValue(lookup);
  vi.spyOn(api, "me").mockResolvedValue({ email: lookup.email, email_status: "verified", units: [{ id: familyId, role: "member", pending_role: null }] } as never);
  return { server, familyId };
}
async function endNewMode() {
  const { setServerKeyConfirmHandler, clearVaultCustody } = await import("@/lib/vaultCustody");
  setServerKeyConfirmHandler(null);
  await clearVaultCustody();
  vi.unstubAllGlobals();
}
const PW = "recipient chooses this password";

function mountNewMode(entry = "/accept-invite#token=t") {
  const { cleanPath } = landOn(entry);
  const auth = { user: null, loading: false, sessionUnverified: false, login: vi.fn(), refreshUser: vi.fn().mockResolvedValue(undefined), completeTwofa: vi.fn(), completePasskeyFactor: vi.fn(), logout: vi.fn() };
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthContext.Provider value={auth as never}>
        <MemoryRouter initialEntries={[cleanPath]}>
          <Routes>
            <Route path="/accept-invite" element={<AcceptInvitePage />} />
            <Route path="/" element={<p>Family records</p>} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
  return auth;
}

it("new mode: a new login joins with the mailed code and its password is never on the wire", async () => {
  const { server, familyId } = await newModeServer(join);
  const { MAILED_CODE, expectNeverOnWire } = await import("@/test/opaqueServer");
  const { isAwaitingFamilyKey } = await import("@/lib/vaultCustody");
  const legacyStart = vi.spyOn(api, "registerAndAccept");
  const legacyVerify = vi.spyOn(api, "verifyInvitation");
  try {
    mountNewMode();
    fireEvent.change(await screen.findByLabelText("Password"), { target: { value: PW } });
    await acceptAccountPolicy();
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByLabelText("6-digit code", undefined, { timeout: 8000 });
    expect(server.accounts.has(join.email!)).toBe(false); // nothing exists before the inbox proof

    fireEvent.change(screen.getByLabelText("6-digit code"), { target: { value: MAILED_CODE } });
    await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
    expect(await screen.findByText("Family records", undefined, { timeout: 8000 })).toBeTruthy();

    expect(server.accounts.has(join.email!)).toBe(true);
    const paths = server.requests.map((r) => r.path);
    expect(paths).toContain("/auth/opaque/invitations/start");
    expect(paths).toContain("/auth/opaque/invitations/finish");
    expect(legacyStart).not.toHaveBeenCalled();
    expect(legacyVerify).not.toHaveBeenCalled();
    const start = JSON.parse(server.requests.find((r) => r.path === "/auth/opaque/invitations/start")!.body);
    expect(start).toMatchObject({ kind: "join", country: "GB" });
    expect(Object.keys(start)).not.toContain("password");
    expectNeverOnWire(server, PW);
    // The new member holds no family key yet: a waiting state by code, not a failure.
    expect(isAwaitingFamilyKey(familyId)).toBe(true);
  } finally {
    await endNewMode();
  }
}, 30_000);

// Downgrade: the server now says it is not in the new mode, but this browser has pinned its
// keys. The pin outranks the answer: the ceremony runs and no password-era route is called.
it("never falls back to the password-era invitation once this browser has pinned the server", async () => {
  const { server } = await newModeServer(join);
  const { MAILED_CODE, expectNeverOnWire } = await import("@/test/opaqueServer");
  const { serverPinStorageKey } = await import("@/lib/vaultCustody");
  const { b64uEncode, ed25519PublicKeyFromSeed } = await import("@/lib/tnoCrypto");
  server.mode = "compat";
  localStorage.setItem(serverPinStorageKey(), JSON.stringify({
    issuer_pk: b64uEncode(await ed25519PublicKeyFromSeed(new Uint8Array(32).fill(0x41))), recovery_sha256: null,
  }));
  const legacyStart = vi.spyOn(api, "registerAndAccept");
  const legacyVerify = vi.spyOn(api, "verifyInvitation");
  try {
    mountNewMode();
    fireEvent.change(await screen.findByLabelText("Password"), { target: { value: PW } });
    await acceptAccountPolicy();
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    fireEvent.change(await screen.findByLabelText("6-digit code", undefined, { timeout: 8000 }), { target: { value: MAILED_CODE } });
    await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
    expect(await screen.findByText("Family records", undefined, { timeout: 8000 })).toBeTruthy();
    expect(server.requests.map((r) => r.path)).toContain("/auth/opaque/invitations/start");
    expect(legacyStart).not.toHaveBeenCalled();
    expect(legacyVerify).not.toHaveBeenCalled();
    expectNeverOnWire(server, PW);
  } finally {
    await endNewMode();
  }
}, 30_000);

it("new mode: a handover runs the same ceremony and shows the phrase the server returns", async () => {
  const { server } = await newModeServer(graduation);
  const { MAILED_CODE, expectNeverOnWire } = await import("@/test/opaqueServer");
  try {
    mountNewMode();
    fireEvent.change(await screen.findByLabelText("Password"), { target: { value: PW } });
    await acceptAccountPolicy();
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    fireEvent.change(await screen.findByLabelText("6-digit code", undefined, { timeout: 8000 }), { target: { value: MAILED_CODE } });
    await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
    await screen.findByText("Save your recovery phrase", undefined, { timeout: 8000 });
    expect(JSON.parse(server.requests.find((r) => r.path === "/auth/opaque/invitations/start")!.body).kind).toBe("graduation");
    expectNeverOnWire(server, PW);
  } finally {
    await endNewMode();
  }
}, 30_000);

it("new mode: surfaces the server's refusal of a handover plainly", async () => {
  const { server } = await newModeServer(graduation);
  const { MAILED_CODE, expectNeverOnWire } = await import("@/test/opaqueServer");
  const { json } = await import("@/lib/browserSession.fixtures");
  server.extra.set("/auth/opaque/invitations/finish", () => json({ detail: { code: "invitation_unavailable", message: "This invitation is no longer available. Ask the person who invited you for a new link." } }, 400));
  try {
    mountNewMode();
    fireEvent.change(await screen.findByLabelText("Password"), { target: { value: PW } });
    await acceptAccountPolicy();
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    fireEvent.change(await screen.findByLabelText("6-digit code", undefined, { timeout: 8000 }), { target: { value: MAILED_CODE } });
    await userEvent.click(screen.getByRole("button", { name: "Confirm and continue" }));
    expect(await screen.findByText(UNAVAILABLE)).toBeTruthy();
    expectNeverOnWire(server, PW);
  } finally {
    await endNewMode();
  }
}, 30_000);

it("new mode: a too-short password is refused here, before any ceremony starts", async () => {
  const { server } = await newModeServer(join);
  try {
    mountNewMode();
    fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "short" } });
    await acceptAccountPolicy();
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("Use 12 to 256 characters.")).toBeTruthy();
    expect(server.requests.map((r) => r.path)).not.toContain("/auth/opaque/invitations/start");
  } finally {
    await endNewMode();
  }
});

it("new mode: a mailed proof link opened elsewhere offers no password field and posts nothing", async () => {
  const { server } = await newModeServer(graduation);
  const verify = vi.spyOn(api, "verifyInvitation");
  try {
    mountNewMode(`/accept-invite#token=mailed-proof&challenge_id=${sent.challenge_id}`);
    expect(await screen.findByText(/Finish this in the browser tab where you started/)).toBeTruthy();
    expect(screen.queryByLabelText("Password")).toBeNull();
    expect(verify).not.toHaveBeenCalled();
    expect(server.requests.map((r) => r.path).filter((p) => p.startsWith("/auth/opaque/invitations/") || p === "/auth/invitations/verify")).toEqual([]);
  } finally {
    await endNewMode();
  }
});

it("an existing signed-in account accepts with its inbox proof and sends no password in either mode", async () => {
  const start = vi.spyOn(api, "startInvitationAccept").mockResolvedValue(sent as never);
  const accept = vi.spyOn(api, "acceptInvitation").mockResolvedValue({ id: join.family_id, name: "Doe family", role: "member", pending_role: null } as never);
  mount(join, undefined, undefined, undefined, { email: join.email, units: [] } as never, true);
  await userEvent.click(await screen.findByRole("button", { name: "Continue" }));
  await confirmCode();
  await waitFor(() => expect(accept).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, { challenge_id: sent.challenge_id, code: "123456" }));
  expect(start).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE);
  expect(JSON.stringify([start.mock.calls, accept.mock.calls])).not.toMatch(/password/i);
});
