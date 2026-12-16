// One fresh passkey confirmation per privileged action.
import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { OperatorStepUpProvider, STEP_UP_AGAIN, useStepUp } from "./OperatorStepUp";

const mocks = vi.hoisted(() => {
  class ApiError extends Error {
    constructor(public status: number, message: string) { super(message); }
  }
  return {
    ApiError,
    stepUpOptions: vi.fn(),
    stepUpComplete: vi.fn(),
    assert: vi.fn(),
  };
});
vi.mock("@/lib/api", () => ({
  ApiError: mocks.ApiError,
  api: { stepUpOptions: mocks.stepUpOptions, stepUpComplete: mocks.stepUpComplete },
  assertOperatorPasskey: mocks.assert,
  isStepUpRequired: (e: unknown) =>
    e instanceof mocks.ApiError && e.status === 403 && e.message === "operator_step_up_required",
}));
vi.mock("@/lib/browserSession", () => ({ BROWSER_BOUNDARY_EVENT: "boundary" }));

const CHALLENGE = { challenge_id: "c-1", options: {} };
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function Harness({ mutate }: { mutate: (receipt: string) => Promise<unknown> }) {
  const stepUp = useStepUp();
  const [outcome, setOutcome] = useState("idle");
  return (
    <>
      <button
        onClick={() =>
          stepUp("operator_factor_reset", "admin-2", "reset this operator's passkey", mutate).then(
            (value) => setOutcome(value === undefined ? "cancelled" : "done"),
            () => setOutcome("failed"),
          )
        }
      >
        Reset passkey
      </button>
      <p>outcome: {outcome}</p>
    </>
  );
}

function renderHarness(mutate: (receipt: string) => Promise<unknown>) {
  render(
    <OperatorStepUpProvider>
      <Harness mutate={mutate} />
    </OperatorStepUpProvider>,
  );
}

it("binds one receipt to one action, only after the gesture", async () => {
  mocks.stepUpOptions.mockResolvedValue(CHALLENGE);
  mocks.assert.mockResolvedValue({ id: "cred" });
  mocks.stepUpComplete.mockResolvedValue("receipt-1");
  const mutate = vi.fn().mockResolvedValue(true);
  renderHarness(mutate);
  await userEvent.click(screen.getByRole("button", { name: "Reset passkey" }));
  expect(mocks.stepUpOptions).toHaveBeenCalledWith("operator_factor_reset", "admin-2");
  expect(await screen.findByRole("dialog", { name: "Confirm it's you" })).toBeInTheDocument();
  expect(mocks.assert).not.toHaveBeenCalled();
  expect(mutate).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Use passkey" }));
  expect(mocks.stepUpComplete).toHaveBeenCalledWith(CHALLENGE, { id: "cred" });
  expect(mutate).toHaveBeenCalledExactlyOnceWith("receipt-1");
  expect(await screen.findByText("outcome: done")).toBeInTheDocument();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("cancelling fresh verification sends no privileged mutation", async () => {
  mocks.stepUpOptions.mockResolvedValue(CHALLENGE);
  const mutate = vi.fn();
  renderHarness(mutate);
  await userEvent.click(screen.getByRole("button", { name: "Reset passkey" }));
  await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  expect(await screen.findByText("outcome: cancelled")).toBeInTheDocument();
  expect(mocks.assert).not.toHaveBeenCalled();
  expect(mutate).not.toHaveBeenCalled();
});

it("a refused receipt asks for a NEW assertion and never replays on its own", async () => {
  mocks.stepUpOptions.mockResolvedValue(CHALLENGE);
  mocks.assert.mockResolvedValue({ id: "cred" });
  mocks.stepUpComplete.mockResolvedValueOnce("receipt-1").mockResolvedValueOnce("receipt-2");
  const mutate = vi
    .fn()
    .mockRejectedValueOnce(new mocks.ApiError(403, "operator_step_up_required"))
    .mockResolvedValueOnce(true);
  renderHarness(mutate);
  await userEvent.click(screen.getByRole("button", { name: "Reset passkey" }));
  await userEvent.click(await screen.findByRole("button", { name: "Use passkey" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(STEP_UP_AGAIN);
  expect(mutate).toHaveBeenCalledTimes(1);
  expect(mocks.stepUpOptions).toHaveBeenCalledTimes(2);
  await userEvent.click(screen.getByRole("button", { name: "Use passkey" }));
  expect(mutate).toHaveBeenLastCalledWith("receipt-2");
  expect(await screen.findByText("outcome: done")).toBeInTheDocument();
});

it("hands any other failure back without retrying, and keeps the prompt for a passkey error", async () => {
  mocks.stepUpOptions.mockResolvedValue(CHALLENGE);
  mocks.assert.mockRejectedValueOnce(new mocks.ApiError(400, "The passkey was not accepted."));
  mocks.assert.mockResolvedValue({ id: "cred" });
  mocks.stepUpComplete.mockResolvedValue("receipt-1");
  const mutate = vi.fn().mockRejectedValue(new mocks.ApiError(409, "already redeemed"));
  renderHarness(mutate);
  await userEvent.click(screen.getByRole("button", { name: "Reset passkey" }));
  await userEvent.click(await screen.findByRole("button", { name: "Use passkey" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The passkey was not accepted.");
  expect(mutate).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Use passkey" }));
  expect(await screen.findByText("outcome: failed")).toBeInTheDocument();
  expect(mutate).toHaveBeenCalledTimes(1);
});

it("a session boundary closes the prompt and discards the pending action", async () => {
  mocks.stepUpOptions.mockResolvedValue(CHALLENGE);
  const mutate = vi.fn();
  renderHarness(mutate);
  await userEvent.click(screen.getByRole("button", { name: "Reset passkey" }));
  expect(await screen.findByRole("dialog")).toBeInTheDocument();
  await act(async () => window.dispatchEvent(new Event("boundary")));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(await screen.findByText("outcome: cancelled")).toBeInTheDocument();
  expect(mutate).not.toHaveBeenCalled();
});

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const promptCancel = () =>
  userEvent.click(
    within(screen.getByRole("dialog", { name: "Confirm it's you" })).getByRole("button", { name: "Cancel" }),
  );
async function acceptPrompt() {
  await userEvent.click(screen.getByRole("button", { name: "Reset passkey" }));
  await userEvent.click(await screen.findByRole("button", { name: "Use passkey" }));
}
function abandonedAuthenticator() {
  let answer: (value: unknown) => void = () => {};
  mocks.assert.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  return (value: unknown) => answer(value);
}

it("a cancel over a hung authenticator sends nothing when it answers late", async () => {
  mocks.stepUpOptions.mockResolvedValue(CHALLENGE);
  mocks.stepUpComplete.mockResolvedValue("receipt-1");
  const answer = abandonedAuthenticator();
  const mutate = vi.fn().mockResolvedValue({ ok: true });
  renderHarness(mutate);
  await acceptPrompt();
  await promptCancel();
  expect(await screen.findByText("outcome: cancelled")).toBeInTheDocument();
  answer({ id: "credential" });
  await waitFor(() => expect(mocks.stepUpComplete).toHaveBeenCalledOnce());
  await tick();
  expect(mutate).not.toHaveBeenCalled();
});

it("a cancel after the action is out waits for what the action did", async () => {
  mocks.stepUpOptions.mockResolvedValue(CHALLENGE);
  mocks.stepUpComplete.mockResolvedValue("receipt-1");
  mocks.assert.mockResolvedValue({ id: "credential" });
  let answer: (value: unknown) => void = () => {};
  const mutate = vi.fn().mockReturnValue(new Promise((resolve) => (answer = resolve)));
  renderHarness(mutate);
  await acceptPrompt();
  await waitFor(() => expect(mutate).toHaveBeenCalledOnce());
  await promptCancel();
  await tick();
  expect(screen.getByText("outcome: idle")).toBeInTheDocument();
  answer({ ok: true });
  expect(await screen.findByText("outcome: done")).toBeInTheDocument();
});

it("a refusal after the cancel reaches the caller", async () => {
  mocks.stepUpOptions.mockResolvedValue(CHALLENGE);
  mocks.stepUpComplete.mockResolvedValue("receipt-1");
  mocks.assert.mockResolvedValue({ id: "credential" });
  let refuse: (reason: unknown) => void = () => {};
  const mutate = vi.fn().mockReturnValue(new Promise((_resolve, reject) => (refuse = reject)));
  renderHarness(mutate);
  await acceptPrompt();
  await waitFor(() => expect(mutate).toHaveBeenCalledOnce());
  await promptCancel();
  refuse(new mocks.ApiError(409, "conflict"));
  expect(await screen.findByText("outcome: failed")).toBeInTheDocument();
});

it("a refused receipt after the cancel asks for nothing more", async () => {
  mocks.stepUpOptions.mockResolvedValue(CHALLENGE);
  mocks.stepUpComplete.mockResolvedValue("receipt-1");
  mocks.assert.mockResolvedValue({ id: "credential" });
  let refuse: (reason: unknown) => void = () => {};
  const mutate = vi.fn().mockReturnValue(new Promise((_resolve, reject) => (refuse = reject)));
  renderHarness(mutate);
  await acceptPrompt();
  await waitFor(() => expect(mutate).toHaveBeenCalledOnce());
  await promptCancel();
  refuse(new mocks.ApiError(403, "operator_step_up_required"));
  expect(await screen.findByText("outcome: cancelled")).toBeInTheDocument();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(mocks.stepUpOptions).toHaveBeenCalledOnce();
});

it("a newer prompt is usable and survives the abandoned ceremony's late answers", async () => {
  mocks.stepUpOptions.mockResolvedValue(CHALLENGE);
  mocks.stepUpComplete.mockResolvedValue("receipt-1");
  const answer = abandonedAuthenticator();
  const mutate = vi.fn().mockResolvedValue({ ok: true });
  renderHarness(mutate);
  await acceptPrompt();
  await promptCancel();
  await userEvent.click(screen.getByRole("button", { name: "Reset passkey" }));
  expect(await screen.findByRole("button", { name: "Use passkey" })).toBeEnabled();
  answer({ id: "credential" });
  await waitFor(() => expect(mocks.stepUpComplete).toHaveBeenCalledOnce());
  await tick();
  expect(screen.getByRole("dialog", { name: "Confirm it's you" })).toBeInTheDocument();
  expect(mutate).not.toHaveBeenCalled();
});

it("an abandoned ceremony's passkey error stays off a newer prompt", async () => {
  mocks.stepUpOptions.mockResolvedValue(CHALLENGE);
  let fail: (reason: unknown) => void = () => {};
  mocks.assert.mockReturnValueOnce(new Promise((_resolve, reject) => (fail = reject)));
  renderHarness(vi.fn());
  await acceptPrompt();
  await promptCancel();
  await userEvent.click(screen.getByRole("button", { name: "Reset passkey" }));
  await screen.findByRole("button", { name: "Use passkey" });
  fail(new Error("gone"));
  await tick();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
