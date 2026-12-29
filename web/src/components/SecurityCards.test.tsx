import { establishSession as saveTokens, storedSession, browserReply } from "@/lib/browserSession.apiTestSupport";
// Regression cover for the Security page on a degraded network: the password
// change and the recovery-phrase reissue on web.
//
// Changing the password bumps token_version, which kills the caller's own tokens too. The
// server now answers with a fresh pair; unless it is kept, the next call 401s, the refresh is
// rejected and the user is signed out moments after "Password changed".
//
// Reissue / password copy: both writes commit BEFORE they answer. When the answer is lost (no network, a
// timeout, a 5xx), the change may already have happened, so the card must not claim it failed.
// For a reissue that matters most: the old recovery phrase may already be dead, and the new one
// was only ever in the lost response.
//
// A sign-out the user asked for (a changed sign-in email, "Sign out everywhere") goes
// through AuthProvider.logout(), so it is not announced as one that happened to them.
//
// A reissued phrase is the only copy there will ever be, and it belongs to ONE unit. One
// that lands after a unit switch must not be shown under the other unit's card.
//
// The story harness (vitest.setup.ts) globally vi.mock()s "@/lib/api"; undo that so the real
// request() runs against a stubbed fetch.
import { vi } from "vitest";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));
vi.unmock("@/lib/api");
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), dismiss: vi.fn() } }));
// The real OPAQUE client, wrapped so a test can stand in for the server's half of the exchange
// (a valid KE2 needs the server's keys); unmocked calls run the real code.
vi.mock("@/lib/tnoCrypto", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/tnoCrypto")>();
  return {
    ...actual,
    opaqueClientFinishLogin: vi.fn(actual.opaqueClientFinishLogin),
    sealTier1ToRecovery: vi.fn(actual.sealTier1ToRecovery),
  };
});
// The recovery-copy steps of re-enabling escrow, wrapped so a test can make one fail or be
// cancelled; unmocked calls run the real code.
vi.mock("@/lib/vaultCustody", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/vaultCustody")>();
  return {
    ...actual,
    ensureServerKeysPinned: vi.fn(actual.ensureServerKeysPinned),
    verifyPinnedRecoveryKey: vi.fn(actual.verifyPinnedRecoveryKey),
    getUnlockedTier1ForEscrow: vi.fn(actual.getUnlockedTier1ForEscrow),
    buildSecretKeyRebind: vi.fn(actual.buildSecretKeyRebind),
  };
});
// The cards read the active unit (and the caller's role in it) from UnitProvider. Mutable so a
// test can switch units the way the top-bar switcher does (the card stays mounted).
const unit = vi.hoisted(() => ({ active: { id: "fam-1", role: "owner" } }));
const features = vi.hoisted(() => ({ publicApi: false, mcpConnector: false }));
vi.mock("@/lib/featureFlags", () => ({
  useFeatureFlags: () => () => features.publicApi,
  useOperatorFlag: () => (key: string) => key === "mcp_connector" && features.mcpConnector,
}));
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({
    activeUnit: unit.active,
    units: [
      { id: "fam-1", name: "Home", role: "owner" },
      { id: "fam-2", name: "Work", role: "owner" },
    ],
  }),
}));

import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, type Mock } from "vitest";
import { toast } from "sonner";
import {
  DevicesCard,
  EmailCard,
  EncryptionKeysCard,
  PasswordCard,
  RecoveryPhraseCard,
  STRICT_RECOVERY_LOCKED,
  STRICT_RECOVERY_UNAVAILABLE,
  ZeroKnowledgeCustodyCard,
} from "@/components/SecurityCards";
import { SESSION_ENDED_EVENT, ApiError, api, NetworkError, clearTokens, hasSession } from "@/lib/api";
import { SECRET_KEY_SAVED, SECRET_KEY_UNCONFIRMED } from "@/lib/authMessages";
import { b64uEncode, opaqueClientFinishLogin, sealTier1ToRecovery, wrapVaultToRecoveryKey, xwingKeygenDerand } from "@/lib/tnoCrypto";
import { buildSecretKeyRebind, getUnlockedTier1ForEscrow, verifyPinnedRecoveryKey } from "@/lib/vaultCustody";
import { createQueryClient } from "@/lib/queryClient";
import { RECOVERY_ESCROW_COPY } from "@/lib/recoveryEscrow";
import { clearUserFormatPreferences, formatDateTime, setUserFormatPreferences } from "@/lib/utils";
import { resetOfflineState } from "@/lib/offlineState";
import type { Me } from "@/lib/types";
import { AuthContext, AuthProvider } from "@/providers/AuthProvider";
import { PASSWORD_HINT, PASSWORD_LENGTH_MESSAGE } from "@/lib/authMessages";
import { changeOf, proofOf } from "@/test/passwordProof";

/** A DossierMD answer: JSON, errors included (anything else reads as an appliance's page). */
function jsonResp(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "STATUS_TEXT",
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => browserReply(body),
  } as unknown as Response;
}

const OLD = { access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer" };
const NEW = { access_token: "new-access", refresh_token: "new-refresh", token_type: "bearer" };

let fetchMock: ReturnType<typeof vi.fn>;
let sessionEnded: Mock<() => void>;

beforeEach(async () => {
  unit.active = { id: "fam-1", role: "owner" };
  features.publicApi = false;
  features.mcpConnector = false;
  resetOfflineState();
  await saveTokens(OLD);
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  sessionEnded = vi.fn<() => void>();
  window.addEventListener(SESSION_ENDED_EVENT, sessionEnded);
  vi.mocked(toast.success).mockClear();
  vi.mocked(toast.error).mockClear();
  vi.mocked(toast.warning).mockClear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  window.removeEventListener(SESSION_ENDED_EVENT, sessionEnded);
  clearTokens();
  vi.unstubAllGlobals();
  resetOfflineState();
});

let client: ReturnType<typeof createQueryClient>;
let view: ReturnType<typeof render>;
const wrap = (ui: ReactNode) => (
  <QueryClientProvider client={client}>
    <MemoryRouter>{ui}</MemoryRouter>
  </QueryClientProvider>
);
/** The reissue card beside the verify card, as the Security page lays them out. A fresh element
 *  each call: the mocked useUnit has no context to re-render through, so a reused element would
 *  let React skip the cards on rerender. */
const securityCards = () => (
  <>
    <RecoveryPhraseCard />
    <EncryptionKeysCard />
  </>
);

function renderCards(ui: ReactNode) {
  client = createQueryClient();
  view = render(wrap(ui));
  return userEvent.setup();
}

/** The password card of a signed-in person. */
const passwordCard = () => (
  <AuthContext.Provider value={{ user: { id: "u1", email: "ada@example.com" } } as never}><PasswordCard /></AuthContext.Provider>
);

/** Fill the password form and submit it. */
async function changePassword(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText("Current password"), "old-password-1");
  await user.type(screen.getByLabelText("New password"), "CorrectHorse12");
  await user.type(screen.getByLabelText("Confirm new password"), "CorrectHorse12");
  await user.click(screen.getByRole("button", { name: /change password/i }));
}

/** Render the Security page's reissue + verify cards and submit a reissue. */
async function reissue() {
  const user = renderCards(securityCards());
  await user.type(screen.getByLabelText("Confirm your password"), "old-password-1");
  await user.click(screen.getByRole("button", { name: /reissue recovery phrase/i }));
  return user;
}

/** Switch the active unit, as the top-bar switcher does: same mounted card, new unit. */
function switchUnit(id: string) {
  unit.active = { id, role: "owner" };
  view.rerender(wrap(securityCards()));
}

it.each(["reissue", "check"])("keeps a denied phrase %s scoped to its unit until explicit Retry", async (action) => {
  vi.useFakeTimers();
  const denied = jsonResp(429, { detail: "raw limit" });
  denied.headers.set("Retry-After", "120");
  fetchMock.mockResolvedValueOnce(denied);
  renderCards(securityCards());
  fireEvent.change(screen.getByLabelText("Confirm your password"), { target: { value: "retained-password" } });
  fireEvent.change(screen.getByLabelText("Check your recovery phrase"), { target: { value: "retained recovery phrase" } });
  const label = action === "reissue" ? "Reissue recovery phrase" : "Check";
  const alternative = action === "reissue" ? "Check" : "Reissue recovery phrase";
  await act(async () => fireEvent.click(screen.getByRole("button", { name: label })));
  expect(screen.getByText("Too many attempts. Try again in 2 minutes.").getAttribute("role")).toBe("alert");
  expect(screen.getByRole("button", { name: label })).toHaveProperty("disabled", true);
  expect(screen.getByRole("button", { name: alternative })).toHaveProperty("disabled", false);
  const field = screen.getByLabelText(action === "reissue" ? "Confirm your password" : "Check your recovery phrase");
  expect(field).toHaveProperty("value", action === "reissue" ? "retained-password" : "retained recovery phrase");
  fireEvent.change(field, { target: { value: "edited value" } });
  expect(screen.getByRole("button", { name: label })).toHaveProperty("disabled", true);
  switchUnit("fam-2");
  expect(screen.getByRole("button", { name: label })).toHaveProperty("disabled", false);
  expect(screen.queryByText("Too many attempts. Try again in 2 minutes.")).toBeNull();
  switchUnit("fam-1");
  expect(screen.getByRole("button", { name: label })).toHaveProperty("disabled", true);
  await act(async () => vi.advanceTimersByTimeAsync(120_000));
  expect(screen.getByRole("button", { name: "Retry" })).toHaveProperty("disabled", false);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it.each(["reissue", "check"])("treats security-store refusal as a phrase %s wait without claiming an unknown write", async (action) => {
  fetchMock.mockResolvedValueOnce(jsonResp(503, { detail: { code: "security_store_unavailable" } }));
  renderCards(securityCards());
  fireEvent.change(screen.getByLabelText("Confirm your password"), { target: { value: "retained-password" } });
  fireEvent.change(screen.getByLabelText("Check your recovery phrase"), { target: { value: "retained recovery phrase" } });
  const label = action === "reissue" ? "Reissue recovery phrase" : "Check";
  fireEvent.click(screen.getByRole("button", { name: label }));
  expect(await screen.findByText("Sign-in checks are temporarily unavailable. Try again in 5 seconds.")).toBeTruthy();
  expect(screen.getByRole("button", { name: label })).toHaveProperty("disabled", true);
  expect(screen.queryByText(/previous phrase may no longer work/)).toBeNull();
  expect(toast.error).not.toHaveBeenCalled();
});

describe("EncryptionKeysCard", () => {
  it("explains audited service access and last-resort recovery", async () => {
    renderCards(<EncryptionKeysCard />);
    expect(screen.getByText("Your medical data is encrypted with a key unique to your family. DossierMD's service can decrypt data to run features you use. Access goes through an audited boundary. Keep-private items are excluded from sharing and the assistant. Your recovery phrase is a last-resort way to restore access.")).toBeTruthy();
    expect(screen.getByLabelText("Check your recovery phrase")).toBeTruthy();
  });

  const PHRASE = "anchor autumn beacon birch breeze canyon cedar cipher cobalt coral crystal dawn delta ember falcon fjord forest glacier granite harbor horizon ivory jasper lantern";

  async function checkPhrase(typed: string) {
    renderCards(<EncryptionKeysCard />);
    fireEvent.change(screen.getByLabelText("Check your recovery phrase"), { target: { value: typed } });
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    return (await screen.findByText(/^[✓✗]/, {}, { timeout: 15_000 })).textContent;
  }

  const vaultKey = (fill: number) => b64uEncode(xwingKeygenDerand(new Uint8Array(32).fill(fill)).publicKey);

  it.each([
    ["the right phrase", PHRASE, 7, "✓ That's the correct phrase — it unlocks this family's key."],
    ["a wrong phrase", PHRASE.replace("anchor", "zircon"), 7, "✗ That phrase doesn't match this family. Check for a mistyped or missing word."],
    // The wrap opens, but its bundle is not the one behind the family's published vault key.
    ["a stale wrap", PHRASE, 8, "✗ That phrase doesn't match this family. Check for a mistyped or missing word."],
  ])("checks a zero-standing-key family's phrase on the device and never sends it (%s)", async (_case, typed, vaultFill, shown) => {
    const wrapped = await wrapVaultToRecoveryKey({ recoveryKey: PHRASE, familyId: "fam-1", bundle128: new Uint8Array(128).fill(7) });
    fetchMock.mockResolvedValueOnce(jsonResp(200, { recovery_wrapped: b64uEncode(wrapped), pub_vault: vaultKey(vaultFill) }));
    expect(await checkPhrase(typed)).toBe(shown);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(new URL(url, "https://example.com").pathname).toMatch(/\/units\/fam-1\/recovery-phrase\/wrap$/);
    expect(init?.method ?? "GET").toBe("GET");
    expect(JSON.stringify(fetchMock.mock.calls)).not.toContain("anchor autumn");
  }, 30_000);
});

describe("PasswordCard", () => {
  // The server never sees the password, so its length is checked here and nothing is sent.
  it("refuses a short new password on the device and keeps the form and session", async () => {
    const originalSession = storedSession();
    const user = renderCards(passwordCard());
    expect(document.getElementById(screen.getByLabelText("New password").getAttribute("aria-describedby") ?? "")?.textContent).toBe(PASSWORD_HINT);
    await user.type(screen.getByLabelText("Current password"), "old-password-1");
    const password = screen.getByLabelText("New password");
    await user.type(password, "short");
    await user.type(screen.getByLabelText("Confirm new password"), "short");
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect((await screen.findByRole("alert")).textContent).toBe(PASSWORD_LENGTH_MESSAGE);
    expect(document.activeElement).toBe(password);
    expect(document.getElementById(password.getAttribute("aria-describedby") ?? "")?.textContent).toBe(PASSWORD_LENGTH_MESSAGE);
    expect(password.hasAttribute("minLength")).toBe(false);
    expect(password).toHaveProperty("value", "short");
    expect(screen.getByLabelText("Current password")).toHaveProperty("value", "old-password-1");
    expect(storedSession()).toEqual(originalSession);
    expect(localStorage.getItem("mm-tokens")).toBeNull();
    expect(sessionEnded).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
    for (const field of [password, screen.getByLabelText("Confirm new password")]) {
      await user.clear(field);
      await user.type(field, "CorrectHorse12");
    }
    fetchMock.mockResolvedValueOnce(jsonResp(200, NEW));
    await user.click(screen.getByRole("button", { name: "Change password" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Password changed"));
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toMatchObject(changeOf("old-password-1", "CorrectHorse12"));
  });
  it("aPasswordChangeKeepsTheSameUserSignedIn", async () => {
    fetchMock.mockResolvedValueOnce(jsonResp(200, NEW));
    const user = renderCards(passwordCard());
    await changePassword(user);
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Password changed"));

    // The pair the server minted replaced the one the bump revoked...
    expect(storedSession()).toMatchObject({ access_token: NEW.access_token });
    expect(hasSession()).toBe(true);
    expect(sessionEnded).not.toHaveBeenCalled();
    // ...so the next call goes out with it, not with the dead token.
    fetchMock.mockResolvedValueOnce(jsonResp(200, { enabled: false }));
    await api.twofaStatus();
    const headers = fetchMock.mock.calls[1][1].headers as Record<string, string>;
    expect(headers.authorization).toBe("Bearer new-access");
  });

  it("aLostPasswordChangeResponseIsNotReportedAsAFailure", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const user = renderCards(passwordCard());
    await changePassword(user);
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));

    const message = vi.mocked(toast.error).mock.calls[0][0] as string;
    // The change may have gone through before the answer was lost: say so, and say what to do.
    expect(message).toMatch(/couldn.t confirm/i);
    expect(message).toMatch(/sign in with your new password/i);
    expect(message).not.toMatch(/could not change password/i);
    expect(hasSession()).toBe(true);
  });

  it("recoversTheSessionAChangeWithALostAnswerIssued", async () => {
    // The 401 is what the replaced session gets once the change went through: never a sign-out.
    for (const lost of [() => Promise.reject(new TypeError("Failed to fetch")), () => Promise.resolve(jsonResp(401, { detail: "session expired" }))]) {
      vi.mocked(toast.success).mockClear(); fetchMock.mockReset();
      fetchMock.mockImplementationOnce(lost).mockResolvedValueOnce(jsonResp(200, { ...NEW, session_id: crypto.randomUUID() }));
      const user = renderCards(passwordCard());
      await changePassword(user);
      await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Password changed"));
      const [change, recovery] = fetchMock.mock.calls.map((c) => JSON.parse(c[1].body));
      expect(fetchMock.mock.calls[1][0]).toMatch(/\/auth\/refresh$/);
      expect(recovery.change_id).toBe(change.change_id);
      expect(recovery).not.toHaveProperty("new_password");
      expect(storedSession()).toMatchObject({ access_token: NEW.access_token });
      expect(sessionEnded).not.toHaveBeenCalled();
      cleanup();
    }
  });

  it("aWrongCurrentPasswordIsAnAnswerAndKeepsTheSession", async () => {
    fetchMock.mockResolvedValueOnce(jsonResp(403, { detail: "current password is incorrect" }));
    const user = renderCards(passwordCard());
    await changePassword(user);
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("current password is incorrect"));

    expect(hasSession()).toBe(true);
    expect(sessionEnded).not.toHaveBeenCalled();
  });
});

describe("RecoveryPhraseCard", () => {
  it("aLostReissueResponseSaysTheOldPhraseMayNoLongerWork", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await reissue();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/couldn.t confirm/i);
    expect(alert.textContent).toMatch(/previous phrase may no longer work/i);
    // "Could not reissue" is the claim that is false when the server committed first.
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("aServerErrorOnReissueIsUnconfirmedToo", async () => {
    fetchMock.mockResolvedValueOnce(jsonResp(500, { detail: "Internal Server Error" }));
    await reissue();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/previous phrase may no longer work/i);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("theNoticeLeadsToTheVerifyField", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const user = await reissue();

    await user.click(await screen.findByRole("button", { name: /verify it below/i }));
    expect(document.activeElement).toBe(screen.getByLabelText("Check your recovery phrase"));
  });

  it("aRetryThatLandsShowsTheNewPhraseAndDropsTheNotice", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const user = await reissue();
    await screen.findByRole("alert");

    // The password is kept for the retry; a reissue that lands mints a phrase that works.
    fetchMock.mockResolvedValueOnce(jsonResp(200, { recovery_phrase: "alpha bravo charlie" }));
    await user.click(screen.getByRole("button", { name: /reissue recovery phrase/i }));
    await screen.findByText("charlie");
    expect(screen.queryByText(/may no longer work/i)).toBeNull();
  });

  // The notice is about the LOST attempt, which a later refusal says nothing about: the server
  // checks the rate limit and then the password before it touches the key, so a retry's 403/429
  // only means the retry changed nothing. Clearing the notice on it left a user holding no new
  // phrase and nothing saying the old one may be dead.
  it("aWrongPasswordOnTheRetryKeepsTheNotice", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const user = await reissue();
    await screen.findByRole("alert");

    fetchMock.mockResolvedValueOnce(jsonResp(403, { detail: "current password is incorrect" }));
    await user.click(screen.getByRole("button", { name: /reissue recovery phrase/i }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("current password is incorrect"));
    expect(screen.getByRole("alert").textContent).toMatch(/previous phrase may no longer work/i);
  });

  it("aRateLimitedRetryKeepsTheNotice", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const user = await reissue();
    await screen.findByRole("alert");

    fetchMock.mockResolvedValueOnce(jsonResp(429, { detail: "Too many requests" }));
    await user.click(screen.getByRole("button", { name: /reissue recovery phrase/i }));
    expect(await screen.findByText("Too many attempts. Try again in 1 minute.")).toBeTruthy();
    expect(screen.getByText(/previous phrase may no longer work/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: /reissue recovery phrase/i })).toHaveProperty("disabled", true);
  });

  // The notice is about ONE unit's phrase. Left up after a switch, its "verify it below" checked
  // the other unit's phrase and its "reissue again" would have voided that one.
  it("theNoticeStaysWithTheUnitItWasRaisedFor", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await reissue();
    await screen.findByRole("alert");

    switchUnit("fam-2");
    expect(screen.queryByText(/may no longer work/i)).toBeNull();
    switchUnit("fam-1");
    expect(screen.getByRole("alert").textContent).toMatch(/previous phrase may no longer work/i);
  });

  it("aWrongPasswordSaysNothingChanged", async () => {
    fetchMock.mockResolvedValueOnce(jsonResp(403, { detail: "current password is incorrect" }));
    await reissue();

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("current password is incorrect"));
    // The server refused before touching the key: the old phrase is fine, so don't alarm anyone.
    expect(screen.queryByText(/may no longer work/i)).toBeNull();
    expect(hasSession()).toBe(true);
  });
});

describe("RecoveryPhraseCard across units", () => {
  /** A reissue whose answer is held back until the test lets it land. */
  function deferredReissue() {
    let land!: (phrase: string) => void;
    fetchMock.mockReturnValueOnce(
      new Promise<Response>((resolve) => {
        land = (phrase) => resolve(jsonResp(200, { recovery_phrase: phrase }));
      }),
    );
    return (phrase: string) => land(phrase);
  }

  it("aPhraseThatLandsAfterAUnitSwitchIsNotShownUnderTheOtherUnit", async () => {
    const land = deferredReissue();
    await reissue(); // for fam-1 ("Home")

    switchUnit("fam-2");
    land("alpha bravo charlie");

    // Work's card says Home's phrase is waiting, and does NOT show it as if it were Work's.
    const waiting = await screen.findByText(/is ready/);
    expect(waiting.getAttribute("role")).toBe("status");
    expect(waiting.textContent).toBe(
      "A new recovery phrase for Home is ready — switch back to it to write it down.",
    );
    expect(screen.queryByText("charlie")).toBeNull();

    switchUnit("fam-1");
    expect(screen.getByText("charlie")).toBeTruthy();
    expect(screen.queryByText(/is ready/)).toBeNull();
  });

  it("aSecondUnitsReissueDoesNotOverwriteTheFirstPhrase", async () => {
    const landHome = deferredReissue();
    const user = await reissue(); // for fam-1 ("Home")
    switchUnit("fam-2");
    landHome("alpha bravo charlie");
    await screen.findByText(/is ready/);

    // Work reissues too while Home's phrase is still unacknowledged.
    fetchMock.mockResolvedValueOnce(jsonResp(200, { recovery_phrase: "delta echo foxtrot" }));
    await user.type(screen.getByLabelText("Confirm your password"), "old-password-1");
    await user.click(screen.getByRole("button", { name: /reissue recovery phrase/i }));
    await screen.findByText("foxtrot");
    expect(screen.queryByText("charlie")).toBeNull();

    switchUnit("fam-1");
    expect(screen.getByText("charlie")).toBeTruthy();
    expect(screen.queryByText("foxtrot")).toBeNull();
    switchUnit("fam-2");
    expect(screen.getByText("foxtrot")).toBeTruthy();
    expect(screen.queryByText("charlie")).toBeNull();
  });
});

describe("voluntary sign-outs", () => {
  let assign: Mock<(url: string) => void>;

  beforeEach(async () => {
    assign = vi.fn<(url: string) => void>();
    vi.stubGlobal("location", { ...window.location, assign });
    // AuthProvider loads /me on mount; the card's own write and logout()'s best-effort POST
    // answer by path.
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith("/me")) return jsonResp(200, { id: "usr_1", email: "a@example.com" });
      if (url.endsWith("/auth/change-email")) return jsonResp(204, null);
      if (url.endsWith("/me/devices/revoke-all")) return jsonResp(204, null);
      if (url.endsWith("/me/devices")) return jsonResp(200, []);
      if (url.endsWith("/auth/logout")) return jsonResp(204, null);
      throw new Error(`unexpected fetch ${url}`);
    });
  });

  it("aChangedEmailSignsOutWithoutTheInvoluntaryToast", async () => {
    const user = renderCards(
      <AuthProvider>
        <EmailCard />
      </AuthProvider>,
    );
    await user.type(screen.getByLabelText("New email address"), "new@example.com");
    await user.type(screen.getByLabelText("Current password"), "old-password-1");
    await user.click(screen.getByRole("button", { name: /change email/i }));

    await waitFor(() => expect(assign).toHaveBeenCalledWith("/login"));
    expect(hasSession()).toBe(false);
    expect(toast.warning).not.toHaveBeenCalled();
  });

  it("signOutEverywhereSignsOutWithoutTheInvoluntaryToast", async () => {
    const user = renderCards(
      <AuthProvider>
        <DevicesCard />
      </AuthProvider>,
    );
    await user.click(await screen.findByRole("button", { name: "Sign out everywhere" }));
    const dialog = await screen.findByRole("dialog");
    const confirm = [...dialog.querySelectorAll("button")].find(
      (b) => b.textContent === "Sign out everywhere",
    )!;
    await user.click(confirm);

    await waitFor(() => expect(assign).toHaveBeenCalledWith("/login"));
    expect(hasSession()).toBe(false);
    expect(toast.warning).not.toHaveBeenCalled();
  });
});

describe("EmailCard verification", () => {
  let account: Me;
  let assign: Mock<(url: string) => void>;
  let changeResponse: Response;
  let confirmResponse: Response | null;
  let cancelResponse: Response | null;

  beforeEach(async () => {
    account = {
      id: "usr_1", email: "a@example.com", email_status: "unverified", pending_email: null,
      display_name: "Ada", is_superuser: false, is_demo: false, country: null, timezone: null,
      temperature_unit: null, unit_system: null, hidden_features: [], favorite_hubs: [],
      disclaimer_acknowledged_at: null, onboarding: {}, units: [],
    };
    assign = vi.fn<(url: string) => void>();
    vi.stubGlobal("location", { ...window.location, assign });
    changeResponse = jsonResp(202, { status: "verification_sent", pending_email: "new@example.com" });
    confirmResponse = null;
    cancelResponse = null;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/me")) return jsonResp(200, { ...account });
      if (url.endsWith("/auth/change-email") && init?.method === "DELETE") {
        if (cancelResponse) return cancelResponse;
        account.pending_email = null;
        return jsonResp(204, null);
      }
      if (url.endsWith("/auth/change-email")) {
        if (changeResponse.status === 202) account.pending_email = (await changeResponse.json()).pending_email;
        return changeResponse;
      }
      if (url.endsWith("/auth/email/verify") || url.endsWith("/auth/email/resend")) {
        if (url.endsWith("/auth/email/verify")) account.pending_email = null;
        return jsonResp(202, { status: "verification_sent" });
      }
      if (url.endsWith("/auth/email/confirm")) {
        if (confirmResponse) return confirmResponse;
        account.email_status = "verified";
        return jsonResp(204, null);
      }
      if (url.endsWith("/auth/logout")) return jsonResp(204, null);
      throw new Error(`unexpected fetch ${url}`);
    });
  });

  afterEach(() => vi.restoreAllMocks());

  async function openCard() {
    const user = renderCards(<AuthProvider><EmailCard /></AuthProvider>);
    await screen.findByText("a@example.com");
    return user;
  }

  async function requestChange(user: ReturnType<typeof userEvent.setup>) {
    await user.type(screen.getByLabelText("New email address"), "new@example.com");
    await user.type(screen.getByLabelText("Current password"), "old-password-1");
    await user.click(screen.getByRole("button", { name: "Change email" }));
  }

  async function enterCode(user: ReturnType<typeof userEvent.setup>) {
    await user.type(await screen.findByRole("textbox", { name: "6-digit code" }), "012 345");
    await user.click(screen.getByRole("button", { name: "Continue" }));
  }

  function paths() {
    return fetchMock.mock.calls.map(([url]) => new URL(url, "https://example.com").pathname.replace(/^\/api/, ""));
  }

  it("replaces pending B with C, refreshes on back, and confirms without naming a stale address", async () => {
    account.pending_email = "b@example.com";
    changeResponse = jsonResp(202, { status: "verification_sent", pending_email: "c@example.com" });
    const user = await openCard();
    await requestChange(user);
    await screen.findByText("If this address can be used, we sent a 6-digit code to c@example.com.");
    await user.click(screen.getByRole("button", { name: "Use a different email" }));

    await screen.findByText("Waiting for confirmation: c@example.com");
    expect(screen.queryByText("Waiting for confirmation: b@example.com")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Enter code" }));
    await screen.findByText("If this address can be used, we sent a 6-digit code to c@example.com.");
    await enterCode(user);
    await waitFor(() => expect(assign).toHaveBeenCalledWith("/login"));
    expect(toast.success).toHaveBeenCalledWith("Email changed — sign in with your new address.");
    expect(toast.success).not.toHaveBeenCalledWith("Email changed. Sign in with b@example.com.");
  });

  it("clears a superseded pending change after starting verification and going back", async () => {
    account.pending_email = "b@example.com";
    const user = await openCard();
    await user.click(screen.getByRole("button", { name: "Verify" }));
    await screen.findByRole("textbox", { name: "6-digit code" });
    await user.click(screen.getByRole("button", { name: "Back" }));

    await waitFor(() => expect(screen.queryByText("Waiting for confirmation: b@example.com")).toBeNull());
    expect(screen.queryByRole("button", { name: "Enter code" })).toBeNull();
    expect(paths().filter((path) => path === "/me")).toHaveLength(3);
  });

  it("reconciles the code step with a replacement pending address after resend", async () => {
    account.pending_email = "b@example.com";
    const user = await openCard();
    await user.click(screen.getByRole("button", { name: "Enter code" }));
    await user.type(screen.getByRole("textbox", { name: "6-digit code" }), "012345");
    account.pending_email = "c@example.com";
    await user.click(screen.getByRole("button", { name: "Didn't get it? Resend" }));

    await screen.findByText("If this address can be used, we sent a 6-digit code to c@example.com.");
    expect(screen.getByRole("textbox", { name: "6-digit code" })).toHaveProperty("value", "");
    expect(screen.queryByText("If this address can be used, we sent a 6-digit code to b@example.com.")).toBeNull();
  });

  it.each([
    ["verified", "Verified"],
    ["unverified", "Unverified"],
    ["unchecked", null],
  ] as const)("shows the %s badge state and its Verify action", async (status, badge) => {
    account.email_status = status;
    await openCard();
    if (badge) expect(screen.getByText(badge)).toBeTruthy();
    else {
      expect(screen.queryByText("Verified")).toBeNull();
      expect(screen.queryByText("Unverified")).toBeNull();
    }
    expect(!!screen.queryByRole("button", { name: "Verify" })).toBe(status === "unverified");
  });

  it("starts verification, confirms the code, and refetches me without signing out", async () => {
    const user = await openCard();
    await user.click(screen.getByRole("button", { name: "Verify" }));
    expect(await screen.findByText("We sent a 6-digit code to a@example.com.")).toBeTruthy();
    await enterCode(user);

    await screen.findByText("Verified");
    expect(paths()).toEqual(["/me", "/auth/email/verify", "/me", "/auth/email/confirm", "/me"]);
    const confirm = fetchMock.mock.calls.find(([url]) => url.endsWith("/auth/email/confirm"))!;
    expect(JSON.parse(confirm[1].body)).toEqual({ code: "012345" });
    expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
    expect(hasSession()).toBe(true);
    expect(assign).not.toHaveBeenCalled();
    expect(toast.warning).not.toHaveBeenCalled();
  });

  it("keeps a 202 email change signed in until code confirmation then uses voluntary sign-out", async () => {
    const user = await openCard();
    await requestChange(user);
    expect(await screen.findByText("If this address can be used, we sent a 6-digit code to new@example.com.")).toBeTruthy();
    expect(screen.queryByLabelText("New email address")).toBeNull();
    expect(hasSession()).toBe(true);
    expect(assign).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
    const change = fetchMock.mock.calls.find(([url]) => url.endsWith("/auth/change-email"))!;
    expect(JSON.parse(change[1].body)).toEqual({ new_email: "new@example.com", current_password: "", opaque_rebind: "record under new@example.com", ...proofOf("old-password-1") });
    await enterCode(user);

    await waitFor(() => expect(assign).toHaveBeenCalledWith("/login"));
    expect(toast.success).toHaveBeenCalledWith("Email changed — sign in with your new address.");
    expect(hasSession()).toBe(false);
    expect(paths()).toEqual(["/me", "/auth/change-email", "/me", "/auth/email/confirm", "/auth/logout"]);
    expect(toast.warning).not.toHaveBeenCalled();
  });

  it("preserves immediate sign-out and its message for a 204 email change", async () => {
    changeResponse = jsonResp(204, null);
    const user = await openCard();
    await requestChange(user);

    await waitFor(() => expect(assign).toHaveBeenCalledWith("/login"));
    expect(toast.success).toHaveBeenCalledWith("Email changed — sign in with your new address.");
    expect(hasSession()).toBe(false);
    expect(paths()).toEqual(["/me", "/auth/change-email", "/auth/logout"]);
    expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
    expect(toast.warning).not.toHaveBeenCalled();
  });

  it("shows a pending change and resends without changing the current address or signing out", async () => {
    account.pending_email = "waiting@example.com";
    const user = await openCard();
    expect(screen.getByText("Waiting for confirmation: waiting@example.com")).toBeTruthy();
    expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Didn't get it? Resend" }));

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Sent."));
    expect(paths()).toEqual(["/me", "/auth/email/resend", "/me"]);
    expect(screen.getByText("a@example.com")).toBeTruthy();
    expect(hasSession()).toBe(true);
  });

  it("cancels a pending change and stays signed in", async () => {
    account.pending_email = "waiting@example.com";
    const user = await openCard();
    await user.click(screen.getByRole("button", { name: "Cancel change" }));

    await waitFor(() => expect(screen.queryByText("Waiting for confirmation: waiting@example.com")).toBeNull());
    expect(toast.success).toHaveBeenCalledWith("Email change cancelled.");
    expect(paths()).toEqual(["/me", "/auth/change-email", "/me"]);
    expect(screen.getByText("a@example.com")).toBeTruthy();
    expect(hasSession()).toBe(true);
  });

  it("keeps the pending change when the cancel fails", async () => {
    account.pending_email = "waiting@example.com";
    cancelResponse = jsonResp(429, { detail: { code: "rate_limited", retry_after_seconds: 60 } });
    const user = await openCard();
    await user.click(screen.getByRole("button", { name: "Cancel change" }));

    await screen.findByText(/Too many attempts/);
    expect(screen.getByText("Waiting for confirmation: waiting@example.com")).toBeTruthy();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("opens a persisted pending change and signs out after its code is confirmed", async () => {
    account.pending_email = "waiting@example.com";
    const user = await openCard();
    await user.click(screen.getByRole("button", { name: "Enter code" }));
    expect(await screen.findByText("If this address can be used, we sent a 6-digit code to waiting@example.com.")).toBeTruthy();
    expect(screen.queryByText("Waiting for confirmation: waiting@example.com")).toBeNull();
    await enterCode(user);

    await waitFor(() => expect(assign).toHaveBeenCalledWith("/login"));
    expect(toast.success).toHaveBeenCalledWith("Email changed — sign in with your new address.");
    expect(hasSession()).toBe(false);
    expect(paths()).toEqual(["/me", "/auth/email/confirm", "/auth/logout"]);
  });

  it.each([
    ["code_invalid", "Invalid code", "That code is wrong or has expired."],
    ["email_unavailable", "That address can no longer be used. Try a different one.", "That address can no longer be used. Try a different one."],
  ])("keeps the change code step open and shows the shared %s error", async (code, message, copy) => {
    confirmResponse = jsonResp(400, { detail: { code, message } });
    const user = await openCard();
    await requestChange(user);
    await enterCode(user);

    expect((await screen.findByRole("alert")).textContent).toBe(copy);
    expect(screen.getByRole("textbox", { name: "6-digit code" })).toHaveProperty("value", "012 345");
    expect(hasSession()).toBe(true);
    expect(assign).not.toHaveBeenCalled();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("returns to the change form after an unavailable address so a different address can be requested", async () => {
    vi.spyOn(api, "confirmEmail").mockRejectedValueOnce(new ApiError(400, "email_unavailable", {
      code: "email_unavailable", message: "That address can no longer be used. Try a different one.",
    }));
    const changeEmail = vi.spyOn(api, "changeEmail");
    const user = await openCard();
    await requestChange(user);
    await enterCode(user);

    expect((await screen.findByRole("alert")).textContent).toBe("That address can no longer be used. Try a different one.");
    await user.click(screen.getByRole("button", { name: "Use a different email" }));
    expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    const email = screen.getByLabelText("New email address");
    const password = screen.getByLabelText("Current password");
    expect(password).toHaveProperty("value", "");
    await user.clear(email);
    await user.type(email, "different@example.com");
    await user.type(password, "old-password-1");
    changeResponse = jsonResp(202, { status: "verification_sent", pending_email: "different@example.com" });
    await user.click(screen.getByRole("button", { name: "Change email" }));

    expect(await screen.findByText("If this address can be used, we sent a 6-digit code to different@example.com.")).toBeTruthy();
    expect(changeEmail).toHaveBeenLastCalledWith("different@example.com", "", expect.objectContaining(proofOf("old-password-1")));
    const changes = fetchMock.mock.calls.filter(([url]) => url.endsWith("/auth/change-email"));
    expect(changes).toHaveLength(2);
    expect(JSON.parse(changes[1][1].body)).toEqual({ new_email: "different@example.com", current_password: "", opaque_rebind: "record under different@example.com", ...proofOf("old-password-1") });
    expect(hasSession()).toBe(true);
    expect(assign).not.toHaveBeenCalled();
  });

  it("closes the current-address code step when going back without confirming or signing out", async () => {
    const user = await openCard();
    await user.click(screen.getByRole("button", { name: "Verify" }));
    await screen.findByRole("textbox", { name: "6-digit code" });
    await user.click(screen.getByRole("button", { name: "Back" }));

    expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
    expect(screen.getByRole("button", { name: "Verify" })).toBeTruthy();
    expect(screen.getByLabelText("New email address")).toBeTruthy();
    expect(paths()).toEqual(["/me", "/auth/email/verify", "/me", "/me"]);
    expect(hasSession()).toBe(true);
    expect(assign).not.toHaveBeenCalled();
  });

  it.each(["verify", "change"])("uses account-security copy when %s confirmation fails without a code error", async (purpose) => {
    confirmResponse = jsonResp(500, { detail: "server detail" });
    const user = await openCard();
    if (purpose === "change") await requestChange(user);
    else await user.click(screen.getByRole("button", { name: "Verify" }));
    await enterCode(user);

    expect((await screen.findByRole("alert")).textContent).toBe("Couldn't confirm the code. Try again.");
    expect(hasSession()).toBe(true);
    expect(assign).not.toHaveBeenCalled();
  });

  it.each(["verify", "change"])("uses account-security copy when %s resend fails without a code error", async (purpose) => {
    const user = await openCard();
    if (purpose === "change") await requestChange(user);
    else await user.click(screen.getByRole("button", { name: "Verify" }));
    const resend = await screen.findByRole("button", { name: "Didn't get it? Resend" });
    fetchMock.mockResolvedValueOnce(jsonResp(500, { detail: "server detail" }));
    await user.click(resend);

    expect((await screen.findByRole("alert")).textContent).toBe("Couldn't send a new code. Try again.");
    expect(resend).toHaveProperty("disabled", true);
    expect(screen.queryByRole("status")).toBeNull();
    expect(hasSession()).toBe(true);
    expect(assign).not.toHaveBeenCalled();
  });

  it("resends the current verification using the shared code step", async () => {
    const user = await openCard();
    await user.click(screen.getByRole("button", { name: "Verify" }));
    await user.click(await screen.findByRole("button", { name: "Didn't get it? Resend" }));

    expect((await screen.findByRole("status")).textContent).toBe("Sent.");
    expect(paths()).toEqual(["/me", "/auth/email/verify", "/me", "/auth/email/resend", "/me"]);
    expect(hasSession()).toBe(true);
  });

  it("keeps the form and session when starting a change is refused", async () => {
    changeResponse = jsonResp(403, { detail: "current password is incorrect" });
    const user = await openCard();
    await requestChange(user);

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("current password is incorrect"));
    expect(screen.getByLabelText("New email address")).toHaveProperty("value", "new@example.com");
    expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
    expect(hasSession()).toBe(true);
    expect(assign).not.toHaveBeenCalled();
  });
});

describe("DevicesCard provenance", () => {
  it("shows verified source copy and hides historic addresses while retaining sign-out", async () => {
    const rows = [
      { id: "direct", last_ip: "203.0.113.7", ip_source: "direct", current: true },
      { id: "unavailable", last_ip: null, ip_source: "unavailable", current: false },
      { id: "historic", last_ip: "172.18.0.9", current: false },
      { id: "future", last_ip: "172.18.0.9", ip_source: "future-source", current: false },
    ].map((row) => ({ label: row.id, platform: "web", created_at: "2026-10-01T10:00:00Z", last_seen_at: "2026-10-17T10:00:00Z", ...row }));
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith("/me")) return jsonResp(200, { id: "usr_1", email: "a@example.com" });
      if (url.endsWith("/me/devices")) return jsonResp(200, rows);
      throw new Error(`unexpected fetch ${url}`);
    });
    renderCards(<AuthProvider><DevicesCard /></AuthProvider>);
    await screen.findByText("This device");
    const details = [...document.querySelectorAll("li")].map((node) => node.querySelector("div.text-xs p:last-child")?.textContent);
    expect(details).toEqual(["IP 203.0.113.7", "IP unavailable", "IP unavailable", "IP unavailable"]);
    expect(document.body.textContent).not.toContain("172.18.0.9");
    expect(screen.getAllByRole("button", { name: /^Sign out (?!everywhere)/ })).toHaveLength(3);
    expect(screen.getByRole("button", { name: "Sign out everywhere" })).toBeDefined();
  });
});

describe("DevicesCard AI-assistant sign-out note", () => {
  const note = "AI assistants stay connected. Disconnect them on the AI assistants page.";

  beforeEach(() => {
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith("/me")) return jsonResp(200, { id: "usr_1", email: "a@example.com" });
      if (url.endsWith("/me/devices")) return jsonResp(200, []);
      if (url.endsWith("/auth/refresh")) return jsonResp(401, { detail: "Session expired" });
      throw new Error(`unexpected fetch ${url}`);
    });
  });

  it.each([true, false])("says assistants stay connected only while the connector is on (%s)", async (on) => {
    features.mcpConnector = on;
    const user = renderCards(<AuthProvider><DevicesCard /></AuthProvider>);
    await user.click(await screen.findByRole("button", { name: "Sign out everywhere" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent?.includes(note)).toBe(on);
  });
});

describe("DevicesCard API-key sign-out note", () => {
  const note = "This doesn't revoke your API keys — you can revoke them in Settings.";
  const key = { id: "key-1", name: "Script", revoked_at: null, expires_at: null };
  let keys: unknown[];
  let failure: Response | Error | undefined;

  beforeEach(async () => {
    features.publicApi = true;
    keys = [];
    failure = undefined;
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith("/me")) return jsonResp(200, { id: "usr_1", email: "a@example.com" });
      if (url.endsWith("/me/devices")) return jsonResp(200, []);
      if (url.endsWith("/auth/refresh")) return jsonResp(401, { detail: "Session expired" });
      if (url.endsWith("/me/api-tokens")) {
        if (failure instanceof Error) throw failure;
        return failure ?? jsonResp(200, keys);
      }
      throw new Error(`unexpected fetch ${url}`);
    });
  });

  async function open() {
    const user = renderCards(<AuthProvider><DevicesCard /></AuthProvider>);
    await user.click(await screen.findByRole("button", { name: "Sign out everywhere" }));
    return screen.findByRole("dialog");
  }

  it.each([null, "2999-01-01T00:00:00Z"])("mentions a live key expiring %s", async (expires_at) => {
    keys = [{ ...key, expires_at }];
    const dialog = await open();
    await waitFor(() => expect(dialog.textContent).toContain(note));
  });

  it.each([
    ["no keys", []],
    ["revoked keys", [{ ...key, revoked_at: "2026-01-01T00:00:00Z" }]],
    ["expired keys", [{ ...key, expires_at: "2000-01-01T00:00:00Z" }]],
  ])("omits the note with %s", async (_label, rows) => {
    keys = rows;
    const dialog = await open();
    await waitFor(() => expect(client.getQueryCache().find({ queryKey: ["api-tokens"], exact: false })?.state?.status).toBe("success"));
    expect(dialog.textContent).not.toContain(note);
    expect([...dialog.querySelectorAll("button")].find((b) => b.textContent === "Sign out everywhere")?.hasAttribute("disabled")).toBe(false);
  });

  it.each([new Error("Offline"), jsonResp(503, { detail: "Unavailable" }), jsonResp(403, { detail: "Rejected" })])("omits a failed read without a local error", async (error) => {
    failure = error;
    const dialog = await open();
    await waitFor(() => expect(client.getQueryCache().find({ queryKey: ["api-tokens"], exact: false })?.state?.status).toBe("error"));
    expect(dialog.textContent).not.toContain(note);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("does not read keys or mention them when their Settings entry is off", async () => {
    features.publicApi = false;
    keys = [key];
    const dialog = await open();
    expect(dialog.textContent).not.toContain(note);
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/me/api-tokens"))).toBe(false);
  });

  it("keeps sign-out usable while the key read is pending", async () => {
    let resolve!: (response: Response) => void;
    const pending = new Promise<Response>((done) => { resolve = done; });
    const normal = fetchMock.getMockImplementation()! as (url: string, options?: RequestInit) => Promise<Response>;
    fetchMock.mockImplementation((url: string, options: RequestInit) => String(url).endsWith("/me/api-tokens") ? pending : normal(url, options));
    const dialog = await open();
    expect(dialog.textContent).not.toContain(note);
    const confirm = [...dialog.querySelectorAll("button")].find((b) => b.textContent === "Sign out everywhere")!;
    expect(confirm.hasAttribute("disabled")).toBe(false);
    resolve(jsonResp(200, [key]));
    await waitFor(() => expect(dialog.textContent).toContain(note));
  });
});

// Actual card ownership, including requests that finish after replacement.
describe("DevicesCard history and ownership", () => {
  const first = {
    id: "00000000-0000-4000-8000-1234ABCDEF01", label: "Laptop", platform: "web", current: true,
    created_at: "2026-03-29T00:30:00Z", last_seen_at: "2026-03-29T01:30:00Z",
    os_name: "Linux", browser_name: "Firefox", last_ip: "2001:db8:1:2::7", ip_source: "direct" as const,
  };
  const second = { ...first, id: "00000000-0000-4000-8000-1234ABCDEF02", current: false };
  let accountId: string;
  const logout = vi.fn();
  function card() {
    return <AuthContext.Provider value={{ user: { id: accountId } as Me, loading: false,
      sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(),
      logout, refreshUser: vi.fn() }}><DevicesCard /></AuthContext.Provider>;
  }
  function deferred<T>() {
    let resolve!: (value: T) => void;
    let reject!: (error: Error) => void;
    const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
    return { promise, resolve, reject };
  }
  async function replace(boundary: string) {
    if (boundary === "account") accountId = "usr_2";
    if (boundary === "family") unit.active = { id: "fam-2", role: "owner" };
    if (boundary === "role") unit.active = { id: "fam-1", role: "viewer" };
    if (boundary === "session") { clearTokens(); await saveTokens(NEW); }
    view.rerender(wrap(card()));
  }
  beforeEach(() => { accountId = "usr_1"; logout.mockClear(); });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    clearUserFormatPreferences();
  });

  it.each([
    ["Europe/London", "dmy", "h24", "2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z", "00:30", "02:30"],
    ["Europe/London", "dmy", "h24", "2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z", "01:30", "01:30"],
    ["Asia/Kathmandu", "ymd", "h24", "2026-10-18T20:30:00Z", "2026-10-18T20:30:00Z", "02:15", "02:15"],
    ["Asia/Kathmandu", "mdy", "h12", "2026-10-18T20:30:00Z", "2026-10-18T20:30:00Z", "2:15 AM", "2:15 AM"],
  ] as const)("uses account dates in %s / %s / %s", async (zone, date, time, created_at, last_seen_at, firstTime, lastTime) => {
    setUserFormatPreferences({ timezone: zone, date_style: date, time_style: time });
    vi.spyOn(api, "listDevices").mockResolvedValue([{ ...first, created_at, last_seen_at }, second]);
    renderCards(card());
    const row = (await screen.findByText("Device reference abcdef01")).closest("li")!;
    expect(within(row).getByText(`First seen ${formatDateTime(created_at)}`).textContent).toContain(firstTime);
    expect(within(row).getByText(`Last active ${formatDateTime(last_seen_at)}`).textContent).toContain(lastTime);
    if (zone === "Asia/Kathmandu") {
      expect(formatDateTime(created_at)).toContain(date === "ymd" ? "2026-10-19" : "10/19/2026");
      if (time === "h12") expect(formatDateTime(created_at).toLowerCase()).toContain("am");
    }
    expect(within(row).getByText("Firefox on Linux")).toBeTruthy();
    expect(within(row).getByText("IP 2001:db8:1:2::7")).toBeTruthy();
    expect(within(row).getByText("This device")).toBeTruthy();
    expect(screen.getByText("Device reference abcdef02")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sign out Laptop, Device reference abcdef02" })).toBeTruthy();
  });

  it("updates visible history when confirmed account formatting changes", async () => {
    setUserFormatPreferences({ timezone: "Europe/London", date_style: "dmy", time_style: "h24" });
    const read = vi.spyOn(api, "listDevices").mockResolvedValue([first]);
    renderCards(card());
    await screen.findByText("First seen 29/03/2026 00:30");
    expect(screen.getByText("Last active 29/03/2026 02:30")).toBeTruthy();
    await act(async () => {
      setUserFormatPreferences({ timezone: "Asia/Kathmandu", date_style: "ymd", time_style: "h12" });
    });
    expect(screen.getByText("First seen 2026-03-29 6:15 AM")).toBeTruthy();
    expect(screen.getByText("Last active 2026-03-29 7:15 AM")).toBeTruthy();
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("omits unique references and uses full public UUIDs for same-label suffix collisions", async () => {
    const collision = { ...second, id: "11111111-0000-4000-8000-1234ABCDEF01" };
    const rows = [first, collision, { ...second, label: "laptop", os_name: null, browser_name: null }];
    vi.spyOn(api, "listDevices").mockResolvedValue(rows);
    renderCards(card());
    await screen.findByText(`Device reference ${first.id.toLowerCase()}`);
    expect(screen.getByText(`Device reference ${collision.id.toLowerCase()}`)).toBeTruthy();
    expect(screen.getAllByText(/Device reference/, { exact: false })).toHaveLength(2);
    expect(screen.getByText("OS/browser unavailable")).toBeTruthy();
    await act(async () => { client.setQueryData(client.getQueryCache().find({ queryKey: ["devices"], exact: false })!.queryKey, [...rows].reverse()); });
    expect(screen.getByText(`Device reference ${first.id.toLowerCase()}`)).toBeTruthy();
  });

  it("signs out the selected other device and refreshes the roster", async () => {
    vi.spyOn(api, "listDevices").mockResolvedValueOnce([first, second]).mockResolvedValue([first]);
    const revoke = vi.spyOn(api, "revokeDevice").mockResolvedValue(undefined);
    const user = renderCards(card());
    await user.click(await screen.findByRole("button", { name: /Sign out Laptop/ }));
    await waitFor(() => expect(revoke).toHaveBeenCalledWith(second.id));
    await waitFor(() => expect(screen.queryByText("Device reference abcdef02")).toBeNull());
    expect(toast.success).toHaveBeenCalledWith("Device signed out");
  });

  it.each([new Error("Offline"), new ApiError(403, "Rejected")])("a failed read is unavailable, never empty", async (error) => {
    vi.spyOn(api, "listDevices").mockRejectedValue(error);
    const user = renderCards(card());
    await screen.findByText("Could not load devices");
    expect(screen.queryByText("No signed-in devices recorded yet.")).toBeNull();
    vi.mocked(api.listDevices).mockResolvedValue([first]);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("Laptop");
  });

  it.each(["account", "family", "role", "session"])("drops delayed reads after %s replacement", async (boundary) => {
    const pending = deferred<Awaited<ReturnType<typeof api.listDevices>>>();
    const read = vi.spyOn(api, "listDevices").mockReturnValueOnce(pending.promise).mockResolvedValue([]);
    renderCards(card());
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
    await replace(boundary);
    await screen.findByText("No signed-in devices recorded yet.");
    await act(async () => pending.resolve([first]));
    expect(screen.queryByText("Laptop")).toBeNull();
  });

  it.each(["account", "family", "role", "session"].flatMap((boundary) => [false, true].map((failure) => [boundary, failure] as const)))("drops delayed revoke effects after %s replacement (failure %s)", async (boundary, failure) => {
    vi.spyOn(api, "listDevices").mockResolvedValue([second]);
    const pending = deferred<void>();
    vi.spyOn(api, "revokeDevice").mockReturnValue(pending.promise);
    const user = renderCards(card());
    await user.click(await screen.findByRole("button", { name: /Sign out Laptop/ }));
    vi.mocked(api.listDevices).mockResolvedValue([]);
    await replace(boundary);
    await screen.findByText("No signed-in devices recorded yet.");
    await act(async () => { if (failure) pending.reject(new ApiError(403, "Rejected")); else pending.resolve(); });
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it.each(["account", "family", "role", "session"])("a late revoke-all cannot log out a replacement %s", async (boundary) => {
    vi.spyOn(api, "listDevices").mockResolvedValue([]);
    const pending = deferred<void>();
    vi.spyOn(api, "revokeAllDevices").mockReturnValue(pending.promise);
    const user = renderCards(card());
    await user.click(screen.getByRole("button", { name: "Sign out everywhere" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Sign out everywhere" }));
    await replace(boundary);
    await act(async () => pending.resolve());
    expect(logout).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("hides protected history when a mounted revoke is rejected and only retries the read", async () => {
    const read = vi.spyOn(api, "listDevices").mockResolvedValue([second]);
    const revoke = vi.spyOn(api, "revokeDevice").mockRejectedValue(new ApiError(403, "Rejected"));
    const user = renderCards(card());
    await user.click(await screen.findByRole("button", { name: /Sign out Laptop/ }));
    await screen.findByText("Could not load devices");
    expect(screen.queryByText("Laptop")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("Laptop");
    expect(read).toHaveBeenCalledTimes(2);
    expect(revoke).toHaveBeenCalledTimes(1);
  });
  it("hides previously loaded rows if a background read is rejected", async () => {
    const read = vi.spyOn(api, "listDevices").mockResolvedValue([second]);
    renderCards(card());
    await screen.findByText("Laptop");
    read.mockRejectedValue(new ApiError(403, "Rejected"));
    await act(async () => { await client.refetchQueries({ queryKey: ["devices"] }); });
    await screen.findByText("Could not load devices");
    expect(screen.queryByText("Laptop")).toBeNull();
    expect(screen.queryByText("No signed-in devices recorded yet.")).toBeNull();
  });

  it("clears the card when the real key read rejects the browser session", async () => {
    features.publicApi = true;
    fetchMock.mockImplementation(async (url: string) => {
      if (url.endsWith("/me")) return jsonResp(200, { id: "usr_1", email: "a@example.com" });
      if (url.endsWith("/me/devices")) return jsonResp(200, [second]);
      return jsonResp(401, { detail: "Session expired" });
    });
    const user = renderCards(<AuthProvider><DevicesCard /></AuthProvider>);
    await screen.findByText("Laptop");
    await user.click(screen.getByRole("button", { name: "Sign out everywhere" }));
    await waitFor(() => expect(hasSession()).toBe(false));
    expect(screen.queryByText("Laptop")).toBeNull();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("exposes readable history and distinct sign-out controls to assistive technology", async () => {
    vi.spyOn(api, "listDevices").mockResolvedValue([first, second]);
    renderCards(card());
    await screen.findByText("Device reference abcdef02");
    expect(screen.getByRole("button", { name: "Sign out Laptop, Device reference abcdef02" })).toBeTruthy();
    expect((await axe.run(view.container, {
      rules: { "color-contrast": { enabled: false } },
    })).violations).toEqual([]);
  });

});

describe("ZeroKnowledgeCustodyCard (C4/D5 copy, C6 no SEV-SNP badge, token swap)", () => {
  const zkAuthStub = {
    user: { id: "usr-1", email: "ada@example.com" } as Me,
    loading: false,
    sessionUnverified: false,
    login: vi.fn(),
    completeTwofa: vi.fn(),
    loginWithPasskey: vi.fn(),
    logout: vi.fn(),
    refreshUser: vi.fn(),
  };
  const PASSWORD = "current-Password-77!";
  const vaultKeysOff = {
    user_id: "usr-1",
    has_secret_key: false,
    family_keys: [
      { family_id: "fam-1", key_epoch: 1, strict_tno: false, recovery_escrow_active: true, wrapped_vk: "AA", signature: "AA" },
    ],
    demo_bundles: [],
  };
  const challenge = {
    family_id: "fam-1", strict_tno: false, recovery_escrow_active: true, has_secret_key: false,
    rebind_ceremony_id: "cer-1", rebind_ke2: "AAAA",
  };
  const renderCard = () => renderCards(
    <AuthContext.Provider value={zkAuthStub}>
      <ZeroKnowledgeCustodyCard />
    </AuthContext.Provider>,
  );
  /** Open the password prompt from the card and submit it. */
  async function confirmStrict(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("button", { name: "Turn off 72-hour recovery" }));
    const dialog = await screen.findByRole("dialog", { name: "Turn off 72-hour recovery?" });
    await user.type(within(dialog).getByLabelText("Current password"), PASSWORD);
    await user.click(within(dialog).getByRole("button", { name: "Turn off 72-hour recovery" }));
  }

  it("omits SEV-SNP badge, renders strict-OFF D5 copy, and proves the current password", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue(vaultKeysOff as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({
      epoch: null,
      pub_recovery: null,
      tno_mode: "enforce",
      attestation: { snp_report_b64: "AAAA", vcek_cert_pem: "PEM" },
    } as never);
    const setStrictSpy = vi.spyOn(api, "setStrictTno")
      .mockResolvedValueOnce(challenge as never)
      .mockResolvedValueOnce({ family_id: "fam-1", strict_tno: true, recovery_escrow_active: false, has_secret_key: false } as never);
    // The server's KE2 is accepted: the client derives KE3 from the password it was given.
    vi.mocked(opaqueClientFinishLogin).mockResolvedValueOnce({
      ke3: new Uint8Array(32).fill(0x33), muk: new Uint8Array(32), sessionKey: new Uint8Array(32),
    } as never);

    const user = renderCard();
    await screen.findByText("72-hour recovery is on");
    expect(screen.queryByText(/Hardware verified/i)).toBeNull();
    expect(screen.queryByText(/AMD SEV-SNP/i)).toBeNull();
    expect(
      screen.getByText(/they get the standard records back, but not private records or a personal diary\./),
    ).toBeTruthy();

    // The card button only opens the prompt: nothing changes without the current password.
    await user.click(screen.getByRole("button", { name: "Turn off 72-hour recovery" }));
    await screen.findByRole("dialog", { name: "Turn off 72-hour recovery?" });
    expect(setStrictSpy).not.toHaveBeenCalled();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    await confirmStrict(user);
    await waitFor(() => expect(setStrictSpy).toHaveBeenCalledTimes(2));
    // 1. The proof opens with KE1 only. 2. The change carries the ceremony and KE3. The toggle
    // used to send the change alone, with no proof of the current credential.
    expect(setStrictSpy.mock.calls[0][0]).toEqual({ family_id: "fam-1", rebind_ke1: expect.any(String) });
    expect(setStrictSpy.mock.calls[1][0]).toEqual({
      family_id: "fam-1", strict_tno: true, recovery_hsm_wrapped: null,
      rebind_ceremony_id: "cer-1", rebind_ke3: b64uEncode(new Uint8Array(32).fill(0x33)),
    });
    // The password is used in this browser only.
    expect(JSON.stringify(setStrictSpy.mock.calls)).not.toContain(PASSWORD);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("keeps the new Secret Key on screen while its activation has no known outcome", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue(vaultKeysOff as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({ epoch: null, pub_recovery: null, tno_mode: "enforce" } as never);
    vi.spyOn(api, "setStrictTno").mockResolvedValue({
      ...challenge, rebind_cred_version: 2, rebind_evaluated_element: "AAAA", rebind_server_public_key: "AAAA",
    } as never);
    vi.mocked(opaqueClientFinishLogin).mockResolvedValue({
      ke3: new Uint8Array(32), muk: new Uint8Array(32), sessionKey: new Uint8Array(32),
    } as never);
    vi.mocked(buildSecretKeyRebind).mockResolvedValue({ newMuk: new Uint8Array(32), opaque_record: "rec" } as never);
    const activate = vi.spyOn(api, "activateSecretKey").mockRejectedValueOnce(new NetworkError())
      .mockRejectedValueOnce(new ApiError(400, "Invalid proof"));

    const user = renderCard();
    await user.click(await screen.findByRole("button", { name: "Advanced" }));
    await user.click(screen.getByRole("button", { name: "Add a Secret Key" }));
    const key = screen.getByText(/^DM3-/).textContent!;
    await user.type(screen.getByLabelText("Confirm current password"), PASSWORD);
    await user.click(screen.getByRole("button", { name: "Activate Secret Key" }));
    expect((await screen.findByRole("alert")).textContent).toBe(SECRET_KEY_UNCONFIRMED);
    expect(screen.getByText(key)).toBeTruthy();
    // A later refusal says nothing about the first attempt: the warning stays.
    await user.click(screen.getByRole("button", { name: "Activate Secret Key" }));
    await waitFor(() => expect(activate).toHaveBeenCalledTimes(2));
    expect(screen.getByText(SECRET_KEY_UNCONFIRMED)).toBeTruthy();
    expect(screen.getByText(key)).toBeTruthy();
    // Nothing named Cancel may drop a key the account may already need.
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    await user.click(screen.getByRole("button", { name: SECRET_KEY_SAVED }));
    expect(screen.queryByText(key)).toBeNull();
    vi.mocked(opaqueClientFinishLogin).mockReset();
    vi.mocked(buildSecretKeyRebind).mockReset();
  });

  it("says when an email change left the 72-hour recovery out of date", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue({
      ...vaultKeysOff,
      family_keys: [{ ...vaultKeysOff.family_keys[0], recovery_escrow_stale: true }],
    } as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({ epoch: null, pub_recovery: null, tno_mode: "enforce" } as never);
    renderCard();
    expect(await screen.findByText(RECOVERY_ESCROW_COPY.escrow_stale)).toBeTruthy();
  });

  it("asks for the authenticator code and sends it with the change, not with the challenge", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue(vaultKeysOff as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({ epoch: null, pub_recovery: null, tno_mode: "enforce" } as never);
    const twofa = vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: true } as never);
    const setStrictSpy = vi.spyOn(api, "setStrictTno")
      .mockResolvedValueOnce(challenge as never)
      .mockResolvedValueOnce({ family_id: "fam-1", strict_tno: true, recovery_escrow_active: false, has_secret_key: false } as never);
    vi.mocked(opaqueClientFinishLogin).mockResolvedValueOnce({
      ke3: new Uint8Array(32).fill(0x33), muk: new Uint8Array(32), sessionKey: new Uint8Array(32),
    } as never);

    const user = renderCard();
    await screen.findByText("72-hour recovery is on");
    await user.click(screen.getByRole("button", { name: "Turn off 72-hour recovery" }));
    const dialog = await screen.findByRole("dialog", { name: "Turn off 72-hour recovery?" });
    await user.type(within(dialog).getByLabelText("Current password"), PASSWORD);
    const submit = within(dialog).getByRole("button", { name: "Turn off 72-hour recovery" });
    // Without the code the change cannot be sent.
    expect(submit).toHaveProperty("disabled", true);
    await user.type(await within(dialog).findByLabelText("Authentication code"), "123456");
    await user.click(submit);
    await waitFor(() => expect(setStrictSpy).toHaveBeenCalledTimes(2));
    expect(setStrictSpy.mock.calls[0][0]).not.toHaveProperty("totp_code");
    expect(setStrictSpy.mock.calls[1][0]).toMatchObject({ strict_tno: true, totp_code: "123456" });
    twofa.mockRestore();
  });

  it("sends a mailed sign-in code with the challenge, once, and never with the change", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue(vaultKeysOff as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({ epoch: null, pub_recovery: null, tno_mode: "enforce" } as never);
    const exchange = vi.spyOn(api, "exchangeSigninLink").mockResolvedValue({ attempt_grant: "grant", expires_in: 300 } as never);
    const setStrictSpy = vi.spyOn(api, "setStrictTno")
      .mockResolvedValueOnce(challenge as never)
      .mockResolvedValueOnce({ family_id: "fam-1", strict_tno: true, recovery_escrow_active: false, has_secret_key: false } as never);
    vi.mocked(opaqueClientFinishLogin).mockResolvedValueOnce({
      ke3: new Uint8Array(32).fill(0x33), muk: new Uint8Array(32), sessionKey: new Uint8Array(32),
    } as never);

    const user = renderCard();
    await screen.findByText("72-hour recovery is on");
    await user.click(screen.getByRole("button", { name: "Turn off 72-hour recovery" }));
    const dialog = await screen.findByRole("dialog", { name: "Turn off 72-hour recovery?" });
    await user.click(within(dialog).getByRole("button", { name: "Enter sign-in code" }));
    await user.type(within(dialog).getByLabelText("Sign-in code"), "00000-00000-00000-00000-000001");
    await user.click(within(dialog).getByRole("button", { name: "Continue" }));
    await within(dialog).findByText("Sign-in code accepted. Enter your password to continue.");
    await user.type(within(dialog).getByLabelText("Current password"), PASSWORD);
    await user.click(within(dialog).getByRole("button", { name: "Turn off 72-hour recovery" }));
    await waitFor(() => expect(setStrictSpy).toHaveBeenCalledTimes(2));
    expect(setStrictSpy.mock.calls[0][0]).toMatchObject({
      attempt_grant: "grant", preauth_nonce: exchange.mock.calls[0][0].preauth_nonce,
    });
    expect(setStrictSpy.mock.calls[1][0]).not.toHaveProperty("attempt_grant");
  });

  it("asks for the passkey before the start, so a failed prompt spends neither the code nor an attempt", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue(vaultKeysOff as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({ epoch: null, pub_recovery: null, tno_mode: "enforce" } as never);
    const twofa = vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, has_passkey: true } as never);
    const begin = vi.spyOn(api, "stepUpPasskeyBegin").mockRejectedValue(new ApiError(503, "busy"));
    const setStrictSpy = vi.spyOn(api, "setStrictTno").mockRejectedValue(
      new ApiError(400, "Use your passkey", { code: "passkey_required", message: "Use your passkey" }),
    );
    const user = renderCard();
    await screen.findByText("72-hour recovery is on");
    await confirmStrict(user);
    const dialog = screen.getByRole("dialog", { name: "Turn off 72-hour recovery?" });
    // The first refusal is how the form learns that a passkey is needed.
    await within(dialog).findByText(/confirm with your passkey/i);
    expect(setStrictSpy).toHaveBeenCalledTimes(1);
    await user.click(within(dialog).getByRole("button", { name: "Turn off 72-hour recovery" }));
    await waitFor(() => expect(begin).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Turn off 72-hour recovery" })).toHaveProperty("disabled", false));
    expect(setStrictSpy).toHaveBeenCalledTimes(1);
    twofa.mockRestore();
    begin.mockRestore();
  });

  it("does not submit while a typed sign-in code is still being checked", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue(vaultKeysOff as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({ epoch: null, pub_recovery: null, tno_mode: "enforce" } as never);
    vi.spyOn(api, "exchangeSigninLink").mockReturnValue(new Promise(() => {}));
    const user = renderCard();
    await screen.findByText("72-hour recovery is on");
    await user.click(screen.getByRole("button", { name: "Turn off 72-hour recovery" }));
    const dialog = await screen.findByRole("dialog", { name: "Turn off 72-hour recovery?" });
    await user.type(within(dialog).getByLabelText("Current password"), PASSWORD);
    const submit = within(dialog).getByRole("button", { name: "Turn off 72-hour recovery" });
    expect(submit).toHaveProperty("disabled", false);
    await user.click(within(dialog).getByRole("button", { name: "Enter sign-in code" }));
    await user.type(within(dialog).getByLabelText("Sign-in code"), "00000-00000-00000-00000-000001");
    await user.click(within(dialog).getByRole("button", { name: "Continue" }));
    expect(submit).toHaveProperty("disabled", true);
  });

  it("changes nothing when the current password is wrong, and says so in the prompt", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue(vaultKeysOff as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({ epoch: null, pub_recovery: null, tno_mode: "enforce" } as never);
    const setStrictSpy = vi.spyOn(api, "setStrictTno").mockResolvedValue(challenge as never);

    const user = renderCard();
    await screen.findByText("72-hour recovery is on");
    // The real client rejects this KE2 (as it does for a wrong password): no KE3, no change call.
    await confirmStrict(user);
    const dialog = await screen.findByRole("dialog", { name: "Turn off 72-hour recovery?" });
    expect(await within(dialog).findByText("Incorrect current password.")).toBeTruthy();
    expect(setStrictSpy).toHaveBeenCalledTimes(1);
    expect(setStrictSpy.mock.calls[0][0]).not.toHaveProperty("strict_tno");
    expect(await axe.run(dialog, { rules: { "color-contrast": { enabled: false } } })).toMatchObject({ violations: [] });
  });

  // Re-enabling escrow: the server charges a login attempt when it answers the KE1 challenge, so
  // every step that can fail or be cancelled locally (the epoch, the key pin, the unlocked keys,
  // the recovery-copy seal) must run BEFORE it. A failure after it left the attempt unsettled, and
  // five lock the account.
  describe("re-enabling recovery escrow refuses before the challenge", () => {
    // The two refusal sentences are twins of Android `ui/StrictModeToggle.kt` and iOS
    // `Screens/SecurityScreen.swift` (same names, byte-identical).
    it("exports the refusal sentences shared with Android and iOS", () => {
      expect(STRICT_RECOVERY_LOCKED).toBe(
        "Your encryption keys aren't unlocked on this device. Sign in again, then turn on 72-hour recovery.",
      );
      expect(STRICT_RECOVERY_UNAVAILABLE).toBe("72-hour recovery is not available on this server.");
    });

    const vaultKeysStrict = {
      ...vaultKeysOff,
      family_keys: [{ ...vaultKeysOff.family_keys[0], strict_tno: true, recovery_escrow_active: false }],
    };
    const pubRecovery = b64uEncode(new Uint8Array(32).fill(7));
    async function reEnable(user: ReturnType<typeof userEvent.setup>) {
      await user.click(await screen.findByRole("button", { name: "Turn on 72-hour recovery" }));
      const dialog = await screen.findByRole("dialog", { name: "Turn on 72-hour recovery?" });
      await user.type(within(dialog).getByLabelText("Current password"), PASSWORD);
      await user.click(within(dialog).getByRole("button", { name: "Turn on 72-hour recovery" }));
      return dialog;
    }

    it.each([
      {
        name: "the server offers no recovery key",
        pub: null,
        arrange: () => {},
        message: "72-hour recovery is not available on this server.",
      },
      {
        name: "the recovery-key check is cancelled or fails",
        pub: pubRecovery,
        arrange: () => {
          vi.mocked(verifyPinnedRecoveryKey).mockRejectedValueOnce(new Error("Server key check cancelled."));
        },
        message: "Server key check cancelled.",
      },
      {
        name: "the vault is locked",
        pub: pubRecovery,
        arrange: () => {
          vi.mocked(verifyPinnedRecoveryKey).mockResolvedValueOnce(undefined as never);
          vi.mocked(getUnlockedTier1ForEscrow).mockResolvedValueOnce(null);
        },
        // The shared sentence (Android/iOS `STRICT_RECOVERY_LOCKED`); web used to say "Unlock your
        // vault before re-enabling 72-hour recovery escrow."
        message: "Your encryption keys aren't unlocked on this device. Sign in again, then turn on 72-hour recovery.",
      },
      {
        name: "sealing the recovery copy fails",
        pub: pubRecovery,
        arrange: () => {
          vi.mocked(verifyPinnedRecoveryKey).mockResolvedValueOnce(undefined as never);
          vi.mocked(getUnlockedTier1ForEscrow).mockResolvedValueOnce({
            dkStandard: new Uint8Array(32), privVaultSeed: new Uint8Array(32),
          });
          vi.mocked(sealTier1ToRecovery).mockRejectedValueOnce(new Error("Could not seal the recovery copy."));
        },
        message: "Could not seal the recovery copy.",
      },
    ])("sends nothing when $name", async ({ name, pub, arrange, message }) => {
      vi.spyOn(api, "vaultKeys").mockResolvedValue(vaultKeysStrict as never);
      // With no recovery key the card's own read failed; the one before the seal then answers.
      const epoch = vi.spyOn(api, "vaultEpoch");
      if (!pub) epoch.mockRejectedValueOnce(new NetworkError());
      epoch.mockResolvedValue({ epoch: null, pub_recovery: pub, tno_mode: "enforce" } as never);
      const setStrictSpy = vi.spyOn(api, "setStrictTno").mockResolvedValue(challenge as never);
      arrange();
      const locked: unknown[] = [];
      const onLocked = (event: Event) => locked.push((event as CustomEvent).detail);
      window.addEventListener("dm-vault-locked", onLocked);

      const user = renderCard();
      const dialog = await reEnable(user);
      expect(await within(dialog).findByText(message)).toBeTruthy();
      window.removeEventListener("dm-vault-locked", onLocked);
      // The person asked, so the password is asked for even when this family's copy didn't open before.
      expect(locked).toEqual(name === "the vault is locked" ? [{ code: "vault_locked", family_id: "fam-1", asked: true }] : []);
      // No challenge was asked for, so no login attempt was charged.
      expect(setStrictSpy).not.toHaveBeenCalled();
    });
  });

  it("lets an owner on a server without 72-hour recovery unblock AI assistants, and seals nothing", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue({
      user_id: "usr-1",
      has_secret_key: false,
      family_keys: [
        {
          family_id: "fam-1",
          key_epoch: 1,
          strict_tno: true,
          recovery_escrow_active: false,
          wrapped_vk: "AA",
          signature: "AA",
        },
      ],
      demo_bundles: [],
    } as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({
      epoch: null,
      pub_recovery: null,
      tno_mode: "enforce",
    } as never);

    const setStrictSpy = vi.spyOn(api, "setStrictTno")
      .mockResolvedValueOnce({ ...challenge, strict_tno: true } as never)
      .mockResolvedValueOnce({ family_id: "fam-1", strict_tno: false, recovery_escrow_active: false, has_secret_key: false } as never);
    vi.mocked(opaqueClientFinishLogin).mockResolvedValueOnce({
      ke3: new Uint8Array(32).fill(0x33), muk: new Uint8Array(32), sessionKey: new Uint8Array(32),
    } as never);

    const user = renderCard();
    await screen.findByText("72-hour recovery is off");
    expect(screen.getByText(/AI assistants that connect by signing in are blocked while this is off\./)).toBeTruthy();
    await user.click(await screen.findByRole("button", { name: "Allow AI assistants again" }));
    const dialog = await screen.findByRole("dialog", { name: "Allow AI assistants again?" });
    await user.type(within(dialog).getByLabelText("Current password"), PASSWORD);
    await user.click(within(dialog).getByRole("button", { name: "Allow AI assistants again" }));
    await waitFor(() => expect(setStrictSpy).toHaveBeenCalledTimes(2));
    expect(setStrictSpy.mock.calls[1][0]).toMatchObject({ strict_tno: false, recovery_hsm_wrapped: null, rebind_ceremony_id: "cer-1" });
  });

  it("shows no recovery switch and no technical names where the family has no 72-hour recovery", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue({
      ...vaultKeysOff,
      family_keys: [{ ...vaultKeysOff.family_keys[0], recovery_escrow_active: false }],
    } as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({ epoch: null, pub_recovery: null, tno_mode: "enforce" } as never);
    const user = renderCard();
    await screen.findByText(/use another signed-in device or your 24-word recovery phrase\./);
    await user.click(screen.getByRole("button", { name: "Advanced" }));
    expect(screen.getByRole("button", { name: "Add a Secret Key" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /72-hour|AI assistants/ })).toBeNull();
    expect(view.container.textContent).not.toMatch(/72-hour|strict|OPAQUE|X-Wing|custody|escrow/i);
  });

  it("offers 72-hour recovery to a family without a copy when the server has it", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue({
      ...vaultKeysOff,
      family_keys: [{ ...vaultKeysOff.family_keys[0], recovery_escrow_active: false }],
    } as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({
      epoch: null, pub_recovery: b64uEncode(new Uint8Array(32).fill(7)), tno_mode: "enforce",
    } as never);
    const user = renderCard();
    await user.click(await screen.findByRole("button", { name: "Turn on 72-hour recovery" }));
    expect(await screen.findByRole("dialog", { name: "Turn on 72-hour recovery?" })).toBeTruthy();
  });

  it("names everything that turning 72-hour recovery off also stops", async () => {
    vi.spyOn(api, "vaultKeys").mockResolvedValue(vaultKeysOff as never);
    vi.spyOn(api, "vaultEpoch").mockResolvedValue({ epoch: null, pub_recovery: null, tno_mode: "enforce" } as never);
    const user = renderCard();
    await user.click(await screen.findByRole("button", { name: "Turn off 72-hour recovery" }));
    const dialog = await screen.findByRole("dialog", { name: "Turn off 72-hour recovery?" });
    for (const effect of [/scheduled email reports/, /emergency access/, /AI assistants/]) {
      expect(within(dialog).getByText(effect)).toBeTruthy();
    }
  });
});
