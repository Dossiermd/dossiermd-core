// Password, then the operator passkey; enrollment with the CLI code.
import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { LoginPage } from "./LoginPage";

const mocks = vi.hoisted(() => {
  class ApiError extends Error {
    constructor(public status: number, message: string) { super(message); }
  }
  return {
    ApiError,
    login: vi.fn(),
    completeFactor: vi.fn(),
    assert: vi.fn(),
    create: vi.fn(),
    api: { operatorEnrollmentOptions: vi.fn(), operatorEnrollmentComplete: vi.fn() },
  };
});
vi.mock("@/lib/api", () => ({
  api: mocks.api,
  ApiError: mocks.ApiError,
  assertOperatorPasskey: mocks.assert,
  createOperatorPasskey: mocks.create,
}));
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ login: mocks.login, completeFactor: mocks.completeFactor, sessionMessage: null }),
}));

const CHALLENGE = { challenge_id: "c-1", options: { challenge: "AAAA" } };
const CODE = "A".repeat(43);
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

async function signIn() {
  render(<LoginPage />);
  await userEvent.type(screen.getByLabelText("Email"), "ops@example.com");
  await userEvent.type(screen.getByLabelText("Password"), "supersecretpw123");
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

it("asks for the passkey after the password and signs in only on the gesture", async () => {
  mocks.login.mockResolvedValue(CHALLENGE);
  mocks.assert.mockResolvedValue({ id: "cred" });
  mocks.completeFactor.mockResolvedValue(undefined);
  await signIn();
  expect(mocks.login).toHaveBeenCalledWith("ops@example.com", "supersecretpw123");
  expect(screen.getByRole("dialog", { name: "Confirm it's you" })).toBeInTheDocument();
  expect(mocks.assert).not.toHaveBeenCalled();
  expect(mocks.completeFactor).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Use passkey" }));
  expect(mocks.assert).toHaveBeenCalledWith(CHALLENGE);
  expect(mocks.completeFactor).toHaveBeenCalledWith(CHALLENGE, { id: "cred" });
});

it("keeps the prompt open with the refusal, and Cancel returns to the password form", async () => {
  mocks.login.mockResolvedValue(CHALLENGE);
  mocks.assert.mockRejectedValue(new mocks.ApiError(400, "That passkey could not be verified."));
  await signIn();
  await userEvent.click(screen.getByRole("button", { name: "Use passkey" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That passkey could not be verified.");
  expect(mocks.completeFactor).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
});

it("states the recovery paths and never promises email recovery", async () => {
  render(<LoginPage />);
  expect(
    screen.getByText(
      "Lost your passkey? Ask another super admin to reset your operator passkey, or use the offline operator recovery command. Email reset cannot restore operator access.",
    ),
  ).toBeInTheDocument();
});

it("shows a refused password and opens no prompt", async () => {
  mocks.login.mockRejectedValue(new mocks.ApiError(401, "invalid credentials"));
  await signIn();
  expect(await screen.findByRole("alert")).toHaveTextContent("invalid credentials");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("enrolls a passkey with the one-use code, then asks the operator to sign in", async () => {
  mocks.login.mockResolvedValue({ kind: "no_session", reason: "enrollment_required" });
  mocks.api.operatorEnrollmentOptions.mockResolvedValue(CHALLENGE);
  mocks.create.mockResolvedValue({ id: "new" });
  mocks.api.operatorEnrollmentComplete.mockResolvedValue({ kind: "no_session", reason: "enrolled" });
  await signIn();
  expect(screen.getByRole("heading", { name: "Add your operator passkey" })).toBeInTheDocument();
  await userEvent.type(screen.getByLabelText("Enrollment code"), CODE);
  await userEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect(mocks.api.operatorEnrollmentOptions).toHaveBeenCalledWith(
    "ops@example.com",
    "supersecretpw123",
    CODE,
  );
  expect(mocks.create).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Create passkey" }));
  expect(mocks.create).toHaveBeenCalledWith(CHALLENGE);
  expect(mocks.api.operatorEnrollmentComplete).toHaveBeenCalledWith(CHALLENGE, { id: "new" });
  expect(await screen.findByRole("status")).toHaveTextContent("Passkey added. Sign in to continue.");
  expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
  expect(mocks.completeFactor).not.toHaveBeenCalled();
});

it("masks the one-use enrollment code and clears it on Back, Cancel and unmount", async () => {
  mocks.login.mockResolvedValue({ kind: "no_session", reason: "enrollment_required" });
  mocks.api.operatorEnrollmentOptions.mockResolvedValue(CHALLENGE);
  await signIn();
  const field = () => screen.getByLabelText("Enrollment code") as HTMLInputElement;
  expect(field()).toHaveAttribute("type", "password");
  await userEvent.type(field(), CODE);
  await userEvent.click(screen.getByRole("button", { name: "Back" }));
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
  expect(field().value).toBe("");
  // Cancel on the passkey prompt also drops the code.
  await userEvent.type(field(), CODE);
  await userEvent.click(screen.getByRole("button", { name: "Continue" }));
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
  expect(field().value).toBe("");
  // Unmounting discards the state that held it: a fresh page starts empty.
  await userEvent.type(field(), CODE);
  cleanup();
  await signIn();
  expect(field().value).toBe("");
});
