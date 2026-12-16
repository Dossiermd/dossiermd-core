import { access as browserAccess } from "@/lib/browserSession.fixtures";
import { passwordEraServer } from "@/test/accountMode";
import { establishSession as saveTokens, storedSession, publishedSession } from "@/lib/browserSession.apiTestSupport";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { dropCapability, landReady, TEST_HANDLE } from "@/test/capability";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PublicOnly } from "@/App";
import { api, ApiError, clearTokens } from "@/lib/api";
import { AuthContext, AuthProvider, useAuth } from "@/providers/AuthProvider";
import { VerifyEmailPage } from "./VerifyEmailPage";

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, verifyEmailLink: vi.fn(), me: vi.fn(), logout: vi.fn() } };
});

const refreshUser = vi.fn(async () => {});
const logout = vi.fn();
const auth: React.ContextType<typeof AuthContext> = {
  user: null,
  loading: false,
  sessionUnverified: false,
  login: async () => null,
  completeTwofa: async () => {},
  loginWithPasskey: async () => {},
  logout,
  refreshUser,
};

async function renderPage(path = "/verify-email#token=mailed-token") {
  const { cleanPath } = await landReady(path);
  return render(
    <AuthContext.Provider value={auth}>
      <MemoryRouter initialEntries={[cleanPath]}>
        <Routes>
          <Route path="/verify-email" element={<VerifyEmailPage />} />
          <Route path="/" element={<p>Account home</p>} />
          <Route path="/login" element={<p>Sign-in page</p>} />
          <Route path="/settings" element={<SettingsDestination />} />
        </Routes>
      </MemoryRouter>
    </AuthContext.Provider>,
  );
}

function SettingsDestination() {
  const location = useLocation();
  return <><p>Account settings</p><output>{location.pathname}{location.search}{location.hash}</output></>;
}

function SessionState() {
  const { user } = useAuth();
  return <p>{user ? `Signed in as ${user.email}` : "Signed out"}</p>;
}

beforeEach(() => { passwordEraServer(); });
beforeEach(async () => {
  localStorage.clear();
  vi.mocked(api.verifyEmailLink).mockReset();
  vi.mocked(api.me).mockReset();
  vi.mocked(api.logout).mockReset().mockResolvedValue(undefined);
  refreshUser.mockClear();
  logout.mockClear();
});

afterEach(async () => { clearTokens(); await new Promise((r) => setTimeout(r, 0)); dropCapability(); vi.restoreAllMocks(); });

it("holds explicit email-link confirmation after an admission refusal", async () => {
  vi.mocked(api.verifyEmailLink).mockRejectedValue(new ApiError(429, "raw limit"));
  await renderPage();
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  expect(await screen.findByText("Too many attempts. Try again in 1 minute.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Confirm" })).toHaveProperty("disabled", true);
  expect(api.verifyEmailLink).toHaveBeenCalledTimes(1);
});

describe("VerifyEmailPage", () => {
  it("hides and clears the signup password when the challenge expires", async () => {
    vi.mocked(api.verifyEmailLink)
      .mockRejectedValueOnce(new ApiError(400, "Enter your password.", { code: "password_required" }))
      .mockRejectedValueOnce(new ApiError(400, "invalid", { code: "code_invalid" }))
      .mockRejectedValueOnce(new ApiError(400, "Enter your password.", { code: "password_required" }));
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    const password = await screen.findByLabelText("The password you chose when you signed up");
    fireEvent.change(password, { target: { value: "chosen password 123" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    await screen.findByText("Request a new code from the app or sign-up page.");
    expect(screen.queryByLabelText("The password you chose when you signed up")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByLabelText("The password you chose when you signed up")).toHaveProperty("value", "");
    expect(api.verifyEmailLink).toHaveBeenLastCalledWith(TEST_HANDLE, undefined);
  });

  it("submits the signup password once when Enter is pressed in its form", async () => {
    vi.mocked(api.verifyEmailLink)
      .mockRejectedValueOnce(new ApiError(400, "Enter your password.", { code: "password_required" }))
      .mockImplementationOnce(() => publishedSession({
        purpose: "signup", email: "ada@example.com", ...browserAccess(1, "signup-access"), token_type: "bearer", recovery_code: "zebra anchor", recovery_message: "Save your recovery phrase",
      }));
    await renderPage();
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    const password = await screen.findByLabelText("The password you chose when you signed up");
    await userEvent.type(password, "chosen password 123{Enter}");

    await screen.findByText("Save your recovery phrase");
    expect(password.closest("form")).not.toBeNull();
    expect(api.verifyEmailLink).toHaveBeenCalledTimes(2);
    expect(api.verifyEmailLink).toHaveBeenLastCalledWith(TEST_HANDLE, "chosen password 123");
  });



  it.each([
    ["/verify-email", "Reopen the original email link, or enter the email code in DossierMD."],
    ["/verify-email#token=", "This link has expired or was already used. Request a new code from the app or sign-up page."],
    // An old query link (even one with an empty token) is a retired format.
    ["/verify-email?token=", "This link format has expired. Ask for a new link."],
    ["/verify-email?token=v-sentinel", "This link format has expired. Ask for a new link."],
  ])("shows an incomplete link at %s", async (path, copy) => {
    await renderPage(path);
    expect(screen.getByText(copy)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
    expect(api.verifyEmailLink).not.toHaveBeenCalled();
  });

  it("does not call verifyEmailLink before the click", async () => {
    await renderPage();
    expect(screen.getByRole("heading", { name: "Confirm your email address" })).toBeTruthy();
    expect(api.verifyEmailLink).not.toHaveBeenCalled();
    expect(localStorage.getItem("mm-tokens")).toBeNull();
  });

  it("the Confirm button has an accessible name", async () => {
    await renderPage();
    expect(screen.getByRole("button", { name: "Confirm" })).toHaveProperty("disabled", false);
  });

  it("saves only signup tokens and reveals the recovery phrase before continuing", async () => {
    vi.mocked(api.verifyEmailLink).mockImplementation(() => publishedSession({
      purpose: "signup",
      email: "ada@example.com",
      ...browserAccess(1, "signup-access"),
      token_type: "bearer",
      recovery_code: "zebra anchor puzzle harbour velvet cinder ladder mosaic",
      recovery_message: "Write these words down — we can't recover them for you.",
    }));
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    await screen.findByText("Save your recovery phrase");
    expect(api.verifyEmailLink).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, undefined);
    expect(storedSession()).toMatchObject({ access_token: "signup-access", transport: "browser", token_type: "bearer" });
    expect(screen.getByText("zebra")).toBeTruthy();
    expect(screen.getByText("mosaic")).toBeTruthy();
    expect(Object.values(localStorage).join("\n")).not.toContain("zebra");
    expect(refreshUser).not.toHaveBeenCalled();
    expect(logout).not.toHaveBeenCalled();
    const next = screen.getByRole("button", { name: "Continue to DossierMD" });
    expect(next).toHaveProperty("disabled", true);

    fireEvent.click(screen.getByRole("checkbox", { name: /saved my recovery phrase/i }));
    fireEvent.click(next);
    await screen.findByText("Account home");
    expect(refreshUser).toHaveBeenCalledTimes(1);
  });

  it("shows the changed sign-in address and a button to sign in again", async () => {
    vi.mocked(api.verifyEmailLink).mockResolvedValue({ purpose: "change", email: "new@example.com" });
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    await screen.findByText("Your sign-in email is now new@example.com. Sign in again with it.");
    expect(localStorage.getItem("mm-tokens")).toBeNull();
    fireEvent.click(screen.getByRole("link", { name: "Sign in" }));
    await screen.findByText("Sign-in page");
  });

  it("clears an existing session when the change result arrives so Sign in reaches login", async () => {
    await saveTokens({ ...browserAccess(1, "old-access") });
    vi.mocked(api.me).mockResolvedValue({
      id: "u1", email: "old@example.com", email_status: "verified", display_name: "Ada",
      is_superuser: false, is_demo: false, country: null, timezone: null, temperature_unit: null,
      unit_system: null, hidden_features: [], favorite_hubs: [], disclaimer_acknowledged_at: null,
      onboarding: {}, units: [],
    });
    vi.mocked(api.verifyEmailLink).mockResolvedValue({ purpose: "change", email: "new@example.com" });
    render(
      <AuthProvider>
        <SessionState />
        <MemoryRouter initialEntries={[(await landReady("/verify-email#token=mailed-token")).cleanPath]}>
          <Routes>
            <Route path="/verify-email" element={<VerifyEmailPage />} />
            <Route path="/login" element={<PublicOnly><p>Sign-in page</p></PublicOnly>} />
            <Route path="/" element={<p>Account home</p>} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    );
    await screen.findByText("Signed in as old@example.com");
    expect(api.logout).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    await screen.findByText("Your sign-in email is now new@example.com. Sign in again with it.");
    expect(api.logout).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem("mm-tokens")).toBeNull();
    expect(screen.getByText("Signed out")).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "Sign in" }));
    await screen.findByText("Sign-in page");
    expect(screen.queryByText("Account home")).toBeNull();
  });

  it("shows verification success with a link to settings", async () => {
    await saveTokens({ ...browserAccess(1, "existing-access") });
    vi.mocked(api.verifyEmailLink).mockResolvedValue({ purpose: "verify", email: "ada@example.com" });
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    await screen.findByText("Email verified.");
    expect(storedSession()).toMatchObject({ access_token: "existing-access", transport: "browser", token_type: "bearer" });
    expect(logout).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("link", { name: "Settings" }));
    await screen.findByText("Account settings");
  });

  it("shows expired-code copy and explains how to request another code", async () => {
    vi.mocked(api.verifyEmailLink).mockRejectedValue(new ApiError(400, "invalid", { code: "code_invalid" }));
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    expect((await screen.findByRole("alert")).textContent).toBe("That code is wrong or has expired.");
    expect(screen.getByText("Request a new code from the app or sign-up page.")).toBeTruthy();
  });

  it("asks for the signup password and resubmits it only on Confirm", async () => {
    const message = "Enter the password you chose when you signed up.";
    vi.mocked(api.verifyEmailLink).mockRejectedValueOnce(new ApiError(400, message, {
      code: "password_required", message,
    })).mockImplementationOnce(() => publishedSession({
      purpose: "signup", email: "ada@example.com", ...browserAccess(1, "signup-access"), token_type: "bearer", recovery_code: "zebra anchor", recovery_message: "Save your recovery phrase",
    }));
    await renderPage();
    expect(api.verifyEmailLink).not.toHaveBeenCalled();
    expect(screen.queryByLabelText("The password you chose when you signed up")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    expect((await screen.findByRole("alert")).textContent).toBe(message);
    const password = screen.getByLabelText("The password you chose when you signed up");
    expect(password).toHaveProperty("type", "password");
    expect(password.getAttribute("autocomplete")).toBe("current-password");
    expect(screen.queryByText("Request a new code from the app or sign-up page.")).toBeNull();
    expect(api.verifyEmailLink).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, undefined);
    fireEvent.change(password, { target: { value: "chosen password 123" } });
    expect(api.verifyEmailLink).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    await screen.findByText("Save your recovery phrase");
    expect(api.verifyEmailLink).toHaveBeenLastCalledWith(TEST_HANDLE, "chosen password 123");
    expect(storedSession()?.access_token).toBe("signup-access");
  });

  it("keeps the password field retryable after a password mismatch", async () => {
    const required = "Enter the password you chose when you signed up.";
    const mismatch = "That password doesn't match this sign-up. Check it, or start the sign-up again to get a new code.";
    vi.mocked(api.verifyEmailLink).mockRejectedValueOnce(new ApiError(400, required, {
      code: "password_required", message: required,
    })).mockRejectedValueOnce(new ApiError(400, mismatch, {
      code: "password_mismatch", message: mismatch,
    })).mockImplementationOnce(() => publishedSession({
      purpose: "signup", email: "ada@example.com", ...browserAccess(1, "signup-access"), token_type: "bearer", recovery_code: "zebra anchor", recovery_message: "Save your recovery phrase",
    }));
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    const password = await screen.findByLabelText("The password you chose when you signed up");
    fireEvent.change(password, { target: { value: "wrong password" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    expect((await screen.findByRole("alert")).textContent).toBe(mismatch);
    expect(screen.getByLabelText("The password you chose when you signed up")).toHaveProperty("value", "wrong password");
    expect(screen.queryByText("Request a new code from the app or sign-up page.")).toBeNull();
    expect(screen.getByRole("button", { name: "Confirm" })).toHaveProperty("disabled", false);
    fireEvent.change(password, { target: { value: "chosen password 123" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    await screen.findByText("Save your recovery phrase");
    expect(api.verifyEmailLink).toHaveBeenLastCalledWith(TEST_HANDLE, "chosen password 123");
  });

  it("shows the server message for a structured signup-unavailable error", async () => {
    vi.mocked(api.verifyEmailLink).mockRejectedValue(new ApiError(400, "signup_unavailable", {
      code: "signup_unavailable", message: "This signup can no longer be completed.",
    }));
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    expect((await screen.findByRole("alert")).textContent).toBe("This signup can no longer be completed.");
    expect(screen.queryByText("That code is wrong or has expired.")).toBeNull();
  });

  it("shows when verification is disabled on the server", async () => {
    vi.mocked(api.verifyEmailLink).mockRejectedValue(new ApiError(404, "disabled", {
      code: "verification_disabled",
    }));
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    expect((await screen.findByRole("alert")).textContent).toBe("Email verification is turned off on this server.");
  });

  it("does not mistake other 404 errors for disabled verification", async () => {
    vi.mocked(api.verifyEmailLink).mockRejectedValue(new ApiError(404, "Link endpoint not found."));
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    expect((await screen.findByRole("alert")).textContent).toBe("Link endpoint not found.");
  });

  it("disables Confirm while the request is pending", async () => {
    let finish!: (result: Awaited<ReturnType<typeof api.verifyEmailLink>>) => void;
    vi.mocked(api.verifyEmailLink).mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    await renderPage();
    const confirm = screen.getByRole("button", { name: "Confirm" });
    fireEvent.click(confirm);
    expect(confirm).toHaveProperty("disabled", true);
    fireEvent.click(confirm);
    expect(api.verifyEmailLink).toHaveBeenCalledTimes(1);

    finish({ purpose: "verify", email: "ada@example.com" });
    await waitFor(() => expect(screen.getByText("Email verified.")).toBeTruthy());
  });
});
