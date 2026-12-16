import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { formatLocal } from "@/lib/secopsLabels";
import { RevokeTokenDialog } from "./RevokeTokenDialog";

const TOKEN = "00000000-0000-4000-8000-000000000021";
const ALERT = "00000000-0000-4000-8000-000000000022";
const mocks = vi.hoisted(() => ({ stepUp: vi.fn(), revokeToken: vi.fn() }));
vi.mock("@/lib/secopsApi", () => ({ secopsApi: { revokeToken: mocks.revokeToken } }));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));

const RESULT = { token_id: TOKEN, revoked_at: "2026-11-05T14:03:22Z", notice: "sent" };

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function open(alertId?: string) {
  const onClose = vi.fn();
  const onDone = vi.fn();
  render(<RevokeTokenDialog open tokenId={TOKEN} alertId={alertId} onClose={onClose} onDone={onDone} />);
  return { onClose, onDone };
}

const confirm = () => userEvent.click(screen.getByRole("button", { name: "Revoke token" }));

it("steps up against the token and names the alert as evidence", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.revokeToken.mockResolvedValue(RESULT);
  open(ALERT);
  await confirm();
  expect(mocks.stepUp).toHaveBeenCalledWith("security_response", TOKEN, "revoke this token", expect.any(Function));
  expect(mocks.revokeToken).toHaveBeenCalledWith({ target: TOKEN, alert_id: ALERT, token_id: TOKEN }, "receipt-1");
});

it("steps up against the token with no alert", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.revokeToken.mockResolvedValue(RESULT);
  open();
  await confirm();
  expect(mocks.stepUp).toHaveBeenCalledWith("security_response", TOKEN, "revoke this token", expect.any(Function));
  expect(mocks.revokeToken).toHaveBeenCalledWith({ target: TOKEN, alert_id: null, token_id: TOKEN }, "receipt-1");
});

it("shows the revocation time in UTC, then local", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.revokeToken.mockResolvedValue(RESULT);
  open();
  await confirm();
  expect(
    await screen.findByText(`Revoked at 2026-11-05 14:03:22 UTC (${formatLocal(RESULT.revoked_at)}).`),
  ).toBeInTheDocument();
});

it.each([
  ["sent", /handed to the mail service.*doesn't prove it arrived/i],
  ["failed", /could not be sent/i],
  ["not_configured", /mail isn't set up here/i],
  ["uncertain", /can't tell whether/i],
  ["pending", /still sending/i],
])("reports a %s notice honestly", async (notice, copy) => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.revokeToken.mockResolvedValue({ ...RESULT, notice });
  const { onClose, onDone } = open(ALERT);
  await confirm();
  expect(await screen.findByText(copy)).toBeInTheDocument();
  expect(screen.getByText(/2026-11-05 14:03:22 UTC/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(onDone).toHaveBeenCalledOnce();
  expect(onClose).toHaveBeenCalledOnce();
});

it("cancelling step-up changes nothing", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const { onClose, onDone } = open(ALERT);
  await confirm();
  await waitFor(() => expect(screen.getByRole("button", { name: "Revoke token" })).toBeEnabled());
  expect(mocks.revokeToken).not.toHaveBeenCalled();
  expect(onDone).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
});

it("a refusal shows its refusalMessage", async () => {
  mocks.stepUp.mockRejectedValue(new Error("token_already_revoked"));
  const { onDone } = open(ALERT);
  await confirm();
  expect(await screen.findByRole("alert")).toHaveTextContent("That token is already revoked.");
  expect(onDone).not.toHaveBeenCalled();
});

it("an expired token is refused in words", async () => {
  mocks.stepUp.mockRejectedValue(new Error("token_expired"));
  const { onDone } = open(ALERT);
  await confirm();
  expect(await screen.findByRole("alert")).toHaveTextContent("That token has already expired, so there's nothing to revoke.");
  expect(onDone).not.toHaveBeenCalled();
});

it("stays open while step-up is being prepared, so a finished action keeps its result", async () => {
  let finish: (value: unknown) => void = () => {};
  mocks.stepUp.mockReturnValue(new Promise((resolve) => (finish = resolve)));
  const { onClose } = open(ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Revoke token" }));
  const cancel = screen.getByRole("button", { name: "Cancel" });
  expect(cancel).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  await userEvent.keyboard("{Escape}");
  fireEvent.click(screen.getByRole("dialog").parentElement as HTMLElement);
  expect(onClose).not.toHaveBeenCalled();
  finish(RESULT);
  expect(await screen.findByText(/2026-11-05 14:03:22 UTC/)).toBeInTheDocument();
});

it("can be dismissed again once step-up is cancelled", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const { onClose } = open(ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Revoke token" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled());
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledOnce();
});
