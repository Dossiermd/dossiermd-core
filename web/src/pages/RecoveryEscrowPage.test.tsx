// The 72-hour recovery on the web, end to end against the in-test server half
// (src/test/opaqueServer.ts): started from the reset link's "I don't have my recovery phrase",
// waiting on this device (and across a reload), then finished with a new password and the
// released family key. Neither password nor phrase is ever on the wire.
import { vi } from "vitest";
vi.unmock("@/lib/api");

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { RESET_NO_PHRASE_TITLE } from "@/components/OpaqueResetFlow";
import { RecoveryWaitingNotice } from "@/components/RecoveryWaitingNotice";
import { api, clearTokens, type PendingOpaqueSignup } from "@/lib/api";
import { forgetAccountCredentialKind, recoverFamilyBundleFromPhrase, type ResetFamily } from "@/lib/opaqueAccount";
import { RECOVERY_ESCROW_COPY as COPY, withRelease } from "@/lib/recoveryEscrow";
import { RECOVERY_PHRASE_MISMATCH } from "@/lib/opaqueAccount";
import {
  hasUnconfirmedRecoveryStart,
  loadRecoveryRequest,
  memoryRecoveryRequestStore,
  RecoveryStartUnconfirmed,
  setRecoveryRequestStoreForTests,
  startRecoveryEscrow,
} from "@/lib/recoveryEscrowDevice";
import { b64uEncode } from "@/lib/tnoCrypto";
import { formatDateTime } from "@/lib/utils";
import { clearVaultCustody, setServerKeyConfirmHandler } from "@/lib/vaultCustody";
import { dropCapability, landReady } from "@/test/capability";
import { expectNeverOnWire, FakeOpaqueServer, MAILED_CODE, RESET_TOKEN } from "@/test/opaqueServer";
import { RecoveryEscrowPage } from "./RecoveryEscrowPage";
import { ResetPasswordPage } from "./ResetPasswordPage";

const PASSWORD = "Correct-Horse-Battery-77!";
const NEW_PASSWORD = "Entirely-Different-Words-88!";
const EMAIL = "owner@example.com";
const ACCEPTANCE = { age_confirmed: true, terms_version: "1", privacy_version: "1", health_consent: true } as never;
const AXE = { rules: { "color-contrast": { enabled: false } } };

let server: FakeOpaqueServer;
let phrase: string;
let familyId: string;
let userId: string;

beforeEach(async () => {
  server = new FakeOpaqueServer();
  vi.stubGlobal("fetch", vi.fn(server.fetch));
  setServerKeyConfirmHandler(() => true);
  setRecoveryRequestStoreForTests(memoryRecoveryRequestStore());
  const pending = await api.opaqueRegister({ email: EMAIL, password: PASSWORD, display_name: "Owner", family_name: "Unit", country: "GB", acceptance: ACCEPTANCE });
  phrase = (await (pending as PendingOpaqueSignup).finish(MAILED_CODE)).recovery_code!;
  userId = server.accounts.get(EMAIL)!.user_id;
  const family = [...server.families.values()].find((f) => f.roles.has(userId))!;
  familyId = family.family_id;
  // What the recovery service holds for this family: the key the phrase also opens.
  const bundle = await recoverFamilyBundleFromPhrase(
    { family_id: familyId, recovery_wrapped: family.recovery_wrapped, pub_vault: b64uEncode(family.pub_vault!) } as ResetFamily,
    phrase,
  );
  server.escrow = { enabled: true, now: Math.floor(Date.now() / 1000), bundles: new Map([[familyId, bundle.slice(0, 64)]]) };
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
  setRecoveryRequestStoreForTests(null);
  await clearVaultCustody();
  await clearTokens();
  localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function page(path: string, element: React.ReactNode = <RecoveryEscrowPage />) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/recovery" element={<RecoveryEscrowPage />} />
          <Route path={path} element={element} />
          <Route path="*" element={<p>elsewhere</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

async function openNoPhrase(user: ReturnType<typeof userEvent.setup>) {
  const { cleanPath } = await landReady(`/reset#token=${RESET_TOKEN}`);
  const view = page(cleanPath, <ResetPasswordPage />);
  await user.type(await screen.findByLabelText("Email"), EMAIL);
  await user.type(screen.getByLabelText("New password"), NEW_PASSWORD);
  await user.click(screen.getByRole("button", { name: "Continue" }));
  await user.click(await screen.findByRole("button", { name: RESET_NO_PHRASE_TITLE }, { timeout: 8000 }));
  return view;
}

describe("72-hour recovery", () => {
  it("starts from the reset link, waits on this device across a reload, then finishes with the released key", async () => {
    const user = userEvent.setup();
    const view = await openNoPhrase(user);

    const start = await screen.findByTestId("recovery.start");
    for (const point of COPY.start_points) expect(within(start).getByText(point)).toBeTruthy();
    expect(await axe.run(view.container, AXE)).toMatchObject({ violations: [] });
    await user.click(within(start).getByRole("button", { name: COPY.start_button }));

    // Waiting, on its own page.
    const waiting = await screen.findByTestId("recovery.waiting", undefined, { timeout: 8000 });
    const releaseAt = server.escrowHold!.release_at;
    expect(screen.getByText(withRelease(COPY.waiting_body, formatDateTime(new Date(releaseAt * 1000).toISOString())))).toBeTruthy();
    expect(within(waiting).getByRole("status").textContent).toBe("3 days left");
    expect(await axe.run(view.container, AXE)).toMatchObject({ violations: [] });
    // The reset ceremony built on the way was never sent.
    expect(server.requests.map((r) => r.path)).not.toContain("/auth/opaque/reset/finish");
    expect(server.accounts.get(EMAIL)!.staged).toBeUndefined();

    // Kept on this device: only what the server design needs, never the seed in the clear.
    const kept = await loadRecoveryRequest();
    expect(kept).toMatchObject({ email: EMAIL, userId, holdId: server.escrowHold!.hold_id, releaseAt });

    // Asking early changes nothing.
    await user.click(within(waiting).getByRole("button", { name: COPY.check_button }));
    await waitFor(() => expect(server.requests.filter((r) => r.path === "/auth/recovery-escrow/release")).toHaveLength(1));
    expect(screen.getByTestId("recovery.waiting")).toBeTruthy();

    // A reload keeps the request.
    view.unmount();
    const reloaded = page("/recovery");
    expect(await screen.findByTestId("recovery.waiting")).toBeTruthy();

    // 72 hours on (the service's clock): the next check finds it released.
    server.escrow!.now = releaseAt + 60;
    await user.click(screen.getByRole("button", { name: COPY.check_button }));
    const ready = await screen.findByTestId("recovery.ready", undefined, { timeout: 8000 });
    expect(screen.getByText(COPY.ready_body)).toBeTruthy();
    expect(await axe.run(reloaded.container, AXE)).toMatchObject({ violations: [] });
    await user.type(within(ready).getByLabelText("New password"), NEW_PASSWORD);
    await user.click(within(ready).getByRole("button", { name: COPY.finish_button }));

    expect(await screen.findByText("Password changed", undefined, { timeout: 15000 })).toBeTruthy();
    // Applied at once, and the family key was re-wrapped to the new login keys.
    const account = server.accounts.get(EMAIL)!;
    expect(account.staged).toBeUndefined();
    expect(server.families.get(familyId)!.wraps.get(userId)?.signer).toBe(userId);
    expect(server.escrowHold).toBeNull();
    expect(await loadRecoveryRequest()).toBeNull();
    expectNeverOnWire(server, NEW_PASSWORD, PASSWORD, phrase);
    for (const r of server.requests) expect(r.url).not.toContain(RESET_TOKEN);
  }, 60_000);

  it("says plainly when this server has no 72-hour recovery, and offers no start", async () => {
    server.escrow = null;
    const user = userEvent.setup();
    await openNoPhrase(user);
    expect(await screen.findByText(COPY.start_unavailable)).toBeTruthy();
    expect(screen.queryByRole("button", { name: COPY.start_button })).toBeNull();
  }, 30_000);

  it("shows the start refusal and the way to a new link", async () => {
    const user = userEvent.setup();
    await openNoPhrase(user);
    server.extra.set("/auth/recovery-escrow/start", () => new Response(JSON.stringify({ detail: { code: "recovery_escrow_refused", message: "x" } }), { status: 400, headers: { "content-type": "application/json" } }));
    await user.click(await screen.findByRole("button", { name: COPY.start_button }));
    expect(await screen.findByText(COPY.error_refused)).toBeTruthy();
    expect(screen.getAllByRole("link", { name: "Request a new reset link" }).length).toBeGreaterThan(0);
    // A refused start keeps nothing on this device.
    expect(await loadRecoveryRequest()).toBeNull();
  }, 30_000);

  it("shows nothing it does not hold", async () => {
    page("/recovery");
    expect(await screen.findByTestId("recovery.none")).toBeTruthy();
    expect(screen.getByText(COPY.none_title)).toBeTruthy();
  });

  it("forgets an ended request when the server says so", async () => {
    await startRecoveryEscrow({ email: EMAIL, resetToken: RESET_TOKEN });
    server.escrowHold!.closed = true;
    const user = userEvent.setup();
    page("/recovery");
    await user.click(await screen.findByRole("button", { name: COPY.check_button }));
    expect(await screen.findByTestId("recovery.closed")).toBeTruthy();
    expect(screen.getByText(COPY.closed_body)).toBeTruthy();
    expect(await loadRecoveryRequest()).toBeNull();
  });

  it("forgets a request on this device only after confirming, without cancelling it", async () => {
    await startRecoveryEscrow({ email: EMAIL, resetToken: RESET_TOKEN });
    const user = userEvent.setup();
    page("/recovery");
    await user.click(await screen.findByRole("button", { name: COPY.forget_button }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(COPY.forget_confirm)).toBeTruthy();
    expect(within(dialog).getByRole("heading", { name: COPY.forget_button })).toBeTruthy();
    await user.click(within(dialog).getByRole("button", { name: COPY.forget_confirm_button }));
    expect(await screen.findByTestId("recovery.none")).toBeTruthy();
    expect(await loadRecoveryRequest()).toBeNull();
    expect(server.escrowHold!.closed).toBe(false);
  });

  it("keeps a waiting request and the new device key when a start's answer is lost, and reuses that key on retry", async () => {
    const first = await startRecoveryEscrow({ email: EMAIL, resetToken: RESET_TOKEN });
    // The server opens the new hold, but its answer never arrives (a proxy's HTML 502).
    server.extra.set("/auth/recovery-escrow/start", async (body, request) => {
      server.extra.delete("/auth/recovery-escrow/start");
      await server.fetch(request.url, { method: "POST", body: JSON.stringify(body), headers: request.headers });
      return new Response("<html>bad gateway</html>", { status: 502, headers: { "content-type": "text/html" } });
    });
    const lost = await startRecoveryEscrow({ email: EMAIL, resetToken: RESET_TOKEN }).catch((e: unknown) => e);
    expect(lost).toBeInstanceOf(RecoveryStartUnconfirmed);
    expect((lost as Error).message).toBe(COPY.start_unconfirmed);
    // The confirmed request is untouched, and the unanswered start's key is kept as a draft.
    expect(await loadRecoveryRequest()).toEqual(first);
    expect(await hasUnconfirmedRecoveryStart()).toBe(true);
    const starts = () => server.requests.filter((r) => r.path === "/auth/recovery-escrow/start").map((r) => JSON.parse(r.body).pub_client_rec as string);
    const lastStart = () => starts()[starts().length - 1];
    const lostKey = lastStart();
    expect(lostKey).not.toBe(starts()[0]);
    expect(server.escrowHold!.hold_id).not.toBe(first.holdId);

    // A retry sends the same device key; once the server confirms, it replaces the earlier request.
    const second = await startRecoveryEscrow({ email: EMAIL, resetToken: RESET_TOKEN });
    expect(lastStart()).toBe(lostKey);
    expect(second.holdId).toBe(server.escrowHold!.hold_id);
    expect(await loadRecoveryRequest()).toEqual(second);
    expect(await hasUnconfirmedRecoveryStart()).toBe(false);
  });

  it("drops only the draft on DossierMD's own refusal, keeping a request already waiting", async () => {
    const first = await startRecoveryEscrow({ email: EMAIL, resetToken: RESET_TOKEN });
    server.extra.set("/auth/recovery-escrow/start", () => new Response(JSON.stringify({ detail: { code: "recovery_escrow_refused", message: "x" } }), { status: 400, headers: { "content-type": "application/json" } }));
    await expect(startRecoveryEscrow({ email: EMAIL, resetToken: RESET_TOKEN })).rejects.toMatchObject({ status: 400 });
    expect(await loadRecoveryRequest()).toEqual(first);
    expect(await hasUnconfirmedRecoveryStart()).toBe(false);
  });

  it("says the start couldn't be confirmed, in the reset flow and on the recovery page", async () => {
    const user = userEvent.setup();
    await openNoPhrase(user);
    server.extra.set("/auth/recovery-escrow/start", () => new Response("<html>timeout</html>", { status: 504, headers: { "content-type": "text/html" } }));
    await user.click(await screen.findByRole("button", { name: COPY.start_button }));
    expect(await screen.findByText(COPY.start_unconfirmed)).toBeTruthy();
    expect(screen.getAllByRole("link", { name: "Request a new reset link" }).length).toBeGreaterThan(0);
    cleanup();
    page("/recovery");
    expect(await screen.findByTestId("recovery.none")).toBeTruthy();
    expect(screen.getByTestId("recovery.unconfirmed").textContent).toBe(COPY.start_unconfirmed);
  }, 30_000);

  it("names a released key that fails the family's check as the key, not a phrase", async () => {
    // The recovery service hands back a key that is not this family's.
    server.escrow!.bundles = new Map([[familyId, crypto.getRandomValues(new Uint8Array(64))]]);
    // Started more than 72 hours ago, so this device's clock already says it is ready.
    server.escrow!.now = Math.floor(Date.now() / 1000) - 73 * 3600;
    const started = await startRecoveryEscrow({ email: EMAIL, resetToken: RESET_TOKEN });
    server.escrow!.now = started.releaseAt + 60;
    const user = userEvent.setup();
    page("/recovery");
    const ready = await screen.findByTestId("recovery.ready");
    await user.type(within(ready).getByLabelText("New password"), NEW_PASSWORD);
    await user.click(within(ready).getByRole("button", { name: COPY.finish_button }));
    expect(await screen.findByText(COPY.error_key_mismatch, undefined, { timeout: 15000 })).toBeTruthy();
    expect(screen.queryByText(RECOVERY_PHRASE_MISMATCH)).toBeNull();
  }, 30_000);

  it("checks the server's keys before asking for the release, so a refused check starts no grant", async () => {
    server.escrow!.now = Math.floor(Date.now() / 1000) - 73 * 3600;
    const started = await startRecoveryEscrow({ email: EMAIL, resetToken: RESET_TOKEN });
    server.escrow!.now = started.releaseAt + 60;
    server.extra.set("/auth/vault-epoch", () => new Response(JSON.stringify({ detail: "down" }), { status: 500, headers: { "content-type": "application/json" } }));
    server.requests.length = 0;
    const user = userEvent.setup();
    page("/recovery");
    const ready = await screen.findByTestId("recovery.ready");
    await user.type(within(ready).getByLabelText("New password"), NEW_PASSWORD);
    await user.click(within(ready).getByRole("button", { name: COPY.finish_button }));
    await waitFor(() => expect(server.requests.some((r) => r.path === "/auth/vault-epoch")).toBe(true));
    await waitFor(() => expect(within(ready).getByRole("button", { name: COPY.finish_button }).hasAttribute("disabled")).toBe(false));
    expect(server.requests.map((r) => r.path)).not.toContain("/auth/recovery-escrow/release");
    expect(server.escrowHold!.grant).toBeNull();
    expect(await loadRecoveryRequest()).toEqual(started);
  }, 30_000);

  it("points the sign-in page back to a waiting request", async () => {
    render(<MemoryRouter><RecoveryWaitingNotice /></MemoryRouter>);
    expect(screen.queryByTestId("recovery.signin")).toBeNull();
    cleanup();
    await startRecoveryEscrow({ email: EMAIL, resetToken: RESET_TOKEN });
    render(<MemoryRouter><RecoveryWaitingNotice /></MemoryRouter>);
    expect(await screen.findByText(COPY.signin_waiting)).toBeTruthy();
    expect(screen.getByRole("link", { name: COPY.signin_continue }).getAttribute("href")).toBe("/recovery");
  });
});
