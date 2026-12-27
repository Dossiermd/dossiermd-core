import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import { CreateUnitDialog } from "./CreateUnitDialog";
import { passwordHashAccount } from "@/test/accountMode";
// These suites describe a password-hash account: the form sends its password as before.
beforeEach(() => { passwordHashAccount(); });

const refreshUser = vi.fn();
let authUser: { units: { id: string }[] } | null = null;
vi.mock("@/providers/AuthProvider", async (original) => ({ ...await original<typeof import("@/providers/AuthProvider")>(), useAuth: () => ({ user: authUser, refreshUser }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f1" }, setActiveUnitId: vi.fn() }) }));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, createUnit: vi.fn(), twofaStatus: vi.fn() } };
});

async function openDialog() {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><CreateUnitDialog /></QueryClientProvider>);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: /new family/i }));
  await user.type(screen.getByLabelText("Family name"), "Mum & Dad");
  return user;
}

beforeEach(() => {
  vi.clearAllMocks();
  authUser = null;
  refreshUser.mockResolvedValue(undefined);
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: true, recovery_codes_remaining: 10, has_passkey: false });
  vi.mocked(api.createUnit).mockResolvedValue({ id: "f2", name: "Mum & Dad", recovery_code: "quasar nimbus falcon" } as never);
});
afterEach(cleanup);

// A new family (and its recovery phrase) takes the same re-auth as leaving one.
it("sends the name with the password and authenticator code", async () => {
  const user = await openDialog();
  expect(screen.getByText("Confirm it's you. Your new family gets its own recovery phrase.")).toBeTruthy();
  expect(screen.getByLabelText("Family name").getAttribute("maxlength")).toBe("200");
  const create = screen.getByRole("button", { name: "Create family" }) as HTMLButtonElement;
  expect(create.disabled).toBe(true);
  await user.type(screen.getByLabelText("Your password"), "password123");
  await user.type(await screen.findByLabelText("Authentication code"), "123456");
  await user.click(create);
  await waitFor(() => expect(api.createUnit).toHaveBeenCalledWith({ name: "Mum & Dad", password: "password123", totp_code: "123456" }));
  expect(await screen.findByText("Family created")).toBeTruthy();
});

it("keeps a refused password inline and sends nothing else", async () => {
  vi.mocked(api.createUnit).mockRejectedValueOnce(new ApiError(400, "current password is incorrect"));
  const user = await openDialog();
  await user.type(screen.getByLabelText("Your password"), "wrong-password");
  await user.type(await screen.findByLabelText("Authentication code"), "123456");
  await user.click(screen.getByRole("button", { name: "Create family" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "That password didn't match.");
  expect(screen.queryByText("Family created")).toBeNull();
});

// One family per login. The action is hidden once /me lists any family.
it("hides the action for an account that already belongs to a family", () => {
  authUser = { units: [{ id: "f1" }] };
  render(<QueryClientProvider client={new QueryClient()}><CreateUnitDialog /></QueryClientProvider>);
  expect(screen.queryByRole("button", { name: /new family/i })).toBeNull();
});

it("keeps first-family creation for an account with no family", () => {
  authUser = { units: [] };
  render(<QueryClientProvider client={new QueryClient()}><CreateUnitDialog /></QueryClientProvider>);
  expect(screen.getByRole("button", { name: /new family/i })).toBeTruthy();
});

it("shows the fixed copy inline when an old tab is refused and keeps the name", async () => {
  const message = "This account already belongs to a family. To join or manage a different household, use a separate login.";
  vi.mocked(api.createUnit).mockRejectedValueOnce(
    new ApiError(409, message, { code: "family_already_exists", message }, true));
  const user = await openDialog();
  await user.type(screen.getByLabelText("Your password"), "password123");
  await user.type(await screen.findByLabelText("Authentication code"), "123456");
  await user.click(screen.getByRole("button", { name: "Create family" }));
  expect(await screen.findByText(message)).toBeTruthy();
  expect((screen.getByLabelText("Family name") as HTMLInputElement).value).toBe("Mum & Dad");
  expect(screen.queryByText("Family created")).toBeNull();
});
