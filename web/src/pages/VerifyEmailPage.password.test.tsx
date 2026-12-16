import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { passwordEraServer, passwordNeverSentServer } from "@/test/accountMode";
import { api, ApiError } from "@/lib/api";
import { establishSession, storedSession } from "@/lib/browserSession.apiTestSupport";
import { AuthContext } from "@/providers/AuthProvider";
import vectors from "../../../tests/fixtures/password_policy_errors.json";
import { VerifyEmailPage } from "./VerifyEmailPage";
import { dropCapability, landReady, TEST_HANDLE } from "@/test/capability";

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: { ...actual.api, verifyEmailLink: vi.fn() } };
});

afterEach(() => { localStorage.clear(); dropCapability(); vi.restoreAllMocks(); });
// The password step belongs to a server that is not in the new mode; the page reads the mode
// before it offers the field.
beforeEach(() => { passwordEraServer(); });

it("new mode: never asks for or posts the sign-up password; the code is entered where sign-up started", async () => {
  passwordNeverSentServer();
  vi.mocked(api.verifyEmailLink).mockRejectedValue(new ApiError(400, "Enter your password.", { code: "password_required" }, true));
  render(<AuthContext.Provider value={{ user: null, loading: false, sessionUnverified: false, logout: vi.fn(), refreshUser: vi.fn() } as never}>
    <MemoryRouter initialEntries={[(await landReady("/verify-email#token=proof")).cleanPath]}><VerifyEmailPage /></MemoryRouter>
  </AuthContext.Provider>);
  await userEvent.setup().click(screen.getByRole("button", { name: "Confirm" }));
  expect(await screen.findByText(/Finish signing up in the browser tab where you started/)).toBeTruthy();
  expect(screen.queryByLabelText("The password you chose when you signed up")).toBeNull();
  // One confirm, with no password in it.
  expect(api.verifyEmailLink).toHaveBeenCalledExactlyOnceWith(TEST_HANDLE, undefined);
});


it("keeps old-hash proof inline and offers a fresh signup without accepting a replacement", async () => {
  const message = vectors.cases[0].expected!.message;
  vi.mocked(api.verifyEmailLink)
    .mockRejectedValueOnce(new ApiError(400, "Enter your password.", { code: "password_required" }))
    .mockRejectedValue(new ApiError(422, message, { code: "password_too_common", field: "password" }, true));
  const old = { access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer" };
  await establishSession(old);
  const owner = storedSession();
  const logout = vi.fn();
  const refreshUser = vi.fn();
  render(<AuthContext.Provider value={{ user: null, loading: false, sessionUnverified: false, logout, refreshUser } as never}>
    <MemoryRouter initialEntries={[(await landReady("/verify-email#token=proof")).cleanPath]}><VerifyEmailPage /></MemoryRouter>
  </AuthContext.Provider>);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Confirm" }));
  const password = await screen.findByLabelText("The password you chose when you signed up");
  fireEvent.change(password, { target: { value: "original password" } });
  await user.click(screen.getByRole("button", { name: "Confirm" }));
  expect((await screen.findByRole("alert")).textContent).toBe(message);
  expect(document.activeElement).toBe(password);
  expect(password).toHaveProperty("value", "original password");
  expect(password.getAttribute("autocomplete")).toBe("current-password");
  expect(document.getElementById(password.getAttribute("aria-describedby") ?? "")?.textContent).toBe(message);
  expect(screen.getByRole("link", { name: "Restart signup" }).getAttribute("href")).toBe("/register");
  expect(api.verifyEmailLink).toHaveBeenLastCalledWith(TEST_HANDLE, "original password");
  expect(storedSession()).toEqual(owner);
  expect(localStorage.getItem("mm-tokens")).toBeNull();
  expect(logout).not.toHaveBeenCalled();
  expect(refreshUser).not.toHaveBeenCalled();
});
