// Forgot password and recovery with the phrase, driven against the in-test server half
// (src/test/opaqueServer.ts).
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { RESET_NEW_LINK, RESET_NO_PHRASE_BODY, RESET_NO_PHRASE_TITLE, RESET_NOW_NOTE, RESET_OUTCOME_UNKNOWN, RESET_PHRASE_UNAVAILABLE, RESET_SOLE_HOLDER_NOTE } from "@/components/OpaqueResetFlow";
import { CapabilityOpenError } from "@/bootstrap/capability";
import { api, ApiError, clearTokens, hasSession, type PendingOpaqueSignup } from "@/lib/api";
import { forgetAccountNeedsSecretKey } from "@/lib/opaqueAccount";
import { establishSession as saveTokens } from "@/lib/browserSession.apiTestSupport";
import { clearVaultCustody, setServerKeyConfirmHandler } from "@/lib/vaultCustody";
import { dropCapability, landReady } from "@/test/capability";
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
  forgetAccountNeedsSecretKey();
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

    expect(paths().filter((p) => p !== "/auth/vault-epoch")).toEqual(["/auth/opaque/reset/start", "/auth/opaque/reset/finish"]);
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

  it("offers a new link for an expired one, asked for only with a click", async () => {
    const { cleanPath } = await landReady("/reset#token=expired-proof", async () => { throw new CapabilityOpenError(404, { code: "capability_unavailable" }, undefined, 0); });
    const resend = vi.spyOn(api, "requestPasswordReset").mockResolvedValue(undefined);
    page(<ResetPasswordPage />, cleanPath);
    fireEvent.change(await screen.findByLabelText("Email for a new reset link"), { target: { value: EMAIL } });
    expect(screen.queryByLabelText("New password")).toBeNull();
    expect(resend).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Email me a new reset link" }));
    await screen.findByText(/If that email has an account/);
    expect(resend).toHaveBeenCalledExactlyOnceWith(EMAIL, { prior_mail_token: "expired-proof" });
  });
});

it.each(["reset", "recover"])("%s keeps what was typed and waits out a refused attempt", async (which) => {
  const { cleanPath } = await landReady(`/reset#token=${RESET_TOKEN}`);
  vi.spyOn(api, "opaqueResetStart").mockRejectedValue(new ApiError(429, "raw limit"));
  page(which === "reset" ? <ResetPasswordPage /> : <RecoverAccountPage />, which === "reset" ? cleanPath : "/recover");
  fireEvent.change(await screen.findByLabelText("Email"), { target: { value: EMAIL } });
  if (which === "recover") fireEvent.change(screen.getByLabelText("Recovery phrase"), { target: { value: phrase } });
  fireEvent.change(screen.getByLabelText("New password"), { target: { value: NEW_PASSWORD } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect(await screen.findByText("Too many attempts. Try again in 1 minute.", undefined, { timeout: 8000 })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Continue" })).toHaveProperty("disabled", true);
  expect(screen.getByLabelText("Email")).toHaveProperty("value", EMAIL);
  expect(screen.getByLabelText("New password")).toHaveProperty("value", NEW_PASSWORD);
  if (which === "recover") expect(screen.getByLabelText("Recovery phrase")).toHaveProperty("value", phrase);
}, 30_000);

describe("recovering with only the phrase", () => {
  it("recovers with only the phrase: applied at once, the phrase sent once and the new password never", async () => {
    const user = userEvent.setup();
    // Another login is still signed in here: recovering ends it, so the sign-in page opens.
    await saveTokens({ access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer" });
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
    expect(await screen.findByText("Your password has been changed. Sign in with your new password.")).toBeTruthy();
    expect(hasSession()).toBe(false);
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

});
