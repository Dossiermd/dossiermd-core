// The password step never reads /me; only the passkey completion signs in.
import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { act, cleanup, render, screen } from "@testing-library/react";
import { AuthProvider, useAuth } from "./AuthProvider";

const mocks = vi.hoisted(() => ({
  signedIn: false,
  api: { operatorPassword: vi.fn(), operatorFactor: vi.fn(), me: vi.fn(), logout: vi.fn() },
}));
vi.mock("@/lib/api", () => ({
  api: mocks.api,
  bootstrapSession: vi.fn().mockResolvedValue(undefined),
  hasSession: () => mocks.signedIn,
  isSessionRejected: () => false,
  sessionIdentity: () => 0,
}));
vi.mock("@/lib/browserSession", () => ({
  browserSession: { state: () => "signed_out", snapshot: () => (mocks.signedIn ? { access_token: "a" } : null) },
  BROWSER_BOUNDARY_EVENT: "boundary",
  BROWSER_STATE_EVENT: "state",
}));

let auth: ReturnType<typeof useAuth> | null = null;
function Probe() {
  auth = useAuth();
  return <p>{auth.admin ? `signed in as ${auth.admin.email}` : "signed out"}</p>;
}
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  mocks.signedIn = false;
  auth = null;
});

it("returns the password step without reading /me, and signs in after the factor", async () => {
  const challenge = { challenge_id: "c", options: {} };
  mocks.api.operatorPassword.mockResolvedValue(challenge);
  mocks.api.operatorFactor.mockImplementation(async () => {
    mocks.signedIn = true;
  });
  mocks.api.me.mockResolvedValue({ id: "a", email: "ops@example.com", role: "super_admin" });
  await act(async () => {
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );
  });
  let step: unknown;
  await act(async () => {
    step = await auth!.login("ops@example.com", "pw");
  });
  expect(step).toEqual(challenge);
  expect(mocks.api.me).not.toHaveBeenCalled();
  expect(screen.getByText("signed out")).toBeInTheDocument();
  await act(async () => {
    await auth!.completeFactor(challenge, { id: "cred" });
  });
  expect(mocks.api.operatorFactor).toHaveBeenCalledWith(challenge, { id: "cred" });
  expect(mocks.api.me).toHaveBeenCalledTimes(1);
  expect(screen.getByText("signed in as ops@example.com")).toBeInTheDocument();
});
