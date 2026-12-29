// Sign-in on a bad network. The form turned every failure that wasn't an ApiError into its
// own fallback — so a sign-in that never reached DossierMD read "Could not sign in", a 2FA code
// that was dropped on the wire read "Invalid code", and a passkey read "failed or was cancelled".
// The user retyped a correct password, or a code that had been right, into a link that was down.
//
// The story harness (vitest.setup.ts) globally vi.mock()s "@/lib/api" and answers every
// mutation-named method (demoSession included) itself; undo that so a spy can make one fail.
import { vi } from "vitest";
vi.unmock("@/lib/api");
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { api, ApiError, NetworkError } from "@/lib/api";
import { AuthContext } from "@/providers/AuthProvider";
import { LoginPage } from "./LoginPage";
import { accountPolicy } from "@/components/AccountAcceptanceFields.fixtures";
import { eeWeb } from "#extension/web";

it("holds only password sign-in for the advertised wait and enables explicit Retry", async () => {
  vi.useFakeTimers();
  const login = vi.fn().mockRejectedValue(Object.assign(new ApiError(429, "raw limit"), {
    retryAfterSeconds: 120, retryDeadlineEpochSeconds: Date.now() / 1000 + 120,
  }));
  renderLogin(authStub({ login }));
  await act(async () => submitPassword());
  expect(screen.getByText("Too many attempts. Try again in 2 minutes.")).toBeTruthy();
  expect(screen.getByLabelText("Email")).toHaveProperty("value", "a@example.com");
  expect(screen.getByLabelText("Password")).toHaveProperty("value", "correct horse");
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "edited@example.com" } });
  expect(screen.getByRole("button", { name: "Sign in" })).toHaveProperty("disabled", true);
  expect(screen.getByRole("button", { name: /Sign in with a passkey/ })).toHaveProperty("disabled", false);
  expect(screen.getByRole("link", { name: "Reset password" }).getAttribute("href")).toBe("/forgot");
  await act(async () => vi.advanceTimersByTimeAsync(120_000));
  expect(screen.getByRole("button", { name: "Retry" })).toHaveProperty("disabled", false);
  expect(login).toHaveBeenCalledTimes(1);
  vi.useRealTimers();
});

it("keeps the password wait after the real cookie sign-in reservation", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: { code: "rate_limited" } }), {
    status: 429, headers: { "content-type": "application/json", "Retry-After": "120" },
  })));
  renderLogin(authStub({ login: async () => { await api.opaqueLoginFinish({ ceremony_id: "ceremony", ke3: "proof" }); return null; } }));
  submitPassword();
  expect(await screen.findByText("Too many attempts. Try again in 2 minutes.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Sign in" })).toHaveProperty("disabled", true);
  expect(screen.getByLabelText("Password")).toHaveProperty("value", "correct horse");
  vi.unstubAllGlobals();
});

it("uses the fixed invalid-sign-in and passkey-cancellation sentences", async () => {
  renderLogin(authStub({ login: vi.fn().mockRejectedValue(new ApiError(401, "invalid credentials")),
    loginWithPasskey: vi.fn().mockRejectedValue(new DOMException("cancel", "NotAllowedError")) }));
  submitPassword();
  expect(await screen.findByText("We couldn't sign you in. Check your email and password, or reset your password.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /Sign in with a passkey/ }));
  expect(await screen.findByText("Passkey sign-in was cancelled or no passkey was available. Try again, or use your password.")).toBeTruthy();
});

it("announces passkey cancellation while password sign-in is still waiting", async () => {
  renderLogin(authStub({ login: vi.fn().mockRejectedValue(new ApiError(429, "raw limit")),
    loginWithPasskey: vi.fn().mockRejectedValue(new DOMException("cancel", "NotAllowedError")) }));
  submitPassword();
  await screen.findByText("Too many attempts. Try again in 1 minute.");
  fireEvent.click(screen.getByRole("button", { name: /Sign in with a passkey/ }));
  expect(await screen.findByText("Passkey sign-in was cancelled or no passkey was available. Try again, or use your password.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Sign in" })).toHaveProperty("disabled", true);
});

it("offers Create an account only while the server takes sign-ups", async () => {
  const policy = vi.spyOn(api, "accountPolicy").mockResolvedValue({ ...accountPolicy, signup_closed_message: null });
  const open = renderLogin(authStub());
  expect(await screen.findByRole("link", { name: "Create an account" })).toBeTruthy();
  open.unmount();
  policy.mockResolvedValue({ ...accountPolicy, signup_closed_message: "By invitation only." });
  renderLogin(authStub());
  await waitFor(() => expect(screen.queryByRole("link", { name: "Create an account" })).toBeNull());
  expect(policy).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("link", { name: "How it works" })).toBeTruthy();
  policy.mockRestore();
});

type AuthValue = NonNullable<React.ContextType<typeof AuthContext>>;

function authStub(overrides: Partial<AuthValue> = {}): AuthValue {
  return {
    user: null,
    loading: false,
    sessionUnverified: false,
    login: vi.fn(async () => null),
    completeTwofa: vi.fn(async () => {}),
    loginWithPasskey: vi.fn(async () => {}),
    logout: vi.fn(),
    refreshUser: vi.fn(async () => {}),
    ...overrides,
  };
}

function renderLogin(auth: AuthValue, search = "") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthContext.Provider value={auth}>
        <MemoryRouter initialEntries={[{ pathname: "/login", search, state: { from: "/people" } }]}>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route path="/people" element={<p>where the user was going</p>} />
            <Route path="/forgot" element={<p>forgot password page</p>} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
}

function submitPassword() {
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "a@example.com" } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("leaving the page during a sign-in", () => {
  it("ends the passkey step that is waiting, and only then", async () => {
    let signal: AbortSignal | undefined;
    const completePasskeyFactor = vi.fn((_challenge: string, leaving?: AbortSignal) => { signal = leaving; return new Promise<void>(() => {}); });
    const auth = authStub({ login: vi.fn(async () => ({ passkey: "factor-challenge" })), completePasskeyFactor });
    const page = render(<StrictMode><QueryClientProvider client={new QueryClient()}><AuthContext.Provider value={auth}>
      <MemoryRouter><LoginPage /></MemoryRouter></AuthContext.Provider></QueryClientProvider></StrictMode>);
    submitPassword();
    await waitFor(() => expect(signal).toBeDefined());
    expect(signal!.aborted).toBe(false);
    page.unmount();
    expect(signal!.aborted).toBe(true);
  });

  it("asks for no passkey when the password's answer comes after the person left", async () => {
    let answer!: (value: { passkey: string }) => void;
    const completePasskeyFactor = vi.fn(async () => {});
    const page = renderLogin(authStub({ login: vi.fn(() => new Promise<{ passkey: string }>((resolve) => { answer = resolve; })), completePasskeyFactor }));
    submitPassword();
    await waitFor(() => expect(answer).toBeDefined());
    page.unmount();
    answer({ passkey: "factor-challenge" });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(completePasskeyFactor).not.toHaveBeenCalled();
  });
});

describe("a password whose account's factor is a passkey", () => {
  const cancelled = "Passkey check was cancelled. Try again.";
  const unavailable = "This device can't use passkeys. Sign in on a device that can, reset your password, or add an authenticator app.";
  const passkeyLogin = () => vi.fn(async () => ({ passkey: "factor-challenge" }));

  it("runs the assertion at once and reaches where the user was going", async () => {
    const completePasskeyFactor = vi.fn(async () => {});
    renderLogin(authStub({ login: passkeyLogin(), completePasskeyFactor }));
    submitPassword();
    expect(await screen.findByText("where the user was going")).toBeTruthy();
    expect(completePasskeyFactor).toHaveBeenCalledWith("factor-challenge", expect.any(AbortSignal));
  });

  it("carries the owner lane: a sign-in code's proof goes with the password, the challenge alone finishes", async () => {
    const exchange = vi.spyOn(api, "exchangeSigninLink").mockResolvedValue({ attempt_grant: "owner-grant", expires_in: 300 });
    const login = passkeyLogin();
    const completePasskeyFactor = vi.fn(async () => {});
    renderLogin(authStub({ login, completePasskeyFactor }));
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "a@example.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
    fireEvent.change(screen.getByLabelText("Sign-in code"), { target: { value: "00000-00000-00000-00000-000001" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await screen.findByText("Sign-in code accepted. Enter your password to continue.");
    submitPassword();
    await screen.findByText("where the user was going");
    expect(login).toHaveBeenCalledWith("a@example.com", "correct horse", { preauth_nonce: exchange.mock.calls[0][0].preauth_nonce, attempt_grant: "owner-grant" });
    expect(completePasskeyFactor.mock.calls[0]).toEqual(["factor-challenge", expect.any(AbortSignal)]);
  });

  it("a cancelled ceremony stays on the step and Try again runs it once more", async () => {
    const completePasskeyFactor = vi.fn<(challenge: string) => Promise<void>>()
      .mockRejectedValueOnce(new DOMException("cancel", "NotAllowedError")).mockResolvedValueOnce();
    renderLogin(authStub({ login: passkeyLogin(), completePasskeyFactor }));
    submitPassword();
    expect(await screen.findByText(cancelled)).toBeTruthy();
    expect(screen.queryByText("where the user was going")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Use a passkey" }));
    expect(await screen.findByText("where the user was going")).toBeTruthy();
    expect(completePasskeyFactor).toHaveBeenCalledTimes(2);
  });

  it("a device that can't do passkeys is told what else works", async () => {
    renderLogin(authStub({ login: passkeyLogin(), completePasskeyFactor: vi.fn().mockRejectedValue(new Error("WebAuthn is not supported in this browser")) }));
    submitPassword();
    expect(await screen.findByText(unavailable)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Reset password" }).getAttribute("href")).toBe("/forgot");
  });

  it("shows the server's factor failure and keeps the step", async () => {
    renderLogin(authStub({ login: passkeyLogin(), completePasskeyFactor: vi.fn().mockRejectedValue(new ApiError(400, "Could not verify that passkey. Try again.")) }));
    submitPassword();
    expect(await screen.findByText("Could not verify that passkey. Try again.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Use a passkey" })).toBeTruthy();
  });

  it("an expired challenge goes back to the password", async () => {
    renderLogin(authStub({ login: passkeyLogin(), completePasskeyFactor: vi.fn().mockRejectedValue(new ApiError(400, "challenge expired, sign in again")) }));
    submitPassword();
    expect(await screen.findByText("This sign-in attempt is no longer valid. Sign in again.")).toBeTruthy();
    expect(screen.getByLabelText("Password")).toBeTruthy();
  });

  it("holds the retry for a rate limit", async () => {
    renderLogin(authStub({ login: passkeyLogin(), completePasskeyFactor: vi.fn().mockRejectedValue(new ApiError(429, "raw limit")) }));
    submitPassword();
    expect(await screen.findByText("Too many attempts. Try again in 1 minute.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Use a passkey" })).toHaveProperty("disabled", true);
  });

  it("Back returns to the form", async () => {
    renderLogin(authStub({ login: passkeyLogin(), completePasskeyFactor: vi.fn().mockRejectedValue(new DOMException("cancel", "NotAllowedError")) }));
    submitPassword();
    await screen.findByText(cancelled);
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByRole("button", { name: "Sign in" })).toBeTruthy();
  });
});

it("passkey sign-in shows the enrolled factor step before navigating", async () => {
  const completeTwofa = vi.fn(async () => {});
  renderLogin(authStub({ loginWithPasskey: vi.fn(async () => "passkey-challenge"), completeTwofa }));
  fireEvent.click(screen.getByRole("button", { name: /Sign in with a passkey/ }));
  fireEvent.change(await screen.findByLabelText("Authentication code"), { target: { value: "123456" } });
  expect(screen.queryByText("where the user was going")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Verify" }));
  expect(await screen.findByText("where the user was going")).toBeTruthy();
  expect(completeTwofa).toHaveBeenCalledWith("passkey-challenge", "123456", undefined, expect.any(AbortSignal));
});

beforeEach(() => {
  // The "Try the demo" probe is not what these tests are about; answer it without a network.
  vi.spyOn(api, "instanceInfo").mockResolvedValue({ demo_enabled: false } as Awaited<
    ReturnType<typeof api.instanceInfo>
  >);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("LoginPage account closure notice", () => {
  it("announces accepted closure when the closed flag is present", () => {
    renderLogin(authStub(), "?closed=1");
    expect(screen.getByRole("status").textContent).toBe(
      "Your account is closed. Deletion finishes within minutes.",
    );
  });

  it("does not show an account closure notice on an ordinary sign-in", () => {
    renderLogin(authStub());
    expect(screen.queryByText(/Your account is closed/)).toBeNull();
  });
});

describe("LoginPage on a network that isn't answering", () => {
  it("says it can't reach DossierMD instead of calling the sign-in failed", async () => {
    renderLogin(authStub({ login: vi.fn().mockRejectedValue(new NetworkError()) }));

    submitPassword();

    expect(await screen.findByText(/Can't reach DossierMD/)).toBeTruthy();
    expect(screen.queryByText("Could not sign in. Please try again.")).toBeNull();
  });

  it("does not call a 2FA code that never arrived invalid", async () => {
    renderLogin(
      authStub({
        login: vi.fn(async () => "challenge-1"),
        completeTwofa: vi.fn().mockRejectedValue(new NetworkError()),
      }),
    );
    submitPassword();
    fireEvent.change(await screen.findByLabelText("Authentication code"), {
      target: { value: "123456" },
    });

    fireEvent.click(screen.getByRole("button", { name: "Verify" }));

    expect(await screen.findByText(/Can't reach DossierMD/)).toBeTruthy();
    expect(screen.queryByText("Invalid code. Try again.")).toBeNull();
  });

  it("does not call a passkey sign-in that never arrived cancelled", async () => {
    renderLogin(authStub({ loginWithPasskey: vi.fn().mockRejectedValue(new NetworkError()) }));

    fireEvent.click(screen.getByRole("button", { name: /Sign in with a passkey/ }));

    expect(await screen.findByText(/Can't reach DossierMD/)).toBeTruthy();
    expect(screen.queryByText("Passkey sign-in failed or was cancelled.")).toBeNull();
  });

  it("keeps Forgot password? usable while a sign-in is still waiting", async () => {
    // A sign-in on the wire: the form is busy, but the way out must not be.
    renderLogin(authStub({ login: vi.fn(() => new Promise<string | null>(() => {})) }));
    submitPassword();
    expect((screen.getByRole("button", { name: /Sign in$/ }) as HTMLButtonElement).disabled).toBe(
      true,
    );

    const forgot = screen.getByRole("link", { name: "Forgot password?" });
    expect(forgot.getAttribute("aria-disabled")).toBeNull();
    fireEvent.click(forgot);

    expect(await screen.findByText("forgot password page")).toBeTruthy();
  });

  // The demo entrance is the hosted extension's slot (eeWeb.LoginDemoEntry).
  it.skipIf(eeWeb.LoginDemoEntry === null)("aDemoStartThatCannotReachTheServerSaysSo", async () => {
    vi.spyOn(api, "instanceInfo").mockResolvedValue({ demo_enabled: true } as Awaited<
      ReturnType<typeof api.instanceInfo>
    >);
    vi.spyOn(api, "demoSession").mockRejectedValue(new NetworkError());
    renderLogin(authStub());

    fireEvent.click(await screen.findByRole("button", { name: "Open the demo" }));

    expect(await screen.findByText(/Can't reach DossierMD/)).toBeTruthy();
    expect(screen.queryByText("The demo is not available right now.")).toBeNull();
  });

  // The spinner sits beside the button's own label, so it is decorative: announced, it renamed
  // the button "Loading Sign in". Busy-ness is aria-busy's job.
  it("theBusySignInButtonIsNamedSignIn", () => {
    renderLogin(authStub({ login: vi.fn(() => new Promise<string | null>(() => {})) }));
    submitPassword();

    const button = screen.getByRole("button", { name: "Sign in" });
    expect(button.getAttribute("aria-busy")).toBe("true");
    expect((button as HTMLButtonElement).disabled).toBe(true);
  });

  it("a passkey sign-in lands where the user was going, as the password one does", async () => {
    // When the /me behind it couldn't be read, the provider holds the session unverified and
    // `user` stays null — so the login route never redirects on its own, and the page must go
    // to the protected route (which shows "Can't connect" with Retry) itself.
    renderLogin(authStub());

    fireEvent.click(screen.getByRole("button", { name: /Sign in with a passkey/ }));

    expect(await screen.findByText("where the user was going")).toBeTruthy();
  });
});

describe("LoginPage second-factor sign-in restart", () => {
  it.each(["invalid challenge", "challenge expired, sign in again", "challenge already used, sign in again", "session expired, sign in again"])("returns to password sign-in for 401 %s", async (message) => {
    const login = vi.fn(async () => "challenge");
    const completeTwofa = vi.fn().mockRejectedValueOnce(new ApiError(401, message)).mockResolvedValue(undefined);
    renderLogin(authStub({ login, completeTwofa }));
    submitPassword();
    fireEvent.change(await screen.findByLabelText("Authentication code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Verify" }));
    expect(await screen.findByText("This sign-in attempt is no longer valid. Sign in again.")).toBeTruthy();
    expect(screen.getByLabelText("Password")).toBeTruthy();
    expect(screen.queryByLabelText("Authentication code")).toBeNull();
    expect(screen.queryByText("where the user was going")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    const code = await screen.findByLabelText("Authentication code");
    expect((code as HTMLInputElement).value).toBe("");
    fireEvent.change(code, { target: { value: "654321" } });
    fireEvent.click(screen.getByRole("button", { name: "Verify" }));
    await screen.findByText("where the user was going");
    expect(login).toHaveBeenCalledTimes(2);
    expect(completeTwofa).toHaveBeenCalledTimes(2);
  });

  it.each([[401, "invalid code"], [400, "challenge expired, sign in again"]])("keeps the code step for %s %s", async (status, message) => {
    renderLogin(authStub({ login: vi.fn(async () => "challenge"), completeTwofa: vi.fn().mockRejectedValue(new ApiError(status as number, message as string)) }));
    submitPassword();
    fireEvent.change(await screen.findByLabelText("Authentication code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Verify" }));
    expect(await screen.findByText(message)).toBeTruthy();
    expect(screen.getByLabelText("Authentication code")).toBeTruthy();
    expect(screen.queryByLabelText("Password")).toBeNull();
  });
});

describe("LoginPage and the encryption keys", () => {
  const unverified = "Couldn't check that this is the right DossierMD server. Try again.";
  const locked = "Couldn't unlock your encryption keys on this device. Sign in again.";
  /** What api.ts throws when a sign-in answered but its vault stayed locked (session given up). */
  const abandoned = () => new ApiError(0, locked, { code: "signin_abandoned" });

  it("says the server's keys could not be verified, not that the sign-in failed", async () => {
    renderLogin(authStub({ login: vi.fn().mockRejectedValue(new ApiError(0, unverified)) }));
    submitPassword();
    expect(await screen.findByText(unverified)).toBeTruthy();
    expect(screen.queryByText("where the user was going")).toBeNull();
  });

  it("says the keys could not be unlocked when the sign-in answered but the vault stayed locked", async () => {
    renderLogin(authStub({ login: vi.fn().mockRejectedValue(abandoned()) }));
    submitPassword();
    expect(await screen.findByText(locked)).toBeTruthy();
    expect(screen.queryByText("where the user was going")).toBeNull();
  });

  it("goes back to the password step when the vault stays locked after the code", async () => {
    renderLogin(authStub({ login: vi.fn(async () => "challenge"), completeTwofa: vi.fn().mockRejectedValue(abandoned()) }));
    submitPassword();
    fireEvent.change(await screen.findByLabelText("Authentication code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Verify" }));
    expect(await screen.findByText(locked)).toBeTruthy();
    // The challenge is spent with the session: only a fresh password step can continue.
    expect(screen.getByLabelText("Password")).toBeTruthy();
    expect(screen.queryByLabelText("Authentication code")).toBeNull();
  });

  it("goes back to the password step when the vault stays locked after the passkey", async () => {
    renderLogin(authStub({ login: vi.fn(async () => ({ passkey: "factor-challenge" })), completePasskeyFactor: vi.fn().mockRejectedValue(abandoned()) }));
    submitPassword();
    expect(await screen.findByText(locked)).toBeTruthy();
    expect(screen.getByLabelText("Password")).toBeTruthy();
  });

  it("labels the Secret Key field without an encryption claim", async () => {
    renderLogin(authStub());
    fireEvent.click(screen.getByRole("button", { name: "Use a Secret Key" }));
    expect(screen.getByLabelText("Secret Key")).toBeTruthy();
  });
});

function LocationProbe() {
  const location = useLocation();
  return <output>{`${location.pathname}${location.search}${location.hash}`}</output>;
}

describe("LoginPage destination handoff", () => {
  it("navigates to the preserved destination after passkey sign-in", async () => {
    const loginWithPasskey = vi.fn().mockResolvedValue(undefined);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <AuthContext.Provider value={authStub({ loginWithPasskey })}>
          <MemoryRouter
            initialEntries={[
              {
                pathname: "/login",
                state: { from: "/settings#plan" },
              },
            ]}
          >
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route path="*" element={<LocationProbe />} />
            </Routes>
          </MemoryRouter>
        </AuthContext.Provider>
      </QueryClientProvider>,
    );

    await userEvent.click(screen.getByRole("button", { name: /sign in with a passkey/i }));

    expect(loginWithPasskey).toHaveBeenCalledWith(undefined, expect.any(AbortSignal));
    expect((await screen.findByRole("status")).textContent).toBe(
      "/settings#plan",
    );
  });
});

it.each([
  "Update your browser or allow site storage to sign in securely.",
  "Allow cookies for this site to stay signed in.",
  "Signed out on this browser. We couldn't reach DossierMD to end the server session. We'll retry when you're connected.",
  "Sign in again when you're connected. Your saved records are safe.",
])("shows session recovery guidance: %s", (message) => {
  renderLogin(authStub({ sessionMessage: message }));
  expect(screen.getByRole("status").textContent).toBe(message);
});

// The demo entrance and its signed-in notice are the hosted extension's slots.
describe.skipIf(eeWeb.LoginDemoEntry === null)("LoginPage demo intent", () => {
  it.each([{ user: { is_demo: false } as AuthValue["user"] },
    { user: { is_demo: true } as AuthValue["user"] }, { sessionUnverified: true }])(
    "protects a live/demo/unverified identity: %j", async (state) => {
      vi.spyOn(api, "instanceInfo").mockResolvedValue({ demo_enabled: true });
      const mint = vi.spyOn(api, "demoSession");
      renderLogin(authStub(state));
      expect(await screen.findByText("You're signed in to your record. Open the demo in a separate browser profile.")).toBeTruthy();
      expect(screen.getByRole("link", { name: "Return to my record" }).getAttribute("href")).toBe("/");
      expect(screen.queryByRole("button", { name: "Open the demo" })).toBeNull();
      expect(mint).not.toHaveBeenCalled();
    });
  it("does not offer issuance while bootstrap is checking", async () => {
    vi.spyOn(api, "instanceInfo").mockResolvedValue({ demo_enabled: true });
    renderLogin(authStub({ loading: true }));
    expect(screen.getByRole("status").textContent).toBe("Loading…");
    expect(screen.queryByLabelText("Email")).toBeNull();
    expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull();
    expect(screen.queryByRole("button", { name: /demo/i })).toBeNull();
  });
});

it.skipIf(eeWeb.LoginDemoEntry !== null)("a build without the demo slot offers no demo, and a signed-in visitor a way back", async () => {
  vi.spyOn(api, "instanceInfo").mockResolvedValue({ demo_enabled: true });
  const mint = vi.spyOn(api, "demoSession");
  renderLogin(authStub({ user: { is_demo: false } as AuthValue["user"] }));
  expect(screen.getByRole("link", { name: "Return to my record" }).getAttribute("href")).toBe("/");
  expect(screen.queryByRole("button", { name: /demo/i })).toBeNull();
  expect(api.instanceInfo).not.toHaveBeenCalled();
  expect(mint).not.toHaveBeenCalled();
});

it.each([false, true])("uses copied owner code through password/factor to /people with ordinary wait = %s", async waiting => {
  const exchange = vi.spyOn(api, "exchangeSigninLink").mockResolvedValue({ attempt_grant: "owner-grant", expires_in: 300 });
  const login = vi.fn().mockResolvedValue("owner-factor");
  if (waiting) login.mockRejectedValueOnce(new ApiError(429, "limit"));
  const completeTwofa = vi.fn().mockResolvedValue(undefined);
  renderLogin(authStub({ login, completeTwofa }));
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "a@example.com" } });
  if (waiting) {
    submitPassword();
    await screen.findByText("Too many attempts. Try again in 1 minute.");
  }
  fireEvent.click(screen.getByRole("button", { name: "Enter sign-in code" }));
  fireEvent.change(screen.getByLabelText("Sign-in code"), { target: { value: "00000-00000-00000-00000-000001" } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByText("Sign-in code accepted. Enter your password to continue.");
  expect(login).toHaveBeenCalledTimes(waiting ? 1 : 0);
  submitPassword();
  const body = exchange.mock.calls[0][0];
  expect(body).toMatchObject({ email: "a@example.com", code: "00000000000000000000000001", stage: "primary" });
  expect(body.preauth_nonce).toMatch(/^[A-Za-z0-9_-]{43}$/);
  expect(login).toHaveBeenCalledWith("a@example.com", "correct horse", { preauth_nonce: body.preauth_nonce, attempt_grant: "owner-grant" });
  fireEvent.change(await screen.findByLabelText("Authentication code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByRole("button", { name: "Verify" }));
  expect(await screen.findByText("where the user was going")).toBeTruthy();
  expect(completeTwofa).toHaveBeenCalledWith("owner-factor", "123456", undefined, expect.any(AbortSignal));
});
