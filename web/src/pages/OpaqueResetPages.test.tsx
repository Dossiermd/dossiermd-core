// Forgot password and recovery on a server whose logins never send their password, and the
// password-era pages left as they were on a server that is not in that mode. The page reads the
// mode BEFORE it offers a form. Driven against the in-test server half (src/test/opaqueServer.ts).
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { RESET_NEW_LINK, RESET_NO_PHRASE_BODY, RESET_NO_PHRASE_TITLE, RESET_NOW_NOTE, RESET_OUTCOME_UNKNOWN, RESET_PHRASE_UNAVAILABLE, RESET_SOLE_HOLDER_NOTE } from "@/components/OpaqueResetFlow";
import { api, ApiError, clearTokens, type PendingOpaqueSignup } from "@/lib/api";
import { forgetAccountCredentialKind } from "@/lib/opaqueAccount";
import { clearVaultCustody, setServerKeyConfirmHandler } from "@/lib/vaultCustody";
import { dropCapability, landReady, TEST_HANDLE } from "@/test/capability";
import { expectNeverOnWire, FakeOpaqueServer, MAILED_CODE, RESET_TOKEN } from "@/test/opaqueServer";
import { RecoverAccountPage } from "./RecoverAccountPage";
import { ResetPasswordPage } from "./ResetPasswordPage";

const PASSWORD = "Correct-Horse-Battery-77!";
const NEW_PASSWORD = "Entirely-Different-Words-88!";
const EMAIL = "owner@example.com";
const ACCEPTANCE = { age_confirmed: true, terms_version: "1", privacy_version: "1", health_consent: true } as never;

let server: FakeOpaqueServer;
let phrase: string;
const paths = () => server.requests.map((r) => r.path);

beforeEach(async () => {
  server = new FakeOpaqueServer();
  vi.stubGlobal("fetch", vi.fn(server.fetch));
  setServerKeyConfirmHandler(() => true);
  const pending = await api.opaqueRegister({ email: EMAIL, password: PASSWORD, display_name: "Owner", family_name: "Unit", country: "GB", acceptance: ACCEPTANCE });
  phrase = (await (pending as PendingOpaqueSignup).finish(MAILED_CODE)).recovery_code!;
  // The person has forgotten the password and is signed out.
  await clearVaultCustody();
  await clearTokens();
  server.current = null;
  forgetAccountCredentialKind();
  server.requests.length = 0;
});
afterEach(async () => {
  cleanup();
  dropCapability();
  setServerKeyConfirmHandler(null);
  await clearVaultCustody();
  await clearTokens();
  localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function page(element: React.ReactNode, path: string) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={path} element={element} />
          <Route path="*" element={<p>elsewhere</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("reset link + recovery phrase", () => {
  it("resets with the phrase; the new password and the phrase are never on the wire, and the hold is explained", async () => {
    const { cleanPath } = await landReady(`/reset#token=${RESET_TOKEN}`);
    const legacy = vi.spyOn(api, "resetPassword");
    const user = userEvent.setup();
    const view = page(<ResetPasswordPage />, cleanPath);

    await user.type(await screen.findByLabelText("Email"), EMAIL);
    await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
    expect(await axe.run(view.container, { rules: { "color-contrast": { enabled: false } } })).toMatchObject({ violations: [] });
    await user.click(screen.getByRole("button", { name: "Continue" }));

    // This login is the only one that can open the family's records: the phrase is required.
    const field = await screen.findByLabelText("Recovery phrase", undefined, { timeout: 8000 });
    expect(screen.getByText(RESET_SOLE_HOLDER_NOTE)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Reset my password" })).toHaveProperty("disabled", true);
    expect(await axe.run(view.container, { rules: { "color-contrast": { enabled: false } } })).toMatchObject({ violations: [] });
    fireEvent.change(field, { target: { value: phrase } });
    await user.click(screen.getByRole("button", { name: "Reset my password" }));

    // Staged for the hold, and the person is told so: when it takes effect, and that it can be cancelled.
    expect(await screen.findByText("Your password hasn't changed yet", undefined, { timeout: 8000 })).toBeTruthy();
    expect(screen.getByText(/Your new password takes effect on .*Your current password keeps working until then\./)).toBeTruthy();
    expect(screen.getByText(/use the link in that email to cancel it/)).toBeTruthy();
    // The outcome replaces the page's layout: one page heading, not a layout nested in a layout.
    expect(screen.getAllByRole("heading", { level: 1 }).map((h) => h.textContent)).toEqual(["Your password hasn't changed yet"]);
    expect(screen.queryByText("Choose a new password")).toBeNull();
    expect(server.accounts.get(EMAIL)!.staged).toBeDefined();

    // This browser pinned the server's key at sign-up, so the mode is not asked for again.
    expect(paths().filter((p) => p !== "/auth/vault-epoch")).toEqual(["/auth/opaque/reset/start", "/auth/opaque/reset/finish"]);
    expect(legacy).not.toHaveBeenCalled();
    expectNeverOnWire(server, NEW_PASSWORD, phrase);
    // The link's token rides the request body only (never a URL).
    for (const r of server.requests) expect(r.url).not.toContain(RESET_TOKEN);
  }, 30_000);

  it("catches a wrong phrase before anything is sent, and explains the no-phrase case without changing anything", async () => {
    const { cleanPath } = await landReady(`/reset#token=${RESET_TOKEN}`);
    const user = userEvent.setup();
    page(<ResetPasswordPage />, cleanPath);
    await user.type(await screen.findByLabelText("Email"), EMAIL);
    await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    fireEvent.change(await screen.findByLabelText("Recovery phrase", undefined, { timeout: 8000 }), { target: { value: "anchor ".repeat(24) } });
    await user.click(screen.getByRole("button", { name: "Reset my password" }));
    expect(await screen.findByText("That recovery phrase doesn't match this family.", undefined, { timeout: 8000 })).toBeTruthy();
    expect(paths()).not.toContain("/auth/opaque/reset/finish");

    await user.click(screen.getByRole("button", { name: RESET_NO_PHRASE_TITLE }));
    expect(screen.getByText(RESET_NO_PHRASE_BODY)).toBeTruthy();
    // Nothing changed, so the way out is named: sign in with the current password.
    expect(screen.getByRole("link", { name: "Sign in with your current password" }).getAttribute("href")).toBe("/login");
    expect(server.accounts.get(EMAIL)!.staged).toBeUndefined();
    expectNeverOnWire(server, NEW_PASSWORD);
  }, 30_000);

  it("a lost answer never says to try the new password, which is only waiting", async () => {
    const { cleanPath } = await landReady(`/reset#token=${RESET_TOKEN}`);
    const user = userEvent.setup();
    page(<ResetPasswordPage />, cleanPath);
    await user.type(await screen.findByLabelText("Email"), EMAIL);
    await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    fireEvent.change(await screen.findByLabelText("Recovery phrase", undefined, { timeout: 8000 }), { target: { value: phrase } });
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    await user.click(screen.getByRole("button", { name: "Reset my password" }));
    expect(await screen.findByText(RESET_OUTCOME_UNKNOWN, undefined, { timeout: 8000 })).toBeTruthy();
  }, 30_000);

  it("shows the server's refusal for a bad link or email, having sent no password", async () => {
    const { cleanPath } = await landReady("/reset#token=some-other-token");
    const user = userEvent.setup();
    page(<ResetPasswordPage />, cleanPath);
    await user.type(await screen.findByLabelText("Email"), EMAIL);
    await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("This reset link is invalid or has expired.")).toBeTruthy();
    // A refused link is not a dead end: the next action is a new link.
    expect(screen.getByRole("link", { name: RESET_NEW_LINK }).getAttribute("href")).toBe("/forgot");
    expectNeverOnWire(server, NEW_PASSWORD);
  });

  it("offers no form at all when the server's mode cannot be read", async () => {
    localStorage.clear(); // a browser that has never seen this server
    const { cleanPath } = await landReady(`/reset#token=${RESET_TOKEN}`);
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    page(<ResetPasswordPage />, cleanPath);
    expect(await screen.findByText("We couldn't check how this server handles passwords, so nothing was sent.")).toBeTruthy();
    expect(screen.queryByLabelText("New password")).toBeNull();
  });

  it("never falls back to the password-era reset once this browser has pinned the server", async () => {
    // Downgrade: the server now claims it is not in the new mode. The stored pin outranks it.
    server.mode = "compat";
    const { cleanPath } = await landReady(`/reset#token=${RESET_TOKEN}`);
    const legacy = vi.spyOn(api, "resetPassword").mockResolvedValue(undefined);
    const user = userEvent.setup();
    page(<ResetPasswordPage />, cleanPath);
    await user.type(await screen.findByLabelText("Email"), EMAIL);
    await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
    expect(screen.queryByRole("button", { name: "Set new password" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(paths()).toContain("/auth/opaque/reset/start"));
    expect(legacy).not.toHaveBeenCalled();
    expectNeverOnWire(server, NEW_PASSWORD);
  }, 30_000);

  it("keeps the password-era reset exactly as it was on a server that is not in the new mode", async () => {
    localStorage.clear(); // a browser holding no evidence of the new mode
    server.mode = "compat";
    const { cleanPath } = await landReady(`/reset#token=${RESET_TOKEN}`);
    const legacy = vi.spyOn(api, "resetPassword").mockResolvedValue(undefined);
    const user = userEvent.setup();
    page(<ResetPasswordPage />, cleanPath);
    await user.type(await screen.findByLabelText("New password"), NEW_PASSWORD);
    expect(screen.queryByLabelText("Email")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Set new password" }));
    await waitFor(() => expect(legacy).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, NEW_PASSWORD));
    expect(paths()).toEqual(["/auth/vault-epoch"]); // the mode was read first
  });
});

describe("recovering with only the phrase", () => {
  it("recovers with only the phrase in the new mode: applied at once, the phrase sent once and the new password never", async () => {
    const recover = vi.spyOn(api, "recoverAccount");
    const user = userEvent.setup();
    const view = page(<RecoverAccountPage />, "/recover");
    await user.type(await screen.findByLabelText("Email"), EMAIL);
    fireEvent.change(screen.getByLabelText("Recovery phrase"), { target: { value: phrase } });
    await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
    expect(await axe.run(view.container, { rules: { "color-contrast": { enabled: false } } })).toMatchObject({ violations: [] });
    await user.click(screen.getByRole("button", { name: "Continue" }));
    // The phrase is filled in for the family it opened; nothing is reset until the owner has
    // read that it applies at once and chosen to finish.
    const finish = await screen.findByRole("button", { name: "Reset my password" }, { timeout: 8000 });
    expect(screen.getByText(RESET_NOW_NOTE)).toBeTruthy();
    expect(paths()).not.toContain("/auth/opaque/reset/finish");
    await user.click(finish);
    await waitFor(() => expect(paths()).toContain("/auth/opaque/reset/finish"), { timeout: 8000 });
    await waitFor(() => expect(server.accounts.get(EMAIL)!.cred_version).toBe(2));
    expect(server.accounts.get(EMAIL)!.staged).toBeUndefined();
    expect(recover).not.toHaveBeenCalled();
    expectNeverOnWire(server, NEW_PASSWORD);
    // The phrase is sent once, to the start: never again at the finish.
    expect(server.requests.filter((r) => r.body?.includes(phrase)).map((r) => r.path)).toEqual(["/auth/opaque/reset/start"]);
    await api.opaqueLogin({ email: EMAIL, password: NEW_PASSWORD });
  }, 30_000);

  it("refuses a phrase that opens none of this login's families, and changes nothing", async () => {
    const user = userEvent.setup();
    page(<RecoverAccountPage />, "/recover");
    await user.type(await screen.findByLabelText("Email"), EMAIL);
    fireEvent.change(screen.getByLabelText("Recovery phrase"), { target: { value: "anchor ".repeat(24) } });
    await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText(RESET_PHRASE_UNAVAILABLE, undefined, { timeout: 8000 })).toBeTruthy();
    expect(paths()).not.toContain("/auth/opaque/reset/finish");
    expect(server.accounts.get(EMAIL)!.cred_version).toBe(1);
  }, 30_000);

  it("keeps the password-era form on a server that is not in the new mode, and moves an account whose password is never sent to its own form", async () => {
    localStorage.clear(); // a browser holding no evidence of the new mode
    server.mode = "compat";
    const recover = vi.spyOn(api, "recoverAccount")
      .mockRejectedValue(new ApiError(409, "This account uses OPAQUE authentication.", { code: "opaque_required", message: "This account uses OPAQUE authentication." }, true));
    const user = userEvent.setup();
    page(<RecoverAccountPage />, "/recover");
    await user.type(await screen.findByLabelText("Email"), EMAIL);
    fireEvent.change(screen.getByLabelText("Recovery phrase"), { target: { value: phrase } });
    await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
    await user.click(screen.getByRole("button", { name: "Recover my account" }));
    await waitFor(() => expect(recover).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole("button", { name: "Continue" })).toBeTruthy();
    expect(screen.queryByText("This account uses OPAQUE authentication.")).toBeNull();
  });
});
