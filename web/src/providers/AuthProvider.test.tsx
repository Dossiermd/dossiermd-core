import { access as browserAccess } from "@/lib/browserSession.fixtures";
import { establishSession as saveTokens, storedSession, browserReply } from "@/lib/browserSession.apiTestSupport";
// Ending a session must take the device-local copies of DECRYPTED content with it, not just the
// tokens. Reproduced before the fix: start a live workout, sign out, and `dm.workout.draft` was
// still sitting in plaintext localStorage with the family/member ids, the session title and every
// exercise, weight and rep — readable by the next person on a shared browser and by any XSS on
// the origin, no token required. Display preferences must NOT be collateral damage.
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProtectedRoute } from "@/components/ProtectedRoute";
import {
  AuthProvider,
  SERVER_KEY_COMPARE_COPY,
  SERVER_KEY_NEXT_COPY,
  SERVER_KEY_REARM_MS,
  SESSION_DEADLINE_MS,
  useAuth,
} from "@/providers/AuthProvider";
import type { Me } from "@/lib/types";

// Keep the real token/PHI storage helpers (they are what's under test) and stub only the
// network calls the provider makes. Everything else on `api` is the REAL request() path, so a
// test can drive a genuine request-level 401 through a stubbed `fetch`.
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    api: {
      ...actual.api,
      me: vi.fn(),
      login: vi.fn(),
      opaqueLogin: vi.fn(),
      twofaVerify: vi.fn(),
      passkeyLoginBegin: vi.fn(),
      passkeyLoginComplete: vi.fn(),
      passkeyFactorBegin: vi.fn(),
      passkeyFactorComplete: vi.fn(),
      logout: vi.fn(actual.api.logout),
      updateProfile: vi.fn(),
    },
  };
});

// Capture the server-key confirmation handler the provider installs (the real one still runs).
const keyHandler = vi.hoisted(() => ({ current: null as null | ((req: unknown) => Promise<boolean> | boolean) }));
vi.mock("@/lib/vaultCustody", async () => {
  const actual = await vi.importActual<typeof import("@/lib/vaultCustody")>("@/lib/vaultCustody");
  return {
    ...actual,
    setServerKeyConfirmHandler: (h: Parameters<typeof actual.setServerKeyConfirmHandler>[0]) => {
      keyHandler.current = h as typeof keyHandler.current;
      actual.setServerKeyConfirmHandler(h);
    },
  };
});

// The browser's WebAuthn ceremony: a passkey sign-in reaches refreshUser without a real authenticator.
vi.mock("@simplewebauthn/browser", () => ({
  startAuthentication: vi.fn().mockResolvedValue({ id: "cred-1" }),
}));

// The "You've been signed out" notice is the user-visible half of a session the server ended.
vi.mock("sonner", async (importOriginal) => {
  const real = await importOriginal<typeof import("sonner")>();
  return { ...real, toast: Object.assign(vi.fn(), { ...real.toast, warning: vi.fn() }) };
});

import { toast } from "sonner";
import { api, ApiError, sessionEpoch, clearTokens, hasSession, NetworkError, WORKOUT_DRAFT_KEY } from "@/lib/api";
import {
  saveWorkoutDraft,
  setLiveWorkoutOpen,
  type WorkoutDraft,
} from "@/components/LiveWorkoutShell";
import { draftKey } from "@/lib/journal";
import { clearVaultCustody, markDemoSession, mustSealOwnJournal } from "@/lib/vaultCustody";

/** Keys that carry no user content and are expected to survive a sign-out. */
const PREFS: Record<string, string> = {
  "mm-theme": "dark",
  "mm-accent": "teal",
  "mm-high-contrast": "1",
  "mm-device-id": "device-abc",
};

/** A live session mid-flight, exactly as LiveWorkoutShell persists it. */
const DRAFT = JSON.stringify({
  familyId: "0517b168-fam",
  memberId: "437a7aab-mem",
  loggedOn: "2026-08-25",
  title: "PRIVATE injury rehab session",
  exercises: [{ name: "Barbell Bench Press", sets: [{ weight: 42, reps: 8 }] }],
});

/** The journal editor's unsaved-draft rescue: one key per person AND day (so the key is built
 *  with `lib/journal.draftKey`, never a literal), holding the diary prose, the mood score, the
 *  factor tags and the linked condition record ids — content at least as sensitive as a workout. */
const JOURNAL_KEY = draftKey("u1", "437a7aab-mem", "2026-08-25");
const OVERLAY_KEY = "mm-regimen-overlay:labs:437a7aab-mem:other:My private series";
/** ADR-0061: the emergency key epoch this device remembers, per user and grant. */
const KEY_EPOCH_KEY = "dm:outward:key-epoch:u1:88888888-8888-4888-8888-888888888888";
const JOURNAL_DRAFT = JSON.stringify({
  text: "Told the psychiatrist about the panic attacks; dose going up again.",
  mood: 2,
  tags: ["poor sleep", "stress"],
  conditions: ["9c1f2b40-record"],
});

/** A live workout the editor is holding in memory, in the shape it persists. */
const LIVE_DRAFT: WorkoutDraft = {
  familyId: "0517b168-fam",
  memberId: "437a7aab-mem",
  loggedOn: "2026-08-25",
  startedAtMs: 1_756_000_000_000,
  activity: "strength_training",
  title: "PRIVATE injury rehab session",
  notes: "",
  studio: "",
  instructor: "",
  exercises: [],
  routineId: null,
  savedAt: 1_756_000_000_000,
};

async function seedSignedInDevice() {
  localStorage.clear();
  await saveTokens({ ...browserAccess(1, "tok-A") });
  localStorage.setItem(WORKOUT_DRAFT_KEY, DRAFT);
  localStorage.setItem(JOURNAL_KEY, JOURNAL_DRAFT);
  // A person id + charted series in the key, and the last share recipients.
  localStorage.setItem(OVERLAY_KEY, '["supp-1"]');
  localStorage.setItem(KEY_EPOCH_KEY, "3");
  localStorage.setItem("mm_share_recipients", '["doctor@example.com"]');
  for (const [k, v] of Object.entries(PREFS)) localStorage.setItem(k, v);
}

function expectPrefsSurvived() {
  for (const [k, v] of Object.entries(PREFS)) expect(localStorage.getItem(k)).toBe(v);
}

function Consumer() {
  const { user, logout, sessionUnverified } = useAuth();
  return (
    <button type="button" onClick={logout}>
      {sessionUnverified ? "unverified" : user ? `signed in: ${user.id}` : "signed out"}
    </button>
  );
}

beforeEach(async () => {
  await seedSignedInDevice();
  vi.mocked(api.logout).mockClear();
  vi.mocked(api.me).mockReset();
  vi.mocked(api.updateProfile).mockReset();
  vi.mocked(api.opaqueLogin).mockReset();
  vi.mocked(api.twofaVerify).mockReset();
  vi.mocked(api.passkeyLoginBegin).mockReset();
  vi.mocked(api.passkeyLoginComplete).mockReset();
  vi.mocked(toast.warning).mockClear();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("sign-out clears local PHI", () => {
  it("drops the workout draft with the tokens, and keeps the preference keys", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "u1" } as Me);
    render(
      <AuthProvider>
        <Consumer />
      </AuthProvider>,
    );
    await screen.findByText("signed in: u1");

    fireEvent.click(screen.getByRole("button"));

    await waitFor(() => expect(screen.getByText("signed out")).toBeTruthy());
    expect(storedSession()).toBeNull();
    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).toBeNull();
    expect(localStorage.getItem(JOURNAL_KEY)).toBeNull();
    expect(localStorage.getItem(OVERLAY_KEY)).toBeNull();
    expect(localStorage.getItem(KEY_EPOCH_KEY)).toBeNull();
    expect(localStorage.getItem("mm_share_recipients")).toBeNull();
    expectPrefsSurvived();
  });

  it.each([[false, true], [true, false]])("seals the journal of a real account in a tab that kept a demo mark (demo user: %s)", async (is_demo, sealed) => {
    markDemoSession();
    vi.mocked(api.me).mockResolvedValue({ id: "u1", is_demo } as Me);
    render(
      <AuthProvider>
        <Consumer />
      </AuthProvider>,
    );
    await screen.findByText("signed in: u1");
    expect(mustSealOwnJournal("u1")).toBe(sealed);
    await clearVaultCustody();
  });

  it("drops it on a session the SERVER rejected too, not only an explicit sign-out", async () => {
    vi.mocked(api.me).mockRejectedValue(new ApiError(401, "Not authenticated", undefined, true));
    render(
      <AuthProvider>
        <Consumer />
      </AuthProvider>,
    );

    await waitFor(() => expect(storedSession()).toBeNull());
    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).toBeNull();
    expect(localStorage.getItem(JOURNAL_KEY)).toBeNull();
    expectPrefsSurvived();
  });

  it("keeps the draft when the server was merely unreachable — that is not a sign-out", async () => {
    vi.mocked(api.me).mockRejectedValue(new TypeError("Failed to fetch"));
    render(
      <AuthProvider>
        <Consumer />
      </AuthProvider>,
    );

    // The provider keeps the session and raises "can't connect" instead.
    await screen.findByText("unverified");
    expect(storedSession()).not.toBeNull();
    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).toBe(DRAFT);
    expect(localStorage.getItem(JOURNAL_KEY)).toBe(JOURNAL_DRAFT);
  });
});

// Only ENDING a session used to clear the local content, so the first thing a new account saw on
// a shared browser was the previous one's unfinished workout / half-written diary entry.
describe("starting a session clears what the last one left", () => {
  it("drops the previous account's drafts when new tokens are stored", async () => {
    await saveTokens({ ...browserAccess(1, "tok-B") });

    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).toBeNull();
    expect(localStorage.getItem(JOURNAL_KEY)).toBeNull();
    expect(storedSession()).not.toBeNull();
    expectPrefsSurvived();
  });

  it("a token REFRESH is the same session — it must keep the drafts being edited", async () => {
    await saveTokens(
      { ...browserAccess(1, "tok-B") },
      { continuesSession: true },
    );

    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).toBe(DRAFT);
    expect(localStorage.getItem(JOURNAL_KEY)).toBe(JOURNAL_DRAFT);
  });
});

// A request-level 401 clears the tokens from inside `request()` — nothing nulls `user`, so no
// editor unmounts. Removing the stored copy is then only half the job: the editor still holds the
// session in memory and writes it straight back on the next keystroke.
describe("an editor still mounted when the session dies", () => {
  it("cannot re-persist the draft, until a live session is opened afresh", async () => {
    vi.mocked(api.me).mockRejectedValue(new ApiError(401, "Not authenticated", undefined, true));
    setLiveWorkoutOpen(true); // the live editor, open and persisting normally
    saveWorkoutDraft(LIVE_DRAFT);
    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).toBe(JSON.stringify(LIVE_DRAFT));

    render(
      <AuthProvider>
        <Consumer />
      </AuthProvider>,
    );
    await waitFor(() => expect(storedSession()).toBeNull());
    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).toBeNull();

    saveWorkoutDraft({ ...LIVE_DRAFT, savedAt: LIVE_DRAFT.savedAt + 1_000 }); // next keystroke
    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).toBeNull();

    // A live session opened after signing back in persists again — the suppression is scoped to
    // the editor that outlived its session, not to the tab.
    setLiveWorkoutOpen(false);
    setLiveWorkoutOpen(true);
    saveWorkoutDraft(LIVE_DRAFT);
    expect(localStorage.getItem(WORKOUT_DRAFT_KEY)).toBe(JSON.stringify(LIVE_DRAFT));
    setLiveWorkoutOpen(false);
  });
});

/** A promise the test settles by hand — a /me call that is still on the wire. */
function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/** A DossierMD answer (JSON), as request() classifies it. */
function jsonResp(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "STATUS_TEXT",
    headers: new Headers({ "content-type": "application/json" }),
    json: async () => browserReply(body),
  } as unknown as Response;
}

/** The app behind ProtectedRoute, with a login page to be sent to. */
function renderApp() {
  return render(
    <AuthProvider>
      <MemoryRouter initialEntries={["/"]}>
        <Routes>
          <Route
            path="/"
            element={
              <ProtectedRoute>
                <p>the app</p>
              </ProtectedRoute>
            }
          />
          <Route path="/login" element={<p>login page</p>} />
        </Routes>
      </MemoryRouter>
    </AuthProvider>,
  );
}

const MAILED_CODE = { preauth_nonce: "nonce", attempt_grant: "grant" };

/** Drives the provider's sign-in calls and shows what the rest of the app would see. */
function SignInHarness() {
  const { user, sessionUnverified, login, completeTwofa, completePasskeyFactor, loginWithPasskey, logout } = useAuth();
  const [outcome, setOutcome] = useState("");
  const [result, setResult] = useState("");
  const settle = (p: Promise<unknown>) =>
    p.then(
      (value) => { setResult(JSON.stringify(value) ?? ""); setOutcome("resolved"); },
      (e: Error) => setOutcome(`threw: ${e.message}`),
    );
  return (
    <div>
      <p data-testid="user">{user ? user.id : "none"}</p>
      <p data-testid="unverified">{String(sessionUnverified)}</p>
      <p data-testid="outcome">{outcome}</p>
      <p data-testid="result">{result}</p>
      <button type="button" onClick={() => settle(login("a@example.com", "pw"))}>
        sign in
      </button>
      <button type="button" onClick={() => settle(login("a@example.com", "pw", MAILED_CODE))}>
        sign in with a code
      </button>
      <button type="button" onClick={() => settle(completePasskeyFactor!("factor-1"))}>
        passkey factor
      </button>
      <button type="button" onClick={() => settle(completeTwofa("challenge-1", "123456"))}>
        verify
      </button>
      <button type="button" onClick={() => settle(loginWithPasskey("a@example.com"))}>
        passkey
      </button>
      <button type="button" onClick={logout}>
        sign out
      </button>
    </div>
  );
}

// Once the sign-in POST has answered, the tokens are stored: the device HOLDS a session. A
// /me behind it that couldn't reach DossierMD used to reject the whole sign-in — the form said
// "Could not sign in" over a session that was saved and valid, and the user was left on a login
// form they had no network to complete. That is a cold start's situation, not a sign-in error.
describe("a sign-in whose /me could not reach DossierMD", () => {
  beforeEach(() => { clearTokens(); localStorage.clear(); });

  it("aSignInWhoseMeCallIsUnreachableKeepsTheSessionUnverified", async () => {
    vi.mocked(api.opaqueLogin).mockImplementation(async () => { const result = {
      ...browserAccess(1, "tok-N"),
    }; await saveTokens(result); return result; });
    vi.mocked(api.me).mockRejectedValue(new NetworkError());
    render(
      <AuthProvider>
        <SignInHarness />
      </AuthProvider>,
    );

    fireEvent.click(screen.getByText("sign in"));

    await waitFor(() => expect(screen.getByTestId("outcome").textContent).toBe("resolved"));
    expect(screen.getByTestId("unverified").textContent).toBe("true");
    expect(screen.getByTestId("user").textContent).toBe("none");
    expect(storedSession()?.access_token).toBe("tok-N");
  });

  it("aTwofaSignInWhoseMeCallIsUnreachableKeepsTheSessionUnverified", async () => {
    vi.mocked(api.twofaVerify).mockImplementation(async () => { const result = {
      ...browserAccess(1, "tok-T"),
      token_type: "bearer" as const,
    }; await saveTokens(result); return result; });
    vi.mocked(api.me).mockRejectedValue(new NetworkError());
    render(
      <AuthProvider>
        <SignInHarness />
      </AuthProvider>,
    );

    fireEvent.click(screen.getByText("verify"));

    await waitFor(() => expect(screen.getByTestId("outcome").textContent).toBe("resolved"));
    expect(screen.getByTestId("unverified").textContent).toBe("true");
    expect(storedSession()?.access_token).toBe("tok-T");
  });

  it("aPasskeyChallengeDoesNotSaveTokensOrReadMe", async () => {
    vi.mocked(api.passkeyLoginBegin).mockResolvedValue({ handle: "h-1", options: {} } as never);
    vi.mocked(api.passkeyLoginComplete).mockResolvedValue({
      totp_required: true, challenge: "passkey-challenge", access_token: null, refresh_token: null,
    } as never);
    render(<AuthProvider><SignInHarness /></AuthProvider>);
    fireEvent.click(screen.getByText("passkey"));
    await waitFor(() => expect(screen.getByTestId("outcome").textContent).toBe("resolved"));
    expect(JSON.parse(screen.getByTestId("result").textContent!)).toBe("passkey-challenge");
    expect(storedSession()).toBeNull();
    // The initial cookie verification may probe /me; the factor challenge never publishes access.
  });

  it("aPasswordOnAPasskeyAccountReturnsTheFactorChallengeAndNoSession", async () => {
    vi.mocked(api.opaqueLogin).mockResolvedValue({ passkey_required: true, challenge: "factor-1" });
    render(<AuthProvider><SignInHarness /></AuthProvider>);
    fireEvent.click(screen.getByText("sign in"));
    await waitFor(() => expect(screen.getByTestId("outcome").textContent).toBe("resolved"));
    expect(JSON.parse(screen.getByTestId("result").textContent!)).toEqual({ passkey: "factor-1" });
    expect(storedSession()).toBeNull();
  });

  it("aMailedCodesGrantGoesWithThePasswordSignIn", async () => {
    vi.mocked(api.opaqueLogin).mockResolvedValue({ passkey_required: true, challenge: "factor-1" });
    render(<AuthProvider><SignInHarness /></AuthProvider>);
    fireEvent.click(screen.getByText("sign in with a code"));
    await waitFor(() => expect(screen.getByTestId("outcome").textContent).toBe("resolved"));
    expect(api.opaqueLogin).toHaveBeenCalledWith({ email: "a@example.com", password: "pw", proof: MAILED_CODE });
  });

  it("thePasskeyFactorRunsTheCeremonyThenLoadsMeLikeTheOtherSignIns", async () => {
    vi.mocked(api.passkeyFactorBegin).mockResolvedValue({ handle: "h-2", options: {} });
    vi.mocked(api.passkeyFactorComplete).mockImplementation(async () => { const result = {
      ...browserAccess(1, "tok-F"),
      token_type: "bearer" as const,
    }; await saveTokens(result); return result; });
    vi.mocked(api.me).mockRejectedValue(new NetworkError());
    render(<AuthProvider><SignInHarness /></AuthProvider>);
    fireEvent.click(screen.getByText("passkey factor"));
    await waitFor(() => expect(screen.getByTestId("outcome").textContent).toBe("resolved"));
    expect(api.passkeyFactorBegin).toHaveBeenCalledWith({ challenge: "factor-1" });
    expect(api.passkeyFactorComplete).toHaveBeenCalledWith({ challenge: "factor-1", handle: "h-2", credential: { id: "cred-1" } });
    expect(screen.getByTestId("unverified").textContent).toBe("true");
    expect(storedSession()?.access_token).toBe("tok-F");
  });

  // The third sign-in: nothing pinned that it goes through refreshUser too, so a revert to
  // `setUser(await api.me())` failed a passkey sign-in over a stored session and no test noticed.
  it("aPasskeySignInWhoseMeCallIsUnreachableKeepsTheSessionUnverified", async () => {
    vi.mocked(api.passkeyLoginBegin).mockResolvedValue({ handle: "h-1", options: {} } as never);
    vi.mocked(api.passkeyLoginComplete).mockImplementation(async () => { await saveTokens({ access_token: "tok-P" }); return browserAccess(1, "tok-P"); });
    vi.mocked(api.me).mockRejectedValue(new NetworkError());
    render(
      <AuthProvider>
        <SignInHarness />
      </AuthProvider>,
    );

    fireEvent.click(screen.getByText("passkey"));

    await waitFor(() => expect(screen.getByTestId("outcome").textContent).toBe("resolved"));
    expect(screen.getByTestId("unverified").textContent).toBe("true");
    expect(hasSession()).toBe(true);
    expect(storedSession()?.access_token).toBe("tok-P");
  });
});

// A cold start's /me is up to three 30 s requests (the call, a refresh on a 401, the
// re-send): ~90 s of "Checking your session…" with no way out. After SESSION_DEADLINE_MS the
// screen is handed to the unreachable state (Retry / Sign out) while the probe keeps running.
describe("the cold-start session probe", () => {
  it("is the SESSION twin: 4 s", async () => {
    expect(SESSION_DEADLINE_MS).toBe(4_000);
  });

  it("aColdStartProbeSlowerThanFourSecondsShowsUnreachable", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const me = deferred<Me>();
    vi.mocked(api.me).mockReturnValue(me.promise);
    renderApp();
    expect(screen.getByText("Checking your session…")).toBeTruthy();

    await act(async () => {
      vi.advanceTimersByTime(SESSION_DEADLINE_MS - 1);
    });
    expect(screen.getByText("Checking your session…")).toBeTruthy();

    await act(async () => {
      vi.advanceTimersByTime(1);
    });
    expect(screen.getByRole("heading", { name: /Can.t connect/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
    // The tokens are untouched: the session was never rejected, only not yet verified.
    expect(storedSession()).not.toBeNull();

    // The probe kept running; its late answer swaps the app in.
    await act(async () => {
      me.resolve({ id: "u1" } as Me);
    });
    expect(screen.getByText("the app")).toBeTruthy();
  });

  it("theUnreachableScreensSignOutSignsOut", async () => {
    vi.mocked(api.me).mockRejectedValue(new NetworkError());
    renderApp();
    await screen.findByRole("heading", { name: /Can.t connect/ });

    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));

    await screen.findByText("login page");
    expect(storedSession()).toBeNull();
    // Asked for, so not announced as a session that was ended on the user.
    expect(toast.warning).not.toHaveBeenCalled();
  });

  // Retry on "Can't connect" supersedes the cold-start probe. Latest-CALL-wins dropped the
  // cold /me's late 200 once the Retry had failed, leaving "Still can't reach the server" over a
  // session DossierMD had just confirmed. A success for the SAME session is never stale.
  it("aColdStartAnswerThatLandsAfterAFailedRetryStillSwapsTheAppIn", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const cold = deferred<Me>();
    vi.mocked(api.me).mockReturnValueOnce(cold.promise).mockRejectedValueOnce(new NetworkError());
    renderApp();

    await act(async () => {
      vi.advanceTimersByTime(SESSION_DEADLINE_MS);
    });
    expect(screen.getByRole("heading", { name: /Can.t connect/ })).toBeTruthy();

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    });
    expect(screen.getByText("Still can\u2019t reach the server.")).toBeTruthy();

    await act(async () => {
      cold.resolve({ id: "u1" } as Me);
    });
    expect(screen.getByText("the app")).toBeTruthy();
  });

  // A rejected cold start must leave "Checking your session…" for the login page — and the
  // deadline, still armed, must not then put "Can't connect" over it.
  it("aRejectedColdStartGoesToLoginNotCantConnect", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    vi.mocked(api.me).mockRejectedValue(new ApiError(401, "x", undefined, true));
    renderApp();

    await act(async () => {});
    expect(screen.getByText("login page")).toBeTruthy();

    await act(async () => {
      vi.advanceTimersByTime(SESSION_DEADLINE_MS + 1);
    });
    expect(screen.queryByRole("heading", { name: /Can.t connect/ })).toBeNull();
    expect(screen.getByText("login page")).toBeTruthy();
  });

  it("aStaleProbeDoesNotOverwriteANewSignIn", async () => {
    const stale = deferred<Me>();
    vi.mocked(api.me)
      .mockReturnValueOnce(stale.promise)
      .mockResolvedValue({ id: "u-new" } as Me);
    vi.mocked(api.opaqueLogin).mockImplementation(async () => { const result = {
      ...browserAccess(1, "tok-N"),
    }; await saveTokens(result); return result; });
    render(
      <AuthProvider>
        <SignInHarness />
      </AuthProvider>,
    );

    await act(async () => { await Promise.resolve(); });
    fireEvent.click(screen.getByText("sign out"));
    fireEvent.click(screen.getByText("sign in"));
    await waitFor(() => expect(screen.getByTestId("user").textContent).toBe("u-new"));

    // The previous account's /me, sent before the sign-out, answers last.
    await act(async () => {
      stale.resolve({ id: "u-old" } as Me);
    });
    expect(screen.getByTestId("user").textContent).toBe("u-new");
  });
});

// A request-level rejection clears the tokens inside request(), where nothing nulls `user`:
// the app stayed on screen looking signed in while every save failed with "missing bearer token",
// and whatever the user was typing was lost on the next submit.
describe("a session the server ends mid-use", () => {
  it("aRequestLevelSignOutRoutesToLogin", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "u1" } as Me);
    localStorage.removeItem(WORKOUT_DRAFT_KEY);
    renderApp();
    await screen.findByText("the app");

    // Any authenticated call: its 401, then the refresh's 401 — DossierMD rejecting the session.
    const fetchMock = vi.fn(async () => jsonResp(401, { detail: "Not authenticated" }));
    vi.stubGlobal("fetch", fetchMock);
    await act(async () => {
      await api.listMembers("fam-1").catch(() => {});
    });

    await screen.findByText("login page");
    expect(storedSession()).toBeNull();
    expect(toast.warning).toHaveBeenCalledWith("You've been signed out", {
      id: "session-ended",
      description: "Sign in again to continue.", // no workout was open, so none is mentioned
    });
  });

  // The sign-in page replaces the live workout, open or minimized, so the notice has to outlive it.
  // A second tab finds the stored draft already cleared and has only its own open workout to go by.
  it.each([
    ["a stored draft", true, false],
    ["a workout open in this tab", false, true],
  ])("says a workout in progress was not kept, until dismissed: %s", async (_, stored, open) => {
    vi.mocked(api.me).mockResolvedValue({ id: "u1" } as Me);
    if (!stored) localStorage.removeItem(WORKOUT_DRAFT_KEY);
    renderApp();
    await screen.findByText("the app");
    if (open) setLiveWorkoutOpen(true);
    vi.stubGlobal("fetch", vi.fn(async () => jsonResp(401, { detail: "Not authenticated" })));
    try {
      await act(async () => {
        await api.listMembers("fam-1").catch(() => {});
      });
      await screen.findByText("login page");
      expect(toast.warning).toHaveBeenCalledExactlyOnceWith("You've been signed out", {
        id: "session-ended",
        description: "Your workout in progress was closed and not kept. Sign in again to log it.",
        duration: Infinity,
      });
    } finally {
      if (open) setLiveWorkoutOpen(false);
    }
  });

  it("takes the notice away once someone signs in again", async () => {
    const dismiss = vi.spyOn(toast, "dismiss");
    vi.mocked(api.me).mockResolvedValue({ id: "u1" } as Me);
    vi.mocked(api.opaqueLogin).mockImplementation(async () => {
      const result = { ...browserAccess(1, "tok-N") };
      await saveTokens(result);
      return result;
    });
    render(<AuthProvider><SignInHarness /></AuthProvider>);
    await waitFor(() => expect(screen.getByTestId("user").textContent).toBe("u1"));
    vi.stubGlobal("fetch", vi.fn(async () => jsonResp(401, { detail: "Not authenticated" })));
    await act(async () => {
      await api.listMembers("fam-1").catch(() => {});
    });
    expect(screen.getByTestId("user").textContent).toBe("none");
    dismiss.mockClear();
    fireEvent.click(screen.getByText("sign in"));
    await waitFor(() => expect(dismiss).toHaveBeenCalledExactlyOnceWith("session-ended"));
  });

  it("a voluntary sign-out is not announced as one", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "u1" } as Me);
    render(
      <AuthProvider>
        <Consumer />
      </AuthProvider>,
    );
    await screen.findByText("signed in: u1");

    fireEvent.click(screen.getByRole("button"));

    await screen.findByText("signed out");
    expect(toast.warning).not.toHaveBeenCalled();
  });
});

// Twins: Android AccountFormatPreferencesTest ↔ iOS AccountFormatPreferencesTests.
import { clearUserFormatPreferences, getFormatContext, getDateStyle, formatDate, formatClock } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";
const gbFormatMe = { id: "format-A", country: "GB", timezone: "UTC", date_style: "auto", time_style: "auto" } as Me;
function FormatProbe({ first }: { first?: string[] }) {
  const { user, refreshUser, logout, login } = useAuth();
  useFormatPreferences();
  const text = `${formatDate("2026-06-22")} ${formatClock("08:05")}`;
  if (user) first?.push(text);
  return <><output aria-label="Account format">{user ? text : "signed out"}</output>
    <input aria-label="Unsaved draft" defaultValue="keep me" />
    <button onClick={() => void refreshUser()}>refresh format</button>
    <button onClick={logout}>end format session</button>
    <button onClick={() => void login("format@example.com", "test")}>start format session</button></>;
}
describe("confirmed account format publication", () => {
  afterEach(clearUserFormatPreferences);
  it("installs preferences before the first protected render and ignores legacy keys", async () => {
    localStorage.setItem("mm_date_style", "mdy");
    localStorage.setItem("mm_time_style", "h12");
    vi.mocked(api.me).mockResolvedValue(gbFormatMe);
    const first: string[] = [];
    const view = render(<AuthProvider><FormatProbe first={first} /></AuthProvider>);
    await screen.findByText("22/06/2026 08:05");
    expect(first.every(text => text === "22/06/2026 08:05")).toBe(true);
    view.unmount();
    expect(getFormatContext().country).toBeNull();
    expect(getDateStyle()).toBe("auto");
  });
  it("updates mounted labels without losing draft or focus and retains preferences on unreachable refresh", async () => {
    vi.mocked(api.me).mockResolvedValue(gbFormatMe);
    render(<AuthProvider><FormatProbe /></AuthProvider>);
    await screen.findByText("22/06/2026 08:05");
    const draft = screen.getByLabelText("Unsaved draft") as HTMLInputElement;
    fireEvent.change(draft, { target: { value: "edited" } }); draft.focus();
    vi.mocked(api.me).mockResolvedValue({ ...gbFormatMe, country: "US" });
    fireEvent.click(screen.getByText("refresh format"));
    await screen.findByText("06/22/2026 8:05 AM");
    expect(draft.value).toBe("edited"); expect(document.activeElement).toBe(draft);
    vi.mocked(api.me).mockRejectedValue(new NetworkError());
    fireEvent.click(screen.getByText("refresh format"));
    await act(async () => {});
    expect(screen.getByText("06/22/2026 8:05 AM")).toBeTruthy();
  });
  it("refuses an old account response after sign-out and a new sign-in", async () => {
    const stale = deferred<Me>();
    vi.mocked(api.me).mockReturnValueOnce(stale.promise).mockResolvedValue({ ...gbFormatMe, id: "format-B", country: "US" });
    vi.mocked(api.opaqueLogin).mockImplementation(async () => {
      await saveTokens({ access_token: "B" });
      return browserAccess(1, "B");
    });
    render(<AuthProvider><FormatProbe /></AuthProvider>);
    fireEvent.click(screen.getByText("end format session"));
    expect(getFormatContext().country).toBeNull();
    fireEvent.click(screen.getByText("start format session"));
    await screen.findByText("06/22/2026 8:05 AM");
    await act(async () => stale.resolve(gbFormatMe));
    expect(screen.getByText("06/22/2026 8:05 AM")).toBeTruthy();
  });
});

it("clears the old context immediately when another entry point replaces session tokens", async () => {
  vi.mocked(api.me).mockResolvedValueOnce(gbFormatMe);
  render(<AuthProvider><FormatProbe /></AuthProvider>);
  await screen.findByText("22/06/2026 08:05");
  const next = deferred<Me>(); vi.mocked(api.me).mockReturnValue(next.promise);
  await act(async () => { await saveTokens({ access_token: "B" }); });
  fireEvent.click(screen.getByText("refresh format"));
  expect(getFormatContext().country).toBeNull();
  expect(screen.getByText("signed out")).toBeTruthy();
  await act(async () => next.resolve({ ...gbFormatMe, id: "B", country: "US" }));
  expect(screen.getByText("06/22/2026 8:05 AM")).toBeTruthy();
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RealtimeBridge } from "@/components/RealtimeBridge";
it("applies a real profile stream event without remounting a focused draft", async () => {
  let stream: ProfileStream | undefined;
  class ProfileStream {
    onopen: (() => void) | null = null;
    onmessage: ((event: { data: string }) => void) | null = null;
    onerror: (() => void) | null = null;
    constructor(_url: string) { stream = this; }
    addEventListener() {}
    close() {}
  }
  vi.stubGlobal("EventSource", ProfileStream);
  vi.stubGlobal("fetch", vi.fn(async () => jsonResp(200, { ticket: "synthetic-format-ticket" })));
  const me = { ...gbFormatMe, units: [] };
  vi.mocked(api.me).mockResolvedValue(me);
  render(<QueryClientProvider client={new QueryClient()}><AuthProvider>
    <RealtimeBridge /><FormatProbe />
  </AuthProvider></QueryClientProvider>);
  await screen.findByText("22/06/2026 08:05");
  await waitFor(() => expect(stream).toBeDefined());
  const draft = screen.getByLabelText("Unsaved draft") as HTMLInputElement;
  fireEvent.change(draft, { target: { value: "still editing" } }); draft.focus();
  vi.mocked(api.me).mockResolvedValue({ ...me, country: "US" });
  await act(async () => { stream!.onmessage!({ data: JSON.stringify({ resource: "profile" }) }); });
  expect(await screen.findByText("06/22/2026 8:05 AM")).toBeTruthy();
  expect(draft.value).toBe("still editing"); expect(document.activeElement).toBe(draft);
});

// Twins: native AccountFormatPreferences tests. Exercise the actual provider revision fence.
it("rejects an earlier timezone receipt after a later style receipt without reverting mounted labels", async () => {
  let timezone!: () => Promise<void>, style!: () => Promise<void>;
  const slow = deferred<Me>(), fast = deferred<Me>();
  function Saves() {
    const { beginProfileRequest, applyProfileUpdate } = useAuth();
    const issue = async (receipt: Promise<Me>) => {
      const epoch = sessionEpoch(), request = beginProfileRequest!();
      const me = await receipt;
      return applyProfileUpdate!(me, epoch, request);
    };
    timezone = async () => { await issue(slow.promise); };
    style = async () => { await issue(fast.promise); };
    return <FormatProbe />;
  }
  vi.mocked(api.me).mockResolvedValue(gbFormatMe);
  render(<AuthProvider><Saves /></AuthProvider>);
  await waitFor(() => expect(screen.getByLabelText("Account format").textContent).toBe("22/06/2026 08:05"));
  const earlier = timezone(), later = style();
  await act(async () => { fast.resolve({ ...gbFormatMe, timezone: "Asia/Tokyo", date_style: "mdy" }); await later; });
  expect(getDateStyle()).toBe("mdy");
  await act(async () => { slow.resolve({ ...gbFormatMe, timezone: "Asia/Tokyo" }); await earlier; });
  expect(getDateStyle()).toBe("mdy");
  expect(screen.getByLabelText("Account format").textContent).toBe("06/22/2026 08:05");
});

// Twins: Android AccountFormatPreferencesTest ↔ iOS AccountFormatPreferencesTests.
// Exercise the actual Settings caller and provider together; neither fence is mocked.
import { FormatCard } from "@/pages/SettingsPage";

it.each(["timezone first", "style first"])("accepts issued saves in %s completion order with reconciliation offline", async (order) => {
  const timezone = deferred<Me>(), style = deferred<Me>();
  vi.mocked(api.me).mockResolvedValueOnce(gbFormatMe).mockRejectedValue(new NetworkError());
  vi.mocked(api.updateProfile).mockImplementation(patch => patch.timezone ? timezone.promise : style.promise);
  render(<AuthProvider><FormatCard /><FormatProbe /></AuthProvider>);
  await waitFor(() => expect(screen.getByLabelText("Account format").textContent).toBe("22/06/2026 08:05"));
  fireEvent.change(screen.getByRole("combobox", { name: "Timezone" }), { target: { value: "Asia/Tokyo" } });
  fireEvent.mouseDown(screen.getByRole("option", { name: "Asia/Tokyo" }));
  fireEvent.change(screen.getByRole("combobox", { name: "Date format" }), { target: { value: "mdy" } });
  await waitFor(() => expect(api.updateProfile).toHaveBeenCalledTimes(2));
  const tzMe = { ...gbFormatMe, timezone: "Asia/Tokyo" };
  const latest = { ...tzMe, date_style: "mdy" } as Me;
  if (order === "timezone first") {
    await act(async () => { timezone.resolve(tzMe); });
    expect(getDateStyle()).toBe("auto");
    await act(async () => { style.resolve(latest); });
  } else {
    await act(async () => { style.resolve(latest); });
    await screen.findAllByText("Saved");
    await act(async () => { timezone.resolve(tzMe); });
  }
  await screen.findAllByText("Saved");
  expect(getDateStyle()).toBe("mdy");
  expect(screen.getByLabelText("Account format").textContent).toBe("06/22/2026 08:05");
});

it("fences a reconciliation read issued before a later accepted save", async () => {
  const stale = deferred<Me>(), latest = deferred<Me>();
  vi.mocked(api.me).mockResolvedValueOnce(gbFormatMe).mockReturnValueOnce(stale.promise);
  vi.mocked(api.updateProfile).mockReturnValue(latest.promise);
  render(<AuthProvider><FormatCard /><FormatProbe /></AuthProvider>);
  await waitFor(() => expect(screen.getByLabelText("Account format").textContent).toBe("22/06/2026 08:05"));
  fireEvent.click(screen.getByText("refresh format"));
  await waitFor(() => expect(api.me).toHaveBeenCalledTimes(2));
  fireEvent.change(screen.getByRole("combobox", { name: "Date format" }), { target: { value: "mdy" } });
  await waitFor(() => expect(api.updateProfile).toHaveBeenCalledTimes(1));
  await act(async () => { latest.resolve({ ...gbFormatMe, date_style: "mdy" }); });
  await screen.findAllByText("Saved");
  await act(async () => { stale.resolve(gbFormatMe); });
  expect(getDateStyle()).toBe("mdy");
});

it("publishes no pending save while server logout is gated", async () => {
  const logout = deferred<void>(), save = deferred<Me>();
  vi.mocked(api.me).mockResolvedValue(gbFormatMe);
  vi.stubGlobal("fetch", vi.fn(async () => {
    await logout.promise;
    return new Response(null, { status: 204 });
  }));
  vi.mocked(api.updateProfile).mockReturnValue(save.promise);
  render(<AuthProvider><FormatCard /><FormatProbe /></AuthProvider>);
  await waitFor(() => expect(screen.getByLabelText("Account format").textContent).toBe("22/06/2026 08:05"));
  fireEvent.change(screen.getByRole("combobox", { name: "Date format" }), { target: { value: "mdy" } });
  await waitFor(() => expect(api.updateProfile).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByText("end format session"));
  expect(hasSession()).toBe(false); // web tears down synchronously, before the server answers
  await act(async () => { save.resolve({ ...gbFormatMe, date_style: "mdy" }); });
  expect(screen.getByLabelText("Account format").textContent).toBe("signed out");
  expect(getFormatContext().country).toBeNull();
  expect(getDateStyle()).toBe("auto");
  expect(screen.queryByText("Saved")).toBeNull();
  expect(localStorage.getItem("mm_date_style")).toBeNull(); // no web vault or unowned preference write
  await act(async () => { logout.resolve(); });
});

it("clears the rendered profile on every browser boundary even when access was already masked", async () => {
  const { browserSession, BROWSER_BOUNDARY_EVENT } = await import("@/lib/browserSession");
  vi.mocked(api.me).mockResolvedValue({ ...gbFormatMe, id: "u1" });
  render(<AuthProvider><Consumer /></AuthProvider>);
  await screen.findByText("signed in: u1");
  expect(getFormatContext().country).toBe("GB");
  const snapshot = vi.spyOn(browserSession, "snapshot").mockReturnValue(null);
  try {
    act(() => window.dispatchEvent(new CustomEvent(BROWSER_BOUNDARY_EVENT, { detail: false })));
    expect(screen.getByText("signed out")).toBeTruthy();
    expect(getFormatContext().country).toBeNull();
    expect(getDateStyle()).toBe("auto");
  } finally { snapshot.mockRestore(); }
});

describe("the server-key confirmation prompt", () => {
  type KeyRequest = { origin: string; issuerPublicKeyB64: string; recoverySha256Hex: string | null; fingerprint: string | null };
  const req = (fp: string): KeyRequest => ({ origin: "https://self.example", issuerPublicKeyB64: "issuer", recoverySha256Hex: null, fingerprint: fp });

  it("shows the fingerprint with what to compare it against, and queues a second request", async () => {
    vi.mocked(api.me).mockResolvedValue({ ...gbFormatMe, id: "u1" });
    render(<AuthProvider><Consumer /></AuthProvider>);
    await screen.findByText("signed in: u1");
    const handler = keyHandler.current!;
    let first!: Promise<boolean>, second!: Promise<boolean>;
    act(() => { first = Promise.resolve(handler(req("AAAA-1111"))); second = Promise.resolve(handler(req("BBBB-2222"))); });
    expect((await screen.findByTestId("server-key-fingerprint")).textContent).toBe("AAAA-1111");
    expect(screen.getByText(SERVER_KEY_COMPARE_COPY)).toBeTruthy();
    await armed();
    fireEvent.click(screen.getByRole("button", { name: "Trust this server" }));
    await expect(first).resolves.toBe(true);
    // The second request was not overwritten by, or answered with, the first.
    await waitFor(() => expect(screen.getByTestId("server-key-fingerprint").textContent).toBe("BBBB-2222"));
    await armed();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await expect(second).resolves.toBe(false);
    await waitFor(() => expect(screen.queryByTestId("server-key-fingerprint")).toBeNull());
  });

  /** The answer buttons arm a moment after a prompt appears: the first one too, not only the
   *  next queued request. */
  const armed = () =>
    waitFor(
      () => expect((screen.getByRole("button", { name: "Trust this server" }) as HTMLButtonElement).disabled).toBe(false),
      { timeout: SERVER_KEY_REARM_MS * 3 },
    );

  async function openTwo(a: KeyRequest, b: KeyRequest) {
    vi.mocked(api.me).mockResolvedValue({ ...gbFormatMe, id: "u1" });
    render(<AuthProvider><Consumer /></AuthProvider>);
    await screen.findByText("signed in: u1");
    const handler = keyHandler.current!;
    const settled: Array<boolean | "pending"> = ["pending", "pending"];
    act(() => {
      void Promise.resolve(handler(a)).then((v) => { settled[0] = v; });
      void Promise.resolve(handler(b)).then((v) => { settled[1] = v; });
    });
    await screen.findByTestId("server-key-fingerprint");
    await armed();
    return settled;
  }

  it("the first prompt cannot be answered until it has been on screen for a moment", async () => {
    vi.mocked(api.me).mockResolvedValue({ ...gbFormatMe, id: "u1" });
    render(<AuthProvider><Consumer /></AuthProvider>);
    await screen.findByText("signed in: u1");
    let settled: boolean | "pending" = "pending";
    act(() => { void Promise.resolve(keyHandler.current!(req("AAAA-1111"))).then((v) => { settled = v; }); });
    await screen.findByTestId("server-key-fingerprint");
    // A click already on its way when the prompt opens lands on disabled buttons.
    const trust = screen.getByRole("button", { name: "Trust this server" }) as HTMLButtonElement;
    const cancel = screen.getByRole("button", { name: "Cancel" }) as HTMLButtonElement;
    expect(trust.disabled).toBe(true);
    expect(cancel.disabled).toBe(true);
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Verify server security keys" }));
    fireEvent.click(trust);
    await act(async () => { await Promise.resolve(); });
    expect(settled).toBe("pending");
    expect(screen.getByTestId("server-key-fingerprint").textContent).toBe("AAAA-1111");
    await armed();
    fireEvent.click(screen.getByRole("button", { name: "Trust this server" }));
    await waitFor(() => expect(settled).toBe(true));
  });

  it("a double click on Trust approves only the fingerprint that was on screen", async () => {
    const settled = await openTwo(req("AAAA-1111"), req("BBBB-2222"));
    const trust = screen.getByRole("button", { name: "Trust this server" });
    fireEvent.click(trust);
    fireEvent.click(screen.getByRole("button", { name: "Trust this server" }));
    await waitFor(() => expect(settled[0]).toBe(true));
    // The second fingerprint is on screen, unanswered, its buttons off and focus on the title.
    expect(screen.getByTestId("server-key-fingerprint").textContent).toBe("BBBB-2222");
    expect(settled[1]).toBe("pending");
    expect((screen.getByRole("button", { name: "Trust this server" }) as HTMLButtonElement).disabled).toBe(true);
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Verify server security keys" }));
    expect(screen.getByRole("status").textContent).toBe(SERVER_KEY_NEXT_COPY);
    await armed();
    expect(settled[1]).toBe("pending");
    fireEvent.click(screen.getByRole("button", { name: "Trust this server" }));
    await waitFor(() => expect(settled[1]).toBe(true));
  });

  it("an identical queued request takes the first answer without a second prompt", async () => {
    const settled = await openTwo(req("AAAA-1111"), req("AAAA-1111"));
    fireEvent.click(screen.getByRole("button", { name: "Trust this server" }));
    await waitFor(() => expect(settled).toEqual([true, true]));
    await waitFor(() => expect(screen.queryByTestId("server-key-fingerprint")).toBeNull());
  });

  it("an identical queued request is refused with the first Cancel", async () => {
    const settled = await openTwo(req("AAAA-1111"), req("AAAA-1111"));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(settled).toEqual([false, false]));
    await waitFor(() => expect(screen.queryByTestId("server-key-fingerprint")).toBeNull());
  });

  // A second "Verify server security keys" prompt after the server was already trusted: an
  // epoch cached from a response while the sign-in's prompt was open asks about the issuer
  // alone, and trusting that issuer (with its recovery key) answers it.
  it("trusting a server answers a queued issuer-only request for the same key", async () => {
    const withRecovery = { ...req("AAAA-1111"), recoverySha256Hex: "ab".repeat(32) };
    const settled = await openTwo(withRecovery, { ...req("AAAA-1111"), fingerprint: null });
    fireEvent.click(screen.getByRole("button", { name: "Trust this server" }));
    await waitFor(() => expect(settled).toEqual([true, true]));
    await waitFor(() => expect(screen.queryByTestId("server-key-fingerprint")).toBeNull());
  });

  it("trusting the issuer alone does not answer a queued request that adds a recovery key", async () => {
    const settled = await openTwo(req("AAAA-1111"), { ...req("BBBB-2222"), recoverySha256Hex: "ab".repeat(32) });
    fireEvent.click(screen.getByRole("button", { name: "Trust this server" }));
    await waitFor(() => expect(settled[0]).toBe(true));
    expect(settled[1]).toBe("pending");
    expect(screen.getByTestId("server-key-fingerprint").textContent).toBe("BBBB-2222");
  });

  it("a refusal does not answer a queued issuer-only request", async () => {
    const withRecovery = { ...req("AAAA-1111"), recoverySha256Hex: "ab".repeat(32) };
    const refused = await openTwo(withRecovery, { ...req("AAAA-1111"), fingerprint: null });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(refused[0]).toBe(false));
    expect(refused[1]).toBe("pending");
    expect(screen.getByTestId("server-key-fingerprint").textContent).toBe("issuer");
  });

  it("a queued request for the same origin with a different fingerprint still prompts", async () => {
    const settled = await openTwo(req("AAAA-1111"), { ...req("CCCC-3333"), issuerPublicKeyB64: "other-issuer" });
    fireEvent.click(screen.getByRole("button", { name: "Trust this server" }));
    await waitFor(() => expect(settled[0]).toBe(true));
    expect(screen.getByTestId("server-key-fingerprint").textContent).toBe("CCCC-3333");
    expect(settled[1]).toBe("pending");
    await armed();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(settled[1]).toBe(false));
  });
});

// The server merges `onboarding`, so its receipt holds more marks than the patch sent.
it.each([
  ["done", true],
  ["skipped", false],
])("confirms an onboarding mark from a merged receipt (%s)", async (kept, confirmed) => {
  const me = { ...gbFormatMe, onboarding: { mfa_prompt: "skipped" } } as Me;
  vi.mocked(api.me).mockResolvedValue(me);
  vi.mocked(api.updateProfile).mockResolvedValue({ ...me, onboarding: { mfa_prompt: "skipped", first_steps: kept } } as Me);
  let save!: () => Promise<Me>;
  function Save() {
    const { saveSettingsProfile } = useAuth();
    save = () => saveSettingsProfile!({ onboarding: { first_steps: "done" } });
    return null;
  }
  render(<AuthProvider><FormatProbe /><Save /></AuthProvider>);
  await screen.findByText("22/06/2026 08:05");
  await act(async () => {
    if (confirmed) expect((await save()).onboarding).toMatchObject({ first_steps: "done" });
    else await expect(save()).rejects.toThrow("Preference not confirmed");
  });
});
