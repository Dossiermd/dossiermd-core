import { vi, expect, it, afterEach } from "vitest";
vi.unmock("@/lib/api");
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { api, ApiError } from "@/lib/api";
import { dropCapability, landOn, TEST_HANDLE } from "@/test/capability";
import { AuthContext } from "@/providers/AuthProvider";
import { SigninLinkPage } from "./SigninLinkPage";

const auth = { user: null, loading: false, sessionUnverified: false, login: vi.fn(), completeTwofa: vi.fn(), loginWithPasskey: vi.fn(), logout: vi.fn(), refreshUser: vi.fn() };
afterEach(() => { cleanup(); dropCapability(); vi.restoreAllMocks(); });
function Destination() { return <p>{JSON.stringify(useLocation().state)}</p>; }
function landing(url = "/login#token=fragment-sentinel") {
  landOn(url);
  return render(<AuthContext.Provider value={auth}><MemoryRouter initialEntries={[{ pathname: "/signin-link", state: { from: "/people" } }]}><Routes>
    <Route path="/signin-link" element={<SigninLinkPage />} /><Route path="/login" element={<Destination />} />
  </Routes></MemoryRouter></AuthContext.Provider>);
}
it("requires explicit Continue, exchanges only in the POST body, and hands off without history secrets", async () => {
  const exchange = vi.spyOn(api, "exchangeSigninCapability").mockResolvedValue({ attempt_grant: "grant-secret", expires_in: 300 });
  landing();
  expect(exchange).not.toHaveBeenCalled();
  fireEvent.change(await screen.findByLabelText("Email"), { target: { value: "a@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect(await screen.findByText('{"from":"/people","email":"a@example.com"}')).toBeTruthy();
  expect(exchange.mock.calls[0][0]).toBe(TEST_HANDLE);
  expect(exchange.mock.calls[0][1]).toMatchObject({ stage: "primary" });
  expect(JSON.stringify(exchange.mock.calls)).not.toContain("fragment-sentinel");
  expect(location.href).not.toContain("sentinel");
  expect(JSON.stringify(history.state)).not.toMatch(/sentinel|grant-secret/);
  expect(auth.login).not.toHaveBeenCalled();
});
it("retains expired mail only in memory for an explicit same-inbox reset request", async () => {
  vi.spyOn(api, "exchangeSigninCapability").mockRejectedValue(new ApiError(404, "x", { code: "capability_unavailable" }));
  const reset = vi.spyOn(api, "requestPasswordReset").mockResolvedValue(undefined);
  landing();
  fireEvent.change(await screen.findByLabelText("Email"), { target: { value: "a@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByText("This sign-in link is unavailable.");
  expect(reset).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Email me a new reset link" }));
  await screen.findByText(/If that email has an account/);
  expect(reset).toHaveBeenCalledWith("a@example.com", { prior_mail_token: "fragment-sentinel" });
});
it("ignores a late exchange after cancelling the landing", async () => {
  let resolve!: (result: { attempt_grant: string; expires_in: 300 }) => void;
  vi.spyOn(api, "exchangeSigninCapability").mockImplementation(() => new Promise(r => { resolve = r; }));
  const view = landing();
  fireEvent.change(await screen.findByLabelText("Email"), { target: { value: "a@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  view.unmount();
  resolve({ attempt_grant: "late-grant", expires_in: 300 });
  expect(JSON.stringify(history.state)).not.toContain("late-grant");
});

it("allows a signed-in recipient to exchange for same-session reauth without signing in", async () => {
  const exchange = vi.spyOn(api, "exchangeSigninCapability").mockResolvedValue({ attempt_grant: "reauth-grant", expires_in: 300 });
  landOn("/login#token=reauth-token");
  const user = { id: "owner", email: "a@example.com" } as unknown as import("@/lib/types").Me;
  render(<AuthContext.Provider value={{ ...auth, user }}><MemoryRouter initialEntries={[{ pathname: "/signin-link", state: { from: "/people" } }]}><Routes>
    <Route path="/signin-link" element={<SigninLinkPage />} /><Route path="/security" element={<Destination />} />
  </Routes></MemoryRouter></AuthContext.Provider>);
  expect(exchange).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
  await screen.findByText('{"from":"/people","email":"a@example.com"}');
  expect(exchange.mock.calls[0][1]).toMatchObject({ stage: "reauth" });
  expect(auth.login).not.toHaveBeenCalled();
});
it("refuses the retired /signin-link#token= mail without exchanging it", async () => {
  const exchange = vi.spyOn(api, "exchangeSigninCapability");
  landing("/signin-link#token=fragment-sentinel");
  expect(await screen.findByText("This link format has expired. Ask for a new link.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "request a new sign-in link" })).toBeTruthy();
  expect(screen.queryByLabelText("Email")).toBeNull();
  expect(exchange).not.toHaveBeenCalled();
  expect(document.body.innerHTML).not.toContain("fragment-sentinel");
});
