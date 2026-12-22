// Every operator directory change needs its own fresh step-up.
import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { AdminsPage, RESET_DONE } from "./AdminsPage";

const TARGET = "00000000-0000-4000-8000-000000000002";
const mocks = vi.hoisted(() => ({
  stepUp: vi.fn(),
  toast: vi.fn(),
  api: {
    listAdmins: vi.fn(),
    resetAdminFactor: vi.fn(),
    deleteAdmin: vi.fn(),
    updateAdmin: vi.fn(),
    createAdmin: vi.fn(),
  },
}));
const FakeApiError = vi.hoisted(
  () =>
    class extends Error {
      constructor(message: string, public detailMessage?: string) {
        super(message);
      }
    },
);
vi.mock("@/lib/api", () => ({ api: mocks.api, ApiError: FakeApiError }));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));
vi.mock("@/components/Toast", () => ({ toast: mocks.toast }));
vi.mock("@/components/AdminShell", () => ({
  PageHeader: ({ title, action }: { title: string; action?: React.ReactNode }) => (
    <>
      <h1>{title}</h1>
      {action}
    </>
  ),
}));
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ admin: { id: "00000000-0000-4000-8000-000000000001" } }),
}));

const OTHER = {
  id: TARGET,
  email: "other@example.com",
  display_name: "Other",
  role: "admin",
  is_active: true,
  last_login_at: null,
  created_at: "2026-10-26T12:00:00Z",
};
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

async function renderDirectory() {
  mocks.api.listAdmins.mockResolvedValue([OTHER]);
  vi.stubGlobal("confirm", () => true);
  render(<AdminsPage />);
  expect(await screen.findByText("Other")).toBeInTheDocument();
}

it("cancelling fresh verification sends no privileged mutation", async () => {
  mocks.stepUp.mockResolvedValue(undefined); // the operator cancelled the passkey prompt
  await renderDirectory();
  await userEvent.click(screen.getByRole("button", { name: "Reset passkey" }));
  expect(mocks.stepUp).toHaveBeenCalledWith(
    "operator_factor_reset",
    TARGET,
    "reset this operator's passkey",
    expect.any(Function),
  );
  expect(mocks.api.resetAdminFactor).not.toHaveBeenCalled();
  expect(mocks.toast).not.toHaveBeenCalled();
  expect(screen.getByText("Other")).toBeInTheDocument();
});

it("a confirmed reset sends the one receipt to that target and tells the CLI next step", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-7"));
  mocks.api.resetAdminFactor.mockResolvedValue(undefined);
  await renderDirectory();
  await userEvent.click(screen.getByRole("button", { name: "Reset passkey" }));
  await waitFor(() => expect(mocks.api.resetAdminFactor).toHaveBeenCalledWith(TARGET, "receipt-7"));
  expect(mocks.toast).toHaveBeenCalledWith(RESET_DONE);
  expect(RESET_DONE).toBe("Passkey reset. Use the CLI enrollment code to add a new passkey.");
});

it("deactivate and remove each ask for their own operator_manage receipt", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-8"));
  mocks.api.updateAdmin.mockResolvedValue(OTHER);
  mocks.api.deleteAdmin.mockResolvedValue(undefined);
  await renderDirectory();
  await userEvent.click(screen.getByRole("button", { name: "Deactivate" }));
  await waitFor(() =>
    expect(mocks.api.updateAdmin).toHaveBeenCalledWith(TARGET, { is_active: false }, "receipt-8"),
  );
  await userEvent.click(screen.getByRole("button", { name: "Remove Other" }));
  await waitFor(() => expect(mocks.api.deleteAdmin).toHaveBeenCalledWith(TARGET, "receipt-8"));
  const purposes = mocks.stepUp.mock.calls.map(([purpose, target]) => [purpose, target]);
  expect(purposes).toEqual([
    ["operator_manage", TARGET],
    ["operator_manage", TARGET],
  ]);
});

it("shows the server's password-policy sentence when a new password is refused", async () => {
  const sentence = "Choose a less predictable password. Avoid common passwords, your name, your email address and DossierMD.";
  mocks.stepUp.mockRejectedValue(new FakeApiError("Request failed (422)", sentence));
  await renderDirectory();
  await userEvent.click(screen.getByRole("button", { name: "Edit Other" }));
  await userEvent.type(screen.getByLabelText(/new password/i), "other other other");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText(sentence)).toBeInTheDocument();
});

it("your own row has no password field and points to Your account", async () => {
  mocks.api.listAdmins.mockResolvedValue([
    { ...OTHER, id: "00000000-0000-4000-8000-000000000001", display_name: "Me" },
  ]);
  render(<AdminsPage />, { wrapper: MemoryRouter });
  expect(await screen.findByText("Me")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /edit/i }));
  expect(screen.getByRole("link", { name: "Your account" })).toHaveAttribute("href", "/account");
  expect(screen.queryByLabelText(/New password/)).not.toBeInTheDocument();
});
