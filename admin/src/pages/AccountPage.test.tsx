// The signed-in operator's own password and passkeys, each change behind a fresh step-up.
import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  AccountPage,
  PASSKEY_NAME_INVALID,
  PASSKEY_REMOVED,
  PASSKEY_START_AGAIN,
  PASSKEY_UNCONFIRMED,
  PASSWORD_CHANGED,
  PASSWORD_UNCONFIRMED,
  PHONE_REMOVED,
} from "./AccountPage";

const ME = "00000000-0000-4000-8000-000000000001";
const mocks = vi.hoisted(() => ({
  stepUp: vi.fn(),
  toast: vi.fn(),
  clearTokens: vi.fn(),
  create: vi.fn(),
  qr: vi.fn(),
  api: {
    changePassword: vi.fn(),
    passkeys: vi.fn(),
    passkeyAddOptions: vi.fn(),
    passkeyAddComplete: vi.fn(),
    removePasskey: vi.fn(),
    phoneCode: vi.fn(),
  },
}));
const errors = vi.hoisted(() => ({
  ApiError: class extends Error {
    constructor(
      message: string,
      public detailMessage?: string,
      public code?: string,
    ) {
      super(message);
    }
  },
  NetworkError: class extends Error {},
}));
vi.mock("@/lib/api", () => ({
  api: mocks.api,
  clearTokens: mocks.clearTokens,
  createOperatorPasskey: mocks.create,
  ...errors,
}));
vi.mock("qrcode", () => ({ default: { toDataURL: mocks.qr } }));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));
vi.mock("@/components/Toast", () => ({ toast: mocks.toast }));
vi.mock("@/components/AdminShell", () => ({
  PageHeader: ({ title }: { title: string }) => <h1>{title}</h1>,
}));
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ admin: { id: ME, email: "me@example.com" } }),
}));

const LAPTOP = {
  id: "00000000-0000-4000-8000-00000000000a",
  kind: "passkey",
  label: "Laptop",
  created_at: "2026-10-26T12:00:00Z",
  last_used_at: "2026-11-26T12:00:00Z",
};
const KEY = {
  id: "00000000-0000-4000-8000-00000000000b",
  kind: "passkey",
  label: "Security key",
  created_at: "2026-11-01T12:00:00Z",
  last_used_at: null,
};
const PHONE = {
  id: "00000000-0000-4000-8000-00000000000c",
  kind: "phone",
  label: "Test phone",
  created_at: "2026-12-01T12:00:00Z",
  last_used_at: null,
};
const CHALLENGE = { challenge_id: "c-1", options: {} };

beforeEach(() => {
  mocks.stepUp.mockImplementation(
    (_purpose: string, _target: string, _action: string, mutate: (r: string) => unknown) =>
      mutate("receipt-1"),
  );
  mocks.api.passkeys.mockResolvedValue([LAPTOP, KEY]);
  mocks.qr.mockResolvedValue("data:image/png;base64,qr");
});
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
  vi.unstubAllGlobals();
});

async function submitPassword(again = "a much better phrase") {
  render(<AccountPage />);
  await screen.findByText("Laptop");
  await userEvent.type(screen.getByLabelText("Current password"), "the old phrase");
  await userEvent.type(screen.getByLabelText(/^New password(?! again)/), "a much better phrase");
  await userEvent.type(screen.getByLabelText("New password again"), again);
  await userEvent.click(screen.getByRole("button", { name: "Change password" }));
}

it("a password change is bound to this operator and ends the session", async () => {
  mocks.api.changePassword.mockResolvedValue(undefined);
  await submitPassword();
  expect(mocks.stepUp).toHaveBeenCalledWith(
    "own_password",
    ME,
    "change your password",
    expect.any(Function),
  );
  expect(mocks.api.changePassword).toHaveBeenCalledExactlyOnceWith(
    { current_password: "the old phrase", new_password: "a much better phrase" },
    "receipt-1",
  );
  expect(mocks.toast).toHaveBeenCalledWith(PASSWORD_CHANGED);
  expect(mocks.clearTokens).toHaveBeenCalledTimes(1);
});

it("mismatched new passwords ask for no passkey", async () => {
  await submitPassword("a different phrase");
  expect(screen.getByRole("alert")).toHaveTextContent("The new passwords don't match.");
  expect(mocks.stepUp).not.toHaveBeenCalled();
});

it("a cancelled confirmation changes nothing", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  await submitPassword();
  expect(mocks.api.changePassword).not.toHaveBeenCalled();
  expect(mocks.clearTokens).not.toHaveBeenCalled();
  expect(mocks.toast).not.toHaveBeenCalled();
});

it("a refused password keeps the session and shows the server's sentence", async () => {
  mocks.api.changePassword.mockRejectedValue(
    new errors.ApiError("Request failed (400)", "That isn't your current password."),
  );
  await submitPassword();
  expect(await screen.findByRole("alert")).toHaveTextContent("That isn't your current password.");
  expect(mocks.clearTokens).not.toHaveBeenCalled();
});

it("a lost answer never claims the password stayed the same", async () => {
  mocks.api.changePassword.mockRejectedValue(new errors.NetworkError("offline"));
  await submitPassword();
  expect(await screen.findByRole("alert")).toHaveTextContent(PASSWORD_UNCONFIRMED);
  expect(mocks.toast).not.toHaveBeenCalled();
});

async function beginAdd() {
  render(<AccountPage />);
  await screen.findByText("Laptop");
  await userEvent.type(screen.getByLabelText(/Name for the new passkey/), " Phone ");
  await userEvent.click(screen.getByRole("button", { name: "Add a passkey" }));
  return within(await screen.findByRole("dialog", { name: "Create the new passkey" }));
}

it("adds a passkey only after its own click, and keeps the session", async () => {
  mocks.api.passkeyAddOptions.mockResolvedValue(CHALLENGE);
  mocks.create.mockResolvedValue({ id: "cred" });
  mocks.api.passkeyAddComplete.mockResolvedValue({ ...KEY, label: "Phone" });
  const prompt = await beginAdd();
  expect(mocks.stepUp).toHaveBeenCalledWith(
    "own_passkey_add",
    ME,
    "add another passkey",
    expect.any(Function),
  );
  expect(mocks.api.passkeyAddOptions).toHaveBeenCalledExactlyOnceWith("receipt-1");
  expect(mocks.create).not.toHaveBeenCalled();
  await userEvent.click(prompt.getByRole("button", { name: "Create passkey" }));
  expect(mocks.api.passkeyAddComplete).toHaveBeenCalledExactlyOnceWith(
    CHALLENGE,
    { id: "cred" },
    "Phone",
  );
  await waitFor(() => expect(mocks.api.passkeys).toHaveBeenCalledTimes(2));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(mocks.clearTokens).not.toHaveBeenCalled();
});

it("a lost answer to the new passkey reads the list instead of trying again", async () => {
  mocks.api.passkeyAddOptions.mockResolvedValue(CHALLENGE);
  mocks.create.mockResolvedValue({ id: "cred" });
  mocks.api.passkeyAddComplete.mockRejectedValue(new errors.NetworkError("offline"));
  const prompt = await beginAdd();
  await userEvent.click(prompt.getByRole("button", { name: "Create passkey" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(PASSKEY_UNCONFIRMED);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(mocks.api.passkeys).toHaveBeenCalledTimes(2);
  expect(mocks.api.passkeyAddComplete).toHaveBeenCalledTimes(1);
});

it("a passkey created after a cancel is never sent", async () => {
  mocks.api.passkeyAddOptions.mockResolvedValue(CHALLENGE);
  let answer: (credential: unknown) => void = () => {};
  mocks.create.mockReturnValue(new Promise((resolve) => (answer = resolve)));
  const prompt = await beginAdd();
  await userEvent.click(prompt.getByRole("button", { name: "Create passkey" }));
  await userEvent.click(prompt.getByRole("button", { name: "Cancel" }));
  answer({ id: "cred" });
  await waitFor(() => expect(screen.getByRole("button", { name: "Add a passkey" })).toBeEnabled());
  expect(mocks.api.passkeyAddComplete).not.toHaveBeenCalled();
  expect(mocks.toast).not.toHaveBeenCalled();
});

it("a cancelled authenticator can be tried again on the same challenge", async () => {
  mocks.api.passkeyAddOptions.mockResolvedValue(CHALLENGE);
  mocks.create.mockRejectedValueOnce(new Error("no")).mockResolvedValue({ id: "cred" });
  mocks.api.passkeyAddComplete.mockResolvedValue({ ...KEY, label: "Phone" });
  const prompt = await beginAdd();
  await userEvent.click(prompt.getByRole("button", { name: "Create passkey" }));
  expect(await prompt.findByRole("alert")).toBeInTheDocument();
  await userEvent.click(prompt.getByRole("button", { name: "Create passkey" }));
  expect(mocks.api.passkeyAddComplete).toHaveBeenCalledTimes(1);
});

it("a refused passkey closes the prompt and asks to start again", async () => {
  mocks.api.passkeyAddOptions.mockResolvedValue(CHALLENGE);
  mocks.create.mockResolvedValue({ id: "cred" });
  mocks.api.passkeyAddComplete.mockRejectedValue(
    new errors.ApiError(
      "Request failed (400)",
      "The sign-in request could not be accepted.",
      "operator_factor_invalid",
    ),
  );
  const prompt = await beginAdd();
  await userEvent.click(prompt.getByRole("button", { name: "Create passkey" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(PASSKEY_START_AGAIN);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("a name with a control character is refused before any passkey prompt", async () => {
  render(<AccountPage />);
  await screen.findByText("Laptop");
  await userEvent.click(screen.getByLabelText(/Name for the new passkey/));
  await userEvent.paste("My\u2028phone");
  await userEvent.click(screen.getByRole("button", { name: "Add a passkey" }));
  expect(screen.getByRole("alert")).toHaveTextContent(PASSKEY_NAME_INVALID);
  expect(mocks.stepUp).not.toHaveBeenCalled();
});

it("removing a passkey is bound to that passkey and ends the session", async () => {
  vi.stubGlobal("confirm", () => true);
  mocks.api.removePasskey.mockResolvedValue(undefined);
  render(<AccountPage />);
  await userEvent.click(await screen.findByRole("button", { name: "Remove Security key" }));
  expect(mocks.stepUp).toHaveBeenCalledWith(
    "own_passkey_remove",
    KEY.id,
    'remove the passkey "Security key"',
    expect.any(Function),
  );
  expect(mocks.api.removePasskey).toHaveBeenCalledExactlyOnceWith(KEY.id, "receipt-1");
  expect(mocks.toast).toHaveBeenCalledWith(PASSKEY_REMOVED);
  expect(mocks.clearTokens).toHaveBeenCalledTimes(1);
});

it("declining the question asks for no passkey", async () => {
  vi.stubGlobal("confirm", () => false);
  render(<AccountPage />);
  await userEvent.click(await screen.findByRole("button", { name: "Remove Laptop" }));
  expect(mocks.stepUp).not.toHaveBeenCalled();
});

it("the only passkey offers no removal and says why", async () => {
  mocks.api.passkeys.mockResolvedValue([LAPTOP]);
  render(<AccountPage />);
  expect(await screen.findByText(/This is your only passkey/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Remove/ })).not.toBeInTheDocument();
});

it("a phone never counts as the passkey that is left, and can always be removed", async () => {
  vi.stubGlobal("confirm", () => true);
  mocks.api.passkeys.mockResolvedValue([LAPTOP, PHONE]);
  mocks.api.removePasskey.mockResolvedValue(undefined);
  render(<AccountPage />);
  expect(await screen.findByText(/This is your only passkey/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Remove Laptop" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Remove Test phone" }));
  expect(mocks.stepUp).toHaveBeenCalledWith(
    "own_passkey_remove",
    PHONE.id,
    'remove the phone "Test phone"',
    expect.any(Function),
  );
  expect(mocks.toast).toHaveBeenCalledWith(PHONE_REMOVED);
  expect(mocks.clearTokens).toHaveBeenCalledTimes(1);
});

it("pairing shows the code once and reads the list when it closes", async () => {
  mocks.api.phoneCode.mockResolvedValue({
    code: "pairing-code",
    expires_at: "2026-12-23T12:10:00Z",
  });
  render(<AccountPage />);
  await screen.findByText("Laptop");
  await userEvent.click(screen.getByRole("button", { name: "Pair a phone" }));
  expect(mocks.stepUp).toHaveBeenCalledWith(
    "own_phone_add",
    ME,
    "pair a phone",
    expect.any(Function),
  );
  expect(mocks.api.phoneCode).toHaveBeenCalledExactlyOnceWith("receipt-1");
  const dialog = within(await screen.findByRole("dialog", { name: "Pair a phone" }));
  expect(await dialog.findByRole("img", { name: /Pairing code/ })).toBeInTheDocument();
  expect(mocks.qr.mock.calls[0][0]).toBe(
    `dossiermd-operator:pair?v=1&origin=${encodeURIComponent(window.location.origin)}&email=me%40example.com&code=pairing-code`,
  );
  await userEvent.click(dialog.getByRole("button", { name: "Done" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  await waitFor(() => expect(mocks.api.passkeys).toHaveBeenCalledTimes(2));
});

it("a cancelled confirmation shows no code", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  render(<AccountPage />);
  await screen.findByText("Laptop");
  await userEvent.click(screen.getByRole("button", { name: "Pair a phone" }));
  expect(mocks.api.phoneCode).not.toHaveBeenCalled();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});
