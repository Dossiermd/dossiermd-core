import { access as browserAccess } from "@/lib/browserSession.fixtures";
import { establishSession as saveTokens, storedSession, publishedSession } from "@/lib/browserSession.apiTestSupport";
// Registration used to persist the WHOLE register response: `mm-tokens` came out of signup
// holding access_token, refresh_token, token_type — and `recovery_code` + `recovery_message`,
// i.e. the 24-word last-resort key the very next screen promises we can neither see nor recover.
// The blob was only cleaned up by the next sign-in or token refresh. This pins the persisted
// shape, and that the reveal screen (with its Copy button) still gets the phrase from memory.
// The second describe pins the country collection the same form does at signup.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import { REGIONS } from "@/lib/regions";
import { codeSentCopy, RESEND_COPY } from "@/lib/emailVerification";
import { AuthContext, AuthProvider } from "@/providers/AuthProvider";
import { PublicOnly } from "@/App";
import type { RegisterResponse } from "@/lib/types";
import { RegisterPage } from "./RegisterPage";
import { accountPolicy, accountAcceptance } from "@/components/AccountAcceptanceFields.fixtures";
import vectors from "../../../tests/fixtures/password_policy_errors.json";

// The two official region hosts, as regions.ts defines them.
const EU_HOST = new URL(REGIONS.find((r) => r.id === "eu")!.origin).host;
const US_HOST = new URL(REGIONS.find((r) => r.id === "us")!.origin).host;

// vi.hoisted, not a plain const: vi.mock() is hoisted ABOVE module-level declarations, so its
// factory can only reach a value hoisted with it (a bare `const PHRASE` is still in its temporal
// dead zone when the factory runs — the file then fails to load at all).
const { PHRASE } = vi.hoisted(() => ({
  PHRASE: "zebra anchor puzzle harbour velvet cinder ladder mosaic",
}));

// The sign-up waiting for its mailed code: `api.opaqueRegister` hands the page a ceremony whose
// keys were built in the browser. The code step completes THAT (`finish(code)`: the code only,
// never the password); the password-era `api.verifySignup(email, code, password)` is not used.
// These tests pinned that plain-password call before the server gained the code-bearing finish.
const ceremony = vi.hoisted(() => ({ status: "verification_sent" as const, finish: vi.fn(), discard: vi.fn() }));

// Only the network calls are stubbed. `saveTokens` and `ApiError` stay REAL — the storage
// test below is about what the real one writes, so mocking it would pin nothing.
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    api: {
      ...actual.api,
      register: vi.fn(),
      opaqueRegister: vi.fn(),
      verifySignup: vi.fn(),
      resendSignup: vi.fn(),
      accountPolicy: vi.fn(),
      countryAvailability: vi.fn(),
    },
  };
});

// The device hint is exercised by countryGuess.test.ts; pin it here so the form starts
// from a known country rather than whatever the test runner's locale happens to be.
vi.mock("@/lib/countryGuess", () => ({ guessCountryCode: () => "GB" }));

const authStub: React.ContextType<typeof AuthContext> = {
  user: null,
  loading: false,
  sessionUnverified: false,
  login: async () => null,
  completeTwofa: async () => {},
  loginWithPasskey: async () => {},
  logout: () => {},
  refreshUser: async () => {},
};

function LocationProbe() {
  const location = useLocation();
  const from = (location.state as { from?: string } | null)?.from;
  return (
    <output data-testid="location">
      {from ?? `${location.pathname}${location.search}${location.hash}`}
    </output>
  );
}

function renderPage(path = "/register") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={authStub}>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="/register" element={<RegisterPage />} />
            <Route path="*" element={<LocationProbe />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
}

async function acceptAccountPolicy() {
  for (const statement of [accountPolicy.age_statement, accountPolicy.terms_statement, accountPolicy.health_consent_statement]) {
    await userEvent.click(await screen.findByRole("checkbox", { name: statement }));
  }
}

async function renderAndSubmit() {
  const { container } = renderPage();
  fireEvent.change(screen.getByLabelText("Your name"), { target: { value: "Ada" } });
  fireEvent.change(screen.getByLabelText("What should we call your space?"), {
    target: { value: "The Lovelaces" },
  });
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ada@example.com" } });
  fireEvent.change(screen.getByLabelText("Password"), {
    target: { value: "correct-horse-battery" },
  });
  await acceptAccountPolicy();
  fireEvent.submit(container.querySelector("form")!);
}

const available = { country: "GB", available: true, message: null };

it.each([false, true])("retains and focuses signup on a password refusal (pending=%s)", async (pending) => {
  const message = vectors.cases[0].expected!.message;
  const refusal = new ApiError(422, message, { code: "password_too_common", field: "password" }, true);
  if (pending) {
    vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
    ceremony.finish.mockRejectedValueOnce(refusal);
  } else {
    vi.mocked(api.opaqueRegister).mockRejectedValueOnce(refusal);
  }
  await renderAndSubmit();
  if (pending) {
    await screen.findByText(codeSentCopy("ada@example.com"));
    fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), { target: { value: "012345" } });
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
  }
  expect((await screen.findByRole("alert")).textContent).toBe(message);
  const password = screen.getByLabelText("Password");
  expect(document.activeElement).toBe(password);
  expect(document.getElementById(password.getAttribute("aria-describedby") ?? "")?.textContent).toBe(message);
  expect(password).toHaveProperty("value", "correct-horse-battery");
  expect(password.hasAttribute("minLength")).toBe(false);
  expect(screen.getByLabelText("Your name")).toHaveProperty("value", "Ada");
  expect(screen.getByLabelText("What should we call your space?")).toHaveProperty("value", "The Lovelaces");
  expect(screen.getByLabelText("Email")).toHaveProperty("value", "ada@example.com");
  expect(screen.getByLabelText("Country")).toHaveProperty("value", "United Kingdom");
  for (const checkbox of screen.getAllByRole("checkbox")) expect(checkbox).toHaveProperty("checked", true);
  fireEvent.change(password, { target: { value: "short" } });
  vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
  await userEvent.click(screen.getByRole("button", { name: pending ? "Restart signup" : "Create account" }));
  await screen.findByText(codeSentCopy("ada@example.com"));
  expect(api.opaqueRegister).toHaveBeenLastCalledWith(expect.objectContaining({ password: "short", acceptance: accountAcceptance }));
  expect(api.register).not.toHaveBeenCalled();
  expect(ceremony.finish).toHaveBeenCalledTimes(pending ? 1 : 0);
  expect(api.verifySignup).not.toHaveBeenCalled();
});

it("shows the server's sentence instead of the form while sign-up is by invitation only", async () => {
  const closed = "This server creates accounts by invitation only. Ask someone who uses it to invite you.";
  vi.mocked(api.accountPolicy).mockResolvedValue({ ...accountPolicy, signup_closed_message: closed });
  renderPage();
  expect((await screen.findByTestId("signup-closed")).textContent).toBe(closed);
  expect(screen.queryByLabelText("Email")).toBeNull();
  expect(screen.queryByRole("button", { name: "Create account" })).toBeNull();
  expect(api.opaqueRegister).not.toHaveBeenCalled();
});

it("opens a closed sign-up for a first-owner setup link and sends its token", async () => {
  const closed = "This server creates accounts by invitation only. Ask someone who uses it to invite you.";
  vi.mocked(api.accountPolicy).mockResolvedValue({ ...accountPolicy, signup_closed_message: closed });
  vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
  const { container } = renderPage("/register#setup=tok-123");
  fireEvent.change(await screen.findByLabelText("Your name"), { target: { value: "Ada" } });
  fireEvent.change(screen.getByLabelText("What should we call your space?"), { target: { value: "The Lovelaces" } });
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ada@example.com" } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct-horse-battery" } });
  await acceptAccountPolicy();
  expect(screen.queryByTestId("signup-closed")).toBeNull();
  fireEvent.submit(container.querySelector("form")!);
  await waitFor(() =>
    expect(api.opaqueRegister).toHaveBeenLastCalledWith(expect.objectContaining({ setup_token: "tok-123" })),
  );
});

it("keeps registration fields and account acceptance through an admission wait", async () => {
  vi.mocked(api.opaqueRegister).mockRejectedValue(new ApiError(429, "raw limit"));
  await renderAndSubmit();
  expect(await screen.findByText("Too many attempts. Try again in 1 minute.")).toBeTruthy();
  expect(screen.getByLabelText("Email")).toHaveProperty("value", "ada@example.com");
  expect(screen.getByLabelText("Password")).toHaveProperty("value", "correct-horse-battery");
  expect(screen.getByLabelText("Your name")).toHaveProperty("value", "Ada");
  expect(screen.getByRole("button", { name: "Create account" })).toHaveProperty("disabled", true);
});

it("keeps the registration wait after the real cookie sign-in reservation", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  vi.mocked(api.opaqueRegister).mockImplementation(actual.api.opaqueRegister);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: { code: "rate_limited" } }), {
    status: 429, headers: { "content-type": "application/json", "Retry-After": "120" },
  })));
  await renderAndSubmit();
  expect(await screen.findByText("Too many attempts. Try again in 2 minutes.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Create account" })).toHaveProperty("disabled", true);
  expect(screen.getByLabelText("Password")).toHaveProperty("value", "correct-horse-battery");
  vi.unstubAllGlobals();
});

// Regression: with verification on (every fresh install) the sign-up start answers
// `verification_required` and no session. The REAL client then finishes the same ceremony with
// the mailed code: the password appears in no request, and the password-era
// `/auth/register/verify` (which took `{email, code, password}`) is never called.
it("finishes a verify-first sign-up with the mailed code and never sends the password", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  const { FakeOpaqueServer, MAILED_CODE, expectNeverOnWire } = await import("@/test/opaqueServer");
  const { setServerKeyConfirmHandler, clearVaultCustody } = await import("@/lib/vaultCustody");
  const server = new FakeOpaqueServer();
  setServerKeyConfirmHandler(() => true);
  vi.mocked(api.opaqueRegister).mockImplementation(actual.api.opaqueRegister);
  vi.stubGlobal("fetch", vi.fn(server.fetch));
  try {
    await renderAndSubmit();
    expect(await screen.findByText(codeSentCopy("ada@example.com"), undefined, { timeout: 8000 })).toBeTruthy();
    expect(screen.queryByText("Could not create your account.")).toBeNull();
    expect(storedSession()).toBeNull();
    expect(server.accounts.size).toBe(0); // nothing exists before the code

    // A wrong code stays on the code step; the same ceremony takes the right one.
    fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), { target: { value: "000000" } });
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(server.requests.filter((r) => r.path === "/auth/opaque/register/finish")).toHaveLength(1));
    await screen.findByRole("alert");
    fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), { target: { value: MAILED_CODE } });
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("One last thing")).toBeTruthy();

    const paths = server.requests.map((r) => r.path);
    expect(paths).not.toContain("/auth/register/verify");
    expect(paths.filter((p) => p === "/auth/opaque/register/start")).toHaveLength(1); // one ceremony
    expect(JSON.parse(server.requests.slice(-1)[0].body).email_code).toBe(MAILED_CODE);
    expectNeverOnWire(server, "correct-horse-battery");
    expect(api.verifySignup).not.toHaveBeenCalled();
    expect(storedSession()?.access_token).toBe(`access-${server.accounts.get("ada@example.com")!.user_id}`);
  } finally {
    setServerKeyConfirmHandler(null);
    await clearVaultCustody();
    vi.unstubAllGlobals();
  }
}, 30_000);

it("resends the code for the same ceremony, and leaving the code step wipes it", async () => {
  vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
  vi.mocked(api.resendSignup).mockResolvedValue({ status: "verification_sent" } as never);
  await renderAndSubmit();
  await screen.findByText(codeSentCopy("ada@example.com"));
  await userEvent.click(screen.getByRole("button", { name: RESEND_COPY }));
  await waitFor(() => expect(api.resendSignup).toHaveBeenCalledExactlyOnceWith("ada@example.com"));
  expect(api.opaqueRegister).toHaveBeenCalledTimes(1); // a resend never starts a new ceremony
  expect(ceremony.discard).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Use a different email" }));
  expect(ceremony.discard).toHaveBeenCalled();
  expect(screen.getByLabelText("Email")).toHaveProperty("value", "ada@example.com");
});

it("returns to the form when the sign-up can no longer be completed", async () => {
  vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
  const message = "This sign-up can no longer be completed. Sign in, or reset your password.";
  ceremony.finish.mockRejectedValue(new ApiError(400, message, { code: "signup_unavailable", message }, true));
  await renderAndSubmit();
  await screen.findByText(codeSentCopy("ada@example.com"));
  fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), { target: { value: "012345" } });
  await userEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect((await screen.findByRole("alert")).textContent).toBe(message);
  expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
  expect(ceremony.discard).toHaveBeenCalled();
  expect(api.verifySignup).not.toHaveBeenCalled();
});

// The password-era code step survives only for a server that is not in the new mode and
// answered in the password-era shape (`api.opaqueRegister` decides; see lib/opaqueAccount.test.ts).
it("uses the password-era code step only when the client marked the reply as password-era", async () => {
  vi.mocked(api.opaqueRegister).mockResolvedValue({ status: "verification_sent", legacy: true } as never);
  vi.mocked(api.verifySignup).mockImplementation(() => publishedSession({ ...browserAccess(1, "tok-legacy"), recovery_code: PHRASE } as never));
  await renderAndSubmit();
  await screen.findByText(codeSentCopy("ada@example.com"));
  fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), { target: { value: "012345" } });
  await userEvent.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByText("One last thing");
  expect(api.verifySignup).toHaveBeenCalledExactlyOnceWith("ada@example.com", "012345", "correct-horse-battery");
});

// Downgrade: this browser has pinned the server's keys, and the server now answers in the
// password-era shape AND says it is not in the new mode. The pin outranks both answers: the
// sign-up is refused plainly and the password-era code step (which posts the password) never runs.
it("never takes the password-era code step once this browser has pinned the server", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  const { FakeOpaqueServer, expectNeverOnWire } = await import("@/test/opaqueServer");
  const { serverPinStorageKey } = await import("@/lib/vaultCustody");
  const { b64uEncode, ed25519PublicKeyFromSeed } = await import("@/lib/tnoCrypto");
  const server = new FakeOpaqueServer();
  server.mode = "compat";
  localStorage.setItem(serverPinStorageKey(), JSON.stringify({
    issuer_pk: b64uEncode(await ed25519PublicKeyFromSeed(new Uint8Array(32).fill(0x41))), recovery_sha256: null,
  }));
  vi.mocked(api.opaqueRegister).mockImplementation(actual.api.opaqueRegister);
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const res = await server.fetch(input, init); // recorded like every other request
    return String(input).endsWith("/auth/opaque/register/start")
      ? new Response(JSON.stringify({ status: "verification_sent" }), { status: 202, headers: { "content-type": "application/json" } })
      : res;
  }));
  await renderAndSubmit();
  expect(await screen.findByText(actual.SIGNUP_NOT_STARTED, undefined, { timeout: 8000 })).toBeTruthy();
  expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
  expect(api.verifySignup).not.toHaveBeenCalled();
  expect(server.requests.map((r) => r.path)).not.toContain("/auth/register/verify");
  expectNeverOnWire(server, "correct-horse-battery");
}, 30_000);

beforeEach(async () => {
  localStorage.clear();
  ceremony.finish.mockReset();
  ceremony.discard.mockReset();
  vi.mocked(api.accountPolicy).mockResolvedValue(accountPolicy);
  vi.mocked(api.countryAvailability).mockResolvedValue(available);
  vi.mocked(api.opaqueRegister).mockImplementation(() => publishedSession({
    ...browserAccess(1, "tok-A"),
    token_type: "bearer",
    recovery_code: PHRASE,
    recovery_message: "Write these words down — we can't recover them for you.",
  } as never));
});

afterEach(() => {
  vi.clearAllMocks();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("RegisterPage Europe steer", () => {
  function usHost() {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, host: US_HOST, search: "", assign, replace: vi.fn() });
    return assign;
  }

  it("explains US storage for Germany and still allows signup there", async () => {
    usHost();
    const { container } = renderPage("/register?country=DE");
    expect(screen.getByText(/You're signing up on our United States service/).textContent).toBe(
      "You're signing up on our United States service, so your records would be stored in the US. People in the UK, the EEA, Switzerland, the Crown Dependencies and Gibraltar usually use our Europe service, which keeps records in Europe.",
    );
    expect(screen.getByRole("button", { name: "Switch to Europe" })).toBeTruthy();
    await acceptAccountPolicy();
    expect(screen.getByRole("button", { name: "Create account" })).toHaveProperty("disabled", false);
    fireEvent.submit(container.querySelector("form")!);
    await waitFor(() => expect(api.opaqueRegister).toHaveBeenCalled());
    expect(vi.mocked(api.opaqueRegister).mock.calls[0][0].country).toBe("DE");
  });

  it("switches with country, ref and plan but no typed email, name, space or password", async () => {
    const assign = usHost();
    renderPage("/register?country=DE&ref=REF123&plan=family&email=old%40example.com&display_name=Old+name&family_name=Old+space&password=old-secret");
    fireEvent.change(screen.getByLabelText("Your name"), { target: { value: "Ada Lovelace" } });
    fireEvent.change(screen.getByLabelText("What should we call your space?"), { target: { value: "Private space" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "very-secret-password" } });
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ada+tag@example.com" } });
    await userEvent.click(screen.getByRole("button", { name: "Switch to Europe" }));
    expect(assign).toHaveBeenCalledExactlyOnceWith(
      `https://${EU_HOST}/register?plan=family&ref=REF123&country=DE&region=eu`,
    );
    expect(localStorage.getItem("dm.region")).toBe("eu");
    expect(api.opaqueRegister).not.toHaveBeenCalled();
  });

  it("keeps inbound email prefill but removes it when switching regions", async () => {
    const assign = usHost();
    renderPage("/register?email=ada%40example.com&country=DE&ref=REF123&plan=family");
    expect(screen.getByLabelText("Email")).toHaveProperty("value", "ada@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Switch to Europe" }));
    expect(assign).toHaveBeenCalledExactlyOnceWith(
      `https://${EU_HOST}/register?plan=family&ref=REF123&country=DE&region=eu`,
    );
  });

  it.each(["JE", "GG", "IM", "GI"])("offers Europe for %s", (country) => {
    usHost();
    renderPage(`/register?country=${country}`);
    expect(screen.getByRole("button", { name: "Switch to Europe" })).toBeTruthy();
  });

  it("does not offer Europe for a US country", async () => {
    usHost();
    renderPage("/register?country=US");
    expect(screen.queryByRole("button", { name: "Switch to Europe" })).toBeNull();
  });

  it("does not offer Europe on localhost", async () => {
    renderPage("/register?country=DE");
    expect(screen.queryByRole("button", { name: "Switch to Europe" })).toBeNull();
  });

  it("suppresses the steer when the country is unavailable", async () => {
    usHost();
    vi.mocked(api.countryAvailability).mockResolvedValue({ country: "DE", available: false, message: "Not available." });
    renderPage("/register?country=DE");
    await screen.findByRole("alert");
    expect(screen.queryByRole("button", { name: "Switch to Europe" })).toBeNull();
  });

  describe("US steer on the Europe host", () => {
    function euHost() {
      const assign = vi.fn();
      vi.stubGlobal("location", { ...window.location, host: EU_HOST, search: "", assign, replace: vi.fn() });
      return assign;
    }

    it("explains Europe storage for the US and still allows signup there", async () => {
      euHost();
      const { container } = renderPage("/register?country=US");
      expect(screen.getByText(/You're signing up on our Europe service/).textContent).toBe(
        "You're signing up on our Europe service, so your records would be stored in Europe. People in the United States usually use our United States service, which keeps records in the US.",
      );
      expect(screen.getByRole("button", { name: "Switch to United States" })).toBeTruthy();
      await acceptAccountPolicy();
      fireEvent.submit(container.querySelector("form")!);
      await waitFor(() => expect(api.opaqueRegister).toHaveBeenCalled());
      expect(vi.mocked(api.opaqueRegister).mock.calls[0][0].country).toBe("US");
    });

    it("switches with country, ref and plan but no typed email, name, space or password", async () => {
      const assign = euHost();
      renderPage("/register?country=US&ref=REF123&plan=family&email=old%40example.com&password=old-secret");
      fireEvent.change(screen.getByLabelText("Password"), { target: { value: "very-secret-password" } });
      await userEvent.click(screen.getByRole("button", { name: "Switch to United States" }));
      expect(assign).toHaveBeenCalledExactlyOnceWith(
        `https://${US_HOST}/register?plan=family&ref=REF123&country=US&region=us`,
      );
      expect(localStorage.getItem("dm.region")).toBe("us");
      expect(api.opaqueRegister).not.toHaveBeenCalled();
    });

    it("does not offer the US for a European country", async () => {
      euHost();
      renderPage("/register?country=DE");
      expect(screen.queryByRole("button", { name: "Switch to United States" })).toBeNull();
    });

    it("does not offer the US on localhost", async () => {
      renderPage("/register?country=US");
      expect(screen.queryByRole("button", { name: "Switch to United States" })).toBeNull();
    });
  });

  it.each(["FR", "fr"])("prefills valid ?country=%s instead of the device guess", (country) => {
    renderPage(`/register?country=${country}`);
    expect(screen.getByLabelText("Country")).toHaveProperty("value", "France");
  });

  it.each(["ZZ", ""])("falls back to the device guess for country=%s", (country) => {
    renderPage(`/register?country=${country}`);
    expect(screen.getByLabelText("Country")).toHaveProperty("value", "United Kingdom");
  });
});

describe("RegisterPage email verification", () => {
  it("returns to the populated signup form for fresh consent when policy changes during email verification", async () => {
    vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
    ceremony.finish.mockRejectedValue(new ApiError(400,
      "The account policy has changed. Review it and confirm again.",
      { code: "account_policy_changed" },
    ));
    const changedPolicy = { ...accountPolicy, terms_version: "updated-terms" };
    vi.mocked(api.accountPolicy).mockResolvedValueOnce(accountPolicy).mockResolvedValue(changedPolicy);
    await renderAndSubmit();
    await screen.findByText(codeSentCopy("ada@example.com"));
    expect(vi.mocked(api.opaqueRegister).mock.calls[0][0]).toMatchObject({
      display_name: "Ada", email: "ada@example.com", country: "GB", acceptance: accountAcceptance,
    });
    fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), {
      target: { value: "012345" },
    });
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));

    await screen.findByText("The account policy has changed. Review it and confirm again.");
    expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
    await waitFor(() => expect(api.accountPolicy).toHaveBeenCalledTimes(2));
    expect(screen.getByLabelText("Your name")).toHaveProperty("value", "Ada");
    expect(screen.getByLabelText("What should we call your space?")).toHaveProperty("value", "The Lovelaces");
    expect(screen.getByLabelText("Email")).toHaveProperty("value", "ada@example.com");
    expect(screen.getByLabelText("Password")).toHaveProperty("value", "correct-horse-battery");
    expect(screen.getByLabelText("Country")).toHaveProperty("value", "United Kingdom");
    for (const checkbox of await screen.findAllByRole("checkbox")) {
      expect(checkbox).toHaveProperty("checked", false);
    }
    expect(screen.getByRole("button", { name: "Create account" })).toHaveProperty("disabled", true);
    expect(localStorage.getItem("mm-tokens")).toBeNull();
    expect(api.opaqueRegister).toHaveBeenCalledTimes(1);
    expect(ceremony.finish).toHaveBeenCalledExactlyOnceWith("012345");
    expect(api.verifySignup).not.toHaveBeenCalled();

    await acceptAccountPolicy();
    await userEvent.click(screen.getByRole("button", { name: "Create account" }));
    await screen.findByText(codeSentCopy("ada@example.com"));
    expect(vi.mocked(api.opaqueRegister).mock.calls[1][0]).toMatchObject({
      acceptance: { ...accountAcceptance, terms_version: "updated-terms" },
    });
  });

  it("returns to the intact signup form after a password mismatch without retrying", async () => {
    vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
    ceremony.finish.mockRejectedValue(new ApiError(400, "Password mismatch.", {
      code: "password_mismatch", message: "Password mismatch.",
    }));
    await renderAndSubmit();
    await screen.findByText(codeSentCopy("ada@example.com"));
    fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), {
      target: { value: "012345" },
    });
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));

    expect((await screen.findByRole("alert")).textContent).toBe(
      "A newer sign-up for this address replaced yours, so that code no longer works. Select Create account to get a new code.",
    );
    expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
    expect(screen.getByLabelText("Your name")).toHaveProperty("value", "Ada");
    expect(screen.getByLabelText("What should we call your space?")).toHaveProperty("value", "The Lovelaces");
    expect(screen.getByLabelText("Email")).toHaveProperty("value", "ada@example.com");
    expect(screen.getByLabelText("Password")).toHaveProperty("value", "correct-horse-battery");
    expect(screen.getByLabelText("Country")).toHaveProperty("value", "United Kingdom");
    for (const checkbox of screen.getAllByRole("checkbox")) {
      expect(checkbox).toHaveProperty("checked", true);
    }
    expect(screen.getByRole("button", { name: "Create account" })).toHaveProperty("disabled", false);
    expect(api.opaqueRegister).toHaveBeenCalledTimes(1);
    expect(ceremony.finish).toHaveBeenCalledExactlyOnceWith("012345");
    expect(api.verifySignup).not.toHaveBeenCalled();
  });


  it("shows the code step without saving tokens after verification is sent", async () => {
    vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
    const store = vi.spyOn(Storage.prototype, "setItem");
    await renderAndSubmit();

    await screen.findByText(codeSentCopy("ada@example.com"));
    expect(screen.getByRole("textbox", { name: "6-digit code" })).toBeTruthy();
    expect(store).not.toHaveBeenCalled();
    expect(localStorage.getItem("mm-tokens")).toBeNull();
    expect(screen.queryByText("Save your recovery phrase")).toBeNull();
  });

  it("confirms the email and code before saving only tokens and revealing the recovery phrase", async () => {
    vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
    ceremony.finish.mockImplementation(() => publishedSession({
      ...browserAccess(1, "tok-verified"),
      token_type: "bearer",
      recovery_code: PHRASE,
      recovery_message: "Write these words down — we can't recover them for you.",
    }));
    await renderAndSubmit();
    await screen.findByText(codeSentCopy("ada@example.com"));
    fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), {
      target: { value: "012 345" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));

    await screen.findByText("Save your recovery phrase");
    expect(ceremony.finish).toHaveBeenCalledExactlyOnceWith("012345");
    expect(api.verifySignup).not.toHaveBeenCalled();
    expect(storedSession()).toMatchObject({ access_token: "tok-verified", transport: "browser", token_type: "bearer" });
    expect(screen.getByText("zebra")).toBeTruthy();
    expect(Object.values(localStorage).join("\n")).not.toContain("zebra");
  });

  it("still reveals the recovery phrase when this browser could not keep the keys", async () => {
    vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
    ceremony.finish.mockImplementation(() => publishedSession({
      ...browserAccess(1, "tok-verified"),
      token_type: "bearer",
      recovery_code: PHRASE,
      keys_not_stored: true,
    }));
    await renderAndSubmit();
    await screen.findByText(codeSentCopy("ada@example.com"));
    fireEvent.change(screen.getByRole("textbox", { name: "6-digit code" }), { target: { value: "012345" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));

    await screen.findByText("Save your recovery phrase");
    expect(screen.getByText("zebra")).toBeTruthy();
    expect(screen.getByText(/this browser couldn't keep your encryption keys/)).toBeTruthy();
  });

  it("keeps the existing immediate-registration handoff", async () => {
    await renderAndSubmit();
    await screen.findByText("Save your recovery phrase");
    expect(storedSession()).toMatchObject({ access_token: "tok-A", transport: "browser", token_type: "bearer" });
    expect(screen.queryByText(/couldn't keep your encryption keys/)).toBeNull();
    expect(api.verifySignup).not.toHaveBeenCalled();
    expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
  });

  it("resends to the pending email", async () => {
    vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
    vi.mocked(api.resendSignup).mockResolvedValue({ status: "verification_sent" } as never);
    await renderAndSubmit();
    await screen.findByText(codeSentCopy("ada@example.com"));
    fireEvent.click(screen.getByRole("button", { name: RESEND_COPY }));
    expect((await screen.findByRole("status")).textContent).toBe("Sent.");
    expect(api.resendSignup).toHaveBeenCalledExactlyOnceWith("ada@example.com");
  });

  it("returns to the populated signup form to use a different email", async () => {
    vi.mocked(api.opaqueRegister).mockResolvedValue(ceremony as never);
    await renderAndSubmit();
    await screen.findByText(codeSentCopy("ada@example.com"));
    fireEvent.click(screen.getByRole("button", { name: "Use a different email" }));

    expect(screen.getByLabelText("Your name")).toHaveProperty("value", "Ada");
    expect(screen.getByLabelText("What should we call your space?")).toHaveProperty("value", "The Lovelaces");
    expect(screen.getByLabelText("Email")).toHaveProperty("value", "ada@example.com");
    expect(screen.getByLabelText("Password")).toHaveProperty("value", "correct-horse-battery");
    expect(screen.getByLabelText("Country")).toHaveProperty("value", "United Kingdom");
    expect(screen.queryByRole("textbox", { name: "6-digit code" })).toBeNull();
  });
});

describe("RegisterPage", () => {
  it("explains service decryption and links to encryption help before signup", async () => {
    renderPage();
    expect(screen.getByText("Your medical data is encrypted with a key unique to your family.")).toBeTruthy();
    expect(screen.getByText("DossierMD's service can decrypt data to run features you use. Access goes through an audited boundary. Keep-private items are excluded from sharing and the assistant.")).toBeTruthy();
    expect(screen.getByRole("link", { name: "How encryption works" }).getAttribute("href"))
      .toBe("/help/how-encryption-works");
  });




  it("keeps access in memory and persists no credentials or recovery phrase", async () => {
    await renderAndSubmit();

    await screen.findByText("Save your recovery phrase");
    expect(localStorage.getItem("mm-tokens")).toBeNull();
    expect(storedSession()?.access_token).toBe("tok-A");

    // Belt and braces: no key anywhere in storage holds a word of the phrase.
    const everything = Object.keys(localStorage)
      .map((k) => localStorage.getItem(k) ?? "")
      .join("\n");
    expect(everything).not.toContain("zebra");
  });

  it("still shows the phrase and copies it — it lives in React state, not storage", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });

    await renderAndSubmit();

    await screen.findByText("Save your recovery phrase");
    expect(screen.getByText("zebra")).toBeTruthy();
    expect(screen.getByText("mosaic")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /copy phrase/i }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(PHRASE));
  });

  // The two tests above only prove THIS caller hands saveTokens three fields. The guard has to
  // hold for the callers that don't: AcceptInvitePage's register-and-graduate passes the whole
  // RegisterResponse, recovery phrase included.
  it("the coordinator allowlists access and never publishes recovery material", async () => {
    const body: RegisterResponse = {
      ...browserAccess(1, "tok-A"),
      token_type: "bearer",
      recovery_code: PHRASE,
      recovery_message: "Write these words down — we can't recover them for you.",
    };

    await saveTokens(body);

    expect(storedSession()).toEqual({ ...browserAccess(1, "tok-A"),
      session_id: expect.any(String), context_id: expect.any(String), epoch: expect.any(Number),
      boundary_nonce: expect.any(String), identity: expect.any(Number) });
  });

  it("keeps the real provider on registration until the recovery phrase is acknowledged", async () => {
    vi.spyOn(api, "me").mockResolvedValue({ id: "new-user" } as never);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={["/register"]}>
      <AuthProvider><Routes>
        <Route path="/register" element={<PublicOnly><RegisterPage /></PublicOnly>} />
        <Route path="*" element={<LocationProbe />} />
      </Routes></AuthProvider>
    </MemoryRouter></QueryClientProvider>);
    fireEvent.change(await screen.findByLabelText("Your name"), { target: { value: "Ada" } });
    fireEvent.change(screen.getByLabelText("What should we call your space?"), { target: { value: "The Lovelaces" } });
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ada@example.com" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct-horse-battery" } });
    await acceptAccountPolicy();
    vi.mocked(api.me).mockClear();
    fireEvent.submit(container.querySelector("form")!);
    await screen.findByText("Save your recovery phrase");
    expect(api.me).not.toHaveBeenCalled();
    expect(screen.queryByTestId("location")).toBeNull();
    expect(screen.getByRole("button", { name: "Continue to DossierMD" })).toHaveProperty("disabled", true);
    await userEvent.click(screen.getByRole("checkbox", { name: /saved my recovery phrase/ }));
    await userEvent.click(screen.getByRole("button", { name: "Continue to DossierMD" }));
    expect((await screen.findByTestId("location")).textContent).toBe("/");
    expect(api.me).toHaveBeenCalled();
  });
});

describe("RegisterPage country collection", () => {
  it("pre-fills the country from the device and submits it", async () => {
    renderPage();
    expect((screen.getByLabelText("Country") as HTMLInputElement).value).toBe("United Kingdom");

    await userEvent.type(screen.getByLabelText(/your name/i), "Jane");
    await userEvent.type(screen.getByLabelText(/call your space/i), "The Does");
    await userEvent.type(screen.getByLabelText(/^email$/i), "jane@example.com");
    await userEvent.type(screen.getByLabelText(/^password$/i), "correct horse battery");
    await acceptAccountPolicy();
    await userEvent.click(screen.getByRole("button", { name: /create account/i }));

    await waitFor(() => expect(api.opaqueRegister).toHaveBeenCalled());
    expect(vi.mocked(api.opaqueRegister).mock.calls[0][0]).toMatchObject({ country: "GB" });
  });

  it("tells the user before they fill the form, and blocks submission", async () => {
    vi.mocked(api.countryAvailability).mockResolvedValue({
      country: "RU",
      available: false,
      message: "DossierMD isn't available in Russia yet.",
    });
    renderPage();

    await waitFor(() =>
      expect(screen.getByRole("alert").textContent).toBe(
        "DossierMD isn't available in Russia yet.",
      ),
    );
    expect(screen.getByRole("button", { name: /create account/i })).toHaveProperty(
      "disabled",
      true,
    );
  });

  it("surfaces a 451 against the country field, not the generic error line", async () => {
    // The policy can change between the pre-check and the submit, so the server's refusal
    // has to land somewhere sensible even when the form looked fine.
    vi.mocked(api.opaqueRegister).mockRejectedValue(
      new ApiError(451, "unavailable", {
        code: "country_unavailable",
        country: "GB",
        message: "We stopped serving that country.",
      }),
    );
    renderPage();

    await userEvent.type(screen.getByLabelText(/your name/i), "Jane");
    await userEvent.type(screen.getByLabelText(/call your space/i), "The Does");
    await userEvent.type(screen.getByLabelText(/^email$/i), "jane@example.com");
    await userEvent.type(screen.getByLabelText(/^password$/i), "correct horse battery");
    await acceptAccountPolicy();
    await userEvent.click(screen.getByRole("button", { name: /create account/i }));

    await waitFor(() =>
      expect(screen.getByRole("alert").textContent).toBe("We stopped serving that country."),
    );
  });

  it("never blocks signup when the availability check itself fails", async () => {
    // The server is the authority and refuses on its own if it must. A flaky pre-check
    // must not be the thing standing between someone and an account.
    vi.mocked(api.countryAvailability).mockRejectedValue(new Error("offline"));
    renderPage();

    await waitFor(() => expect(api.countryAvailability).toHaveBeenCalled());
    expect(screen.queryByRole("alert")).toBeNull();
    await acceptAccountPolicy();
    expect(screen.getByRole("button", { name: /create account/i })).toHaveProperty(
      "disabled",
      false,
    );
  });
});


describe("RegisterPage account acceptance", () => {
  it("starts with separate unchecked confirmations and blocks even a form submission until all are checked", async () => {
    const { container } = renderPage();
    const create = screen.getByRole("button", { name: /create account/i });
    expect(create).toHaveProperty("disabled", true);
    const confirmations = await screen.findAllByRole("checkbox");
    expect(confirmations).toHaveLength(3);
    for (const checkbox of confirmations) expect(checkbox).toHaveProperty("checked", false);
    fireEvent.submit(container.querySelector("form")!);
    expect(api.opaqueRegister).not.toHaveBeenCalled();
    await userEvent.click(confirmations[0]);
    await userEvent.click(confirmations[1]);
    expect(create).toHaveProperty("disabled", true);
    fireEvent.submit(container.querySelector("form")!);
    expect(api.opaqueRegister).not.toHaveBeenCalled();
    await userEvent.click(confirmations[2]);
    expect(create).toHaveProperty("disabled", false);
    await userEvent.click(confirmations[0]);
    expect(create).toHaveProperty("disabled", true);
  });

  it("sends all explicit choices and the versions displayed by the server", async () => {
    await renderAndSubmit();
    await screen.findByText("Save your recovery phrase");
    expect(vi.mocked(api.opaqueRegister).mock.calls[0][0]).toMatchObject({
      display_name: "Ada",
      acceptance: accountAcceptance,
    });
  });

  it("provides keyboard-accessible links to the displayed terms and privacy policy", async () => {
    renderPage();
    const terms = await screen.findByRole("link", { name: "Terms of Service" });
    const privacy = screen.getByRole("link", { name: "Privacy Policy" });
    expect(terms.getAttribute("href")).toBe(accountPolicy.terms_url);
    expect(privacy.getAttribute("href")).toBe(accountPolicy.privacy_url);
    terms.focus();
    expect(document.activeElement).toBe(terms);
    await userEvent.tab();
    expect(document.activeElement).toBe(privacy);
  });

  it("keeps creation blocked while the policy loads", async () => {
    vi.mocked(api.accountPolicy).mockReturnValue(new Promise(() => {}));
    const { container } = renderPage();
    expect(screen.getByText(/loading account terms and consent/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: /create account/i })).toHaveProperty("disabled", true);
    fireEvent.submit(container.querySelector("form")!);
    expect(api.opaqueRegister).not.toHaveBeenCalled();
  });

  it("keeps creation blocked after a policy failure and lets the user retry the read", async () => {
    vi.mocked(api.accountPolicy).mockRejectedValueOnce(new Error("offline"));
    renderPage();
    await screen.findByText(/could not load the account terms and consent/i);
    expect(screen.getByRole("button", { name: /create account/i })).toHaveProperty("disabled", true);
    expect(api.opaqueRegister).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /try again/i }));
    await screen.findByRole("checkbox", { name: accountPolicy.age_statement });
    expect(screen.getByRole("button", { name: /create account/i })).toHaveProperty("disabled", true);
  });

  it("retains the typed form after stale-policy rejection and requires fresh confirmations", async () => {
    const changedPolicy = { ...accountPolicy, terms_version: "updated-terms" };
    vi.mocked(api.accountPolicy).mockResolvedValueOnce(accountPolicy).mockResolvedValue(changedPolicy);
    vi.mocked(api.opaqueRegister).mockRejectedValueOnce(new ApiError(422,
      "The account policy has changed. Review it and confirm again.",
      { code: "account_policy_changed" },
    ));
    await renderAndSubmit();
    await screen.findByText("The account policy has changed. Review it and confirm again.");
    await waitFor(() => expect(api.accountPolicy).toHaveBeenCalledTimes(2));
    expect(screen.getByLabelText("Your name")).toHaveProperty("value", "Ada");
    expect(screen.getByLabelText("Email")).toHaveProperty("value", "ada@example.com");
    expect(screen.getByLabelText("Password")).toHaveProperty("value", "correct-horse-battery");
    expect(screen.getByLabelText("Country")).toHaveProperty("value", "United Kingdom");
    for (const checkbox of await screen.findAllByRole("checkbox")) {
      expect(checkbox).toHaveProperty("checked", false);
    }
    expect(screen.getByRole("button", { name: /create account/i })).toHaveProperty("disabled", true);
    await acceptAccountPolicy();
    await userEvent.click(screen.getByRole("button", { name: /create account/i }));
    await screen.findByText("Save your recovery phrase");
    expect(vi.mocked(api.opaqueRegister).mock.calls[1][0]).toMatchObject({
      acceptance: { ...accountAcceptance, terms_version: "updated-terms" },
    });
  });
});
