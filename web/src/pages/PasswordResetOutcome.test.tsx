import { establishSession as saveTokens, storedSession } from "@/lib/browserSession.apiTestSupport";
import { vi } from "vitest";
vi.unmock("@/lib/api");
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it } from "vitest";
import { passwordEraServer } from "@/test/accountMode";
import { api, ApiError, clearTokens, hasSession } from "@/lib/api";
import type { Me } from "@/lib/types";
import { AuthContext, AuthProvider, useAuth } from "@/providers/AuthProvider";
import { PublicOnly } from "@/App";
import { ResetPasswordPage } from "./ResetPasswordPage";
import { RecoverAccountPage } from "./RecoverAccountPage";
import vectors from "../../../tests/fixtures/password_policy_errors.json";
import { dropCapability, landOn, landReady, TEST_HANDLE } from "@/test/capability";
import { CapabilityOpenError } from "@/bootstrap/capability";
import { formatDateTime } from "@/lib/utils";

afterEach(() => { cleanup(); clearTokens(); dropCapability(); vi.restoreAllMocks(); });
// These are the password-era reset and recovery pages: what a server that is not in the new
// mode gets. Each page reads the mode before it offers its form (the new mode's pages are in
// OpaqueResetPages.test.tsx).
beforeEach(() => { passwordEraServer(); });

it.each(["reset", "recover"])("%s retains the original authority and session after a policy refusal", async (page) => {
  const { ApiError } = await import("@/lib/api");
  const message = vectors.cases[0].expected!.message;
  const old = { access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer" };
  await saveTokens(old);
  const originalSession = storedSession();
  const call = vi.spyOn(api, page === "reset" ? "resetPassword" : "recoverAccount")
    .mockRejectedValueOnce(new ApiError(422, message, { code: "password_too_common", field: "new_password" }, true))
    .mockResolvedValueOnce(undefined);
  render(<MemoryRouter initialEntries={[page === "reset" ? landOn("/reset#token=proof").cleanPath : "/recover"]}>
    {page === "reset" ? <ResetPasswordPage /> : <RecoverAccountPage />}
  </MemoryRouter>);
  const user = userEvent.setup();
  if (page === "recover") {
    await user.type(screen.getByLabelText("Email"), "recover@example.com");
    await user.type(screen.getByLabelText("Recovery phrase"), "saved phrase");
  }
  const password = (await screen.findByLabelText("New password"));
  expect(document.getElementById(password.getAttribute("aria-describedby") ?? "")?.textContent).toBe(vectors.hint);
  expect(password.hasAttribute("minLength")).toBe(false);
  await user.type(password, "short");
  const submit = screen.getByRole("button", { name: page === "reset" ? "Set new password" : "Recover my account" });
  await user.click(submit);
  expect((await screen.findByRole("alert")).textContent).toBe(message);
  expect(document.activeElement).toBe(password);
  expect(document.getElementById(password.getAttribute("aria-describedby") ?? "")?.textContent).toBe(message);
  expect(password).toHaveProperty("value", "short");
  expect(storedSession()).toEqual(originalSession);
  expect(localStorage.getItem("mm-tokens")).toBeNull();
  expect(screen.queryByText(/Your password has been changed/)).toBeNull();
  if (page === "recover") {
    expect(screen.getByLabelText("Email")).toHaveProperty("value", "recover@example.com");
    expect(screen.getByLabelText("Recovery phrase")).toHaveProperty("value", "saved phrase");
  }
  await user.clear(password);
  await user.type(password, "independent lantern cloud phrase");
  await user.click(submit);
  await screen.findByText("Your password has been changed. Sign in with your new password.");
  expect(call).toHaveBeenCalledTimes(2);
  if (page === "reset") expect(call).toHaveBeenLastCalledWith(TEST_HANDLE, "independent lantern cloud phrase");
  else expect(call).toHaveBeenLastCalledWith({ email: "recover@example.com", recovery_code: "saved phrase", new_password: "independent lantern cloud phrase" });
});

it.each(["reset", "recover"])("%s preserves entered values and enforces a denied action deadline", async (page) => {
  vi.spyOn(api, page === "reset" ? "resetPassword" : "recoverAccount").mockRejectedValue(new ApiError(429, "raw limit"));
  render(<MemoryRouter initialEntries={[page === "reset" ? landOn("/reset#token=proof").cleanPath : "/recover"]}>
    {page === "reset" ? <ResetPasswordPage /> : <RecoverAccountPage />}
  </MemoryRouter>);
  if (page === "recover") {
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ada@example.com" } });
    fireEvent.change(screen.getByLabelText("Recovery phrase"), { target: { value: "saved recovery phrase" } });
  }
  fireEvent.change((await screen.findByLabelText("New password")), { target: { value: "new long password" } });
  fireEvent.click(screen.getByRole("button", { name: page === "reset" ? "Set new password" : "Recover my account" }));
  expect(await screen.findByText("Too many attempts. Try again in 1 minute.")).toBeTruthy();
  expect((await screen.findByLabelText("New password"))).toHaveProperty("value", "new long password");
  expect(screen.getByRole("button", { name: page === "reset" ? "Set new password" : "Recover my account" })).toHaveProperty("disabled", true);
  if (page === "recover") expect(screen.getByLabelText("Recovery phrase")).toHaveProperty("value", "saved recovery phrase");
});

it.each(["reset", "recover"])("%s changes the password then offers sign-in without saving tokens", async (page) => {
  clearTokens();
  const reset = vi.spyOn(api, "resetPassword").mockResolvedValue(undefined);
  const recover = vi.spyOn(api, "recoverAccount").mockResolvedValue(undefined);
  const refreshUser = vi.fn();
  const auth = { user: null, loading: false, sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser };
  render(
    <AuthContext.Provider value={auth}>
      <MemoryRouter initialEntries={[page === "reset" ? landOn("/reset#token=reset-proof").cleanPath : "/recover"]}>
        <Routes>
          <Route path="/reset" element={<ResetPasswordPage />} />
          <Route path="/recover" element={<RecoverAccountPage />} />
          <Route path="/login" element={<p>Sign-in page</p>} />
        </Routes>
      </MemoryRouter>
    </AuthContext.Provider>,
  );
  const user = userEvent.setup();
  if (page === "recover") {
    await user.type(screen.getByLabelText("Email"), "recover@example.com");
    await user.type(screen.getByLabelText("Recovery phrase"), "saved recovery phrase");
  }
  await user.type((await screen.findByLabelText("New password")), "a new strong password");
  await user.click(screen.getByRole("button", { name: page === "reset" ? "Set new password" : "Recover my account" }));
  expect(await screen.findByText("Your password has been changed. Sign in with your new password.")).toBeTruthy();
  expect(hasSession()).toBe(false);
  expect(refreshUser).not.toHaveBeenCalled();
  if (page === "reset") expect(reset).toHaveBeenCalledWith(TEST_HANDLE, "a new strong password");
  else expect(recover).toHaveBeenCalledWith({ email: "recover@example.com", recovery_code: "saved recovery phrase", new_password: "a new strong password" });
  await user.click(screen.getByRole("link", { name: "Sign in" }));
  expect(screen.getByText("Sign-in page")).toBeTruthy();
});

function SessionProbe() {
  const { user } = useAuth();
  return <p>{user ? "Old session loaded" : "Signed out"}</p>;
}

it("a reset opened while signed in clears the old session so the sign-in link works", async () => {
  await saveTokens({ access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer" });
  vi.spyOn(api, "me").mockResolvedValue({ id: "old-user" } as Me);
  vi.spyOn(api, "resetPassword").mockResolvedValue(undefined);
  render(
    <AuthProvider>
      <MemoryRouter initialEntries={[landOn("/reset#token=reset-proof").cleanPath]}>
        <SessionProbe />
        <Routes>
          <Route path="/reset" element={<ResetPasswordPage />} />
          <Route path="/login" element={<PublicOnly><p>Sign-in page</p></PublicOnly>} />
          <Route path="/" element={<p>Old session redirected home</p>} />
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  );
  expect(await screen.findByText("Old session loaded")).toBeTruthy();
  const user = userEvent.setup();
  await user.type((await screen.findByLabelText("New password")), "a new strong password");
  await user.click(screen.getByRole("button", { name: "Set new password" }));
  expect(await screen.findByText("Your password has been changed. Sign in with your new password.")).toBeTruthy();
  expect(hasSession()).toBe(false);
  await user.click(screen.getByRole("link", { name: "Sign in" }));
  expect(await screen.findByText("Sign-in page")).toBeTruthy();
  expect(screen.queryByText("Old session redirected home")).toBeNull();
});

it.each(["reset", "recover"])("%s explains an unconfirmed change and a server refusal", async (page) => {
  const { ApiError, NetworkError } = await import("@/lib/api");
  const call = vi.spyOn(api, page === "reset" ? "resetPassword" : "recoverAccount")
    .mockRejectedValueOnce(new NetworkError())
    .mockRejectedValueOnce(new ApiError(400, page === "reset" ? "this reset link has already been used" : "email and recovery phrase don't match an account"));
  render(<MemoryRouter initialEntries={[page === "reset" ? landOn("/reset#token=proof").cleanPath : "/recover"]}>
    {page === "reset" ? <ResetPasswordPage /> : <RecoverAccountPage />}
  </MemoryRouter>);
  const user = userEvent.setup();
  if (page === "recover") {
    await user.type(screen.getByLabelText("Email"), "recover@example.com");
    await user.type(screen.getByLabelText("Recovery phrase"), "saved phrase");
  }
  await user.type((await screen.findByLabelText("New password")), "a new strong password");
  const submit = screen.getByRole("button", { name: page === "reset" ? "Set new password" : "Recover my account" });
  await user.click(submit);
  expect(await screen.findByText(page === "reset"
    ? "We couldn't confirm the change. Try signing in with your new password. If that doesn't work, request a new link."
    : "We couldn't confirm the change. Try signing in with your new password. If that doesn't work, try recovering again.")).toBeTruthy();
  await user.click(submit);
  expect(await screen.findByText(page === "reset"
    ? "This link has already been used. If you just reset your password, sign in with the new one."
    : "email and recovery phrase don't match an account")).toBeTruthy();
  expect(call).toHaveBeenCalledTimes(2);
});

it("offers explicit inbox-proven resend after an expired reset without reusing its authority", async () => {
  vi.spyOn(api, "resetPassword").mockRejectedValue(new ApiError(400, "This reset link has expired."));
  const resend = vi.spyOn(api, "requestPasswordReset").mockResolvedValue(undefined);
  render(<MemoryRouter initialEntries={[landOn("/reset#token=expired-proof").cleanPath]}><ResetPasswordPage /></MemoryRouter>);
  fireEvent.change((await screen.findByLabelText("New password")), { target: { value: "new long password" } });
  fireEvent.click(screen.getByRole("button", { name: "Set new password" }));
  await screen.findByText("This reset link has expired.");
  expect(resend).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Email for a new reset link"), { target: { value: "a@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Email me a new reset link" }));
  await screen.findByText(/If that email has an account/);
  expect(resend).toHaveBeenCalledWith("a@example.com", { prior_mail_token: "expired-proof" });
  expect(api.resetPassword).toHaveBeenCalledTimes(1);
});

it.each(["handle", "direct"])("a held reset through the %s route says when, keeps the session and never says changed", async (route) => {
  await saveTokens({ access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer" });
  const releaseAt = "2026-11-10T09:00:00Z";
  const held = { held: true as const, release_at: releaseAt };
  if (route === "handle") vi.spyOn(api, "resetPassword").mockResolvedValue(held);
  else vi.spyOn(api, "resetPasswordWithLink").mockResolvedValue(held);
  const post = route === "direct" ? (async () => { throw new CapabilityOpenError(409, { code: "reset_prepare_transport" }, undefined, 0); }) : undefined;
  const landed = await landReady("/reset#token=proof", post);
  render(<MemoryRouter initialEntries={[landed.cleanPath]}><ResetPasswordPage /></MemoryRouter>);
  await userEvent.type(await screen.findByLabelText("New password"), "a long new passphrase");
  await userEvent.click(screen.getByRole("button", { name: "Set new password" }));
  expect(await screen.findByText(`Your new password takes effect on ${formatDateTime(releaseAt)}. Your current password keeps working until then.`)).toBeTruthy();
  expect(screen.getByText("Your password hasn't changed yet")).toBeTruthy();
  expect(screen.queryByText("Password changed")).toBeNull();
  expect(hasSession()).toBe(true);
});

it("shows the fixed reset_invalid copy, keeps the session and offers a new link", async () => {
  const { RESET_INVALID } = await import("@/lib/authMessages");
  await saveTokens({ access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer" });
  const before = storedSession();
  vi.spyOn(api, "resetPassword").mockRejectedValue(new ApiError(400, "raw server text",
    { code: "reset_invalid", message: "raw server text" }, true));
  render(<MemoryRouter initialEntries={[landOn("/reset#token=used-proof").cleanPath]}><ResetPasswordPage /></MemoryRouter>);
  fireEvent.change((await screen.findByLabelText("New password")), { target: { value: "new long password" } });
  fireEvent.click(screen.getByRole("button", { name: "Set new password" }));
  expect(await screen.findByText(RESET_INVALID)).toBeTruthy();
  expect(RESET_INVALID).toBe("This reset link is no longer valid. Request a new one.");
  expect(storedSession()).toEqual(before);
  expect(screen.getByRole("button", { name: "Email me a new reset link" })).toBeTruthy();
});

it("prepare mode: a mailed reset link resets through the existing route on the explicit save", async () => {
  // The open answers its mode signal, never a handle; the captured token is
  // posted once, in the body, by Save. The enforce handle path is the tests above.
  const { CapabilityOpenError } = await import("@/bootstrap/capability");
  const { landReady } = await import("@/test/capability");
  const viaLink = vi.spyOn(api, "resetPasswordWithLink").mockResolvedValue(undefined);
  const viaHandle = vi.spyOn(api, "resetPassword");
  const { cleanPath } = await landReady("/reset?token=prepare-proof", async () => {
    throw new CapabilityOpenError(409, { code: "reset_prepare_transport" }, undefined, 0);
  });
  render(<MemoryRouter initialEntries={[cleanPath]}><ResetPasswordPage /></MemoryRouter>);
  const field = await screen.findByLabelText("New password");
  expect(viaLink).not.toHaveBeenCalled(); // landing posts nothing
  fireEvent.change(field, { target: { value: "a new strong password" } });
  fireEvent.click(screen.getByRole("button", { name: "Set new password" }));
  await screen.findByText("Your password has been changed. Sign in with your new password.");
  expect(viaLink).toHaveBeenCalledExactlyOnceWith("prepare-proof", "a new strong password");
  expect(viaHandle).not.toHaveBeenCalled();
  expect(location.href).not.toContain("prepare-proof");
});

it("a former query reset link in an enforce deployment fails safe with the retired copy", async () => {
  // A `/reset?token=` link is never opened (prepare's only transport is the body
  // route); in enforce that route answers 410 legacy_link_retired, so the page states the
  // retired copy, keeps no token and never acts through a handle.
  const { LEGACY_LINK_RETIRED } = await import("@/lib/authMessages");
  const { landReady } = await import("@/test/capability");
  const viaLink = vi.spyOn(api, "resetPasswordWithLink").mockRejectedValue(
    new ApiError(410, LEGACY_LINK_RETIRED, { code: "legacy_link_retired", message: LEGACY_LINK_RETIRED }, true),
  );
  const viaHandle = vi.spyOn(api, "resetPassword");
  const open = vi.fn(async () => { throw new Error("a query reset link must not be opened"); });
  const { cleanPath } = await landReady("/reset?token=minted-in-prepare", open);
  render(<MemoryRouter initialEntries={[cleanPath]}><ResetPasswordPage /></MemoryRouter>);
  await userEvent.type(screen.getByLabelText("New password"), "a sturdy new passphrase 42");
  await userEvent.click(screen.getByRole("button", { name: "Set new password" }));
  expect(await screen.findByText(LEGACY_LINK_RETIRED)).toBeTruthy();
  expect(viaLink).toHaveBeenCalledOnce();
  expect(viaHandle).not.toHaveBeenCalled();
  expect(open).not.toHaveBeenCalled();
});



it("an enforce deployment's 410 for a former query reset link reads as the retired-format copy", async () => {
  const { passwordResetError } = await import("@/components/PasswordResetOutcome");
  const { LEGACY_LINK_RETIRED } = await import("@/lib/authMessages");
  const retired = new ApiError(410, "gone", { code: "legacy_link_retired", message: LEGACY_LINK_RETIRED }, true);
  expect(passwordResetError(retired)).toBe(LEGACY_LINK_RETIRED);
});
