import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { OperatorStepUpProvider } from "@/components/OperatorStepUp";
import type { SecopsPlantedEndedOut } from "@/lib/secopsTypes";
import { CHANGES_INTRO, CHANGES_UNKNOWN, SecureAccountDialog } from "./SecureAccountDialog";

const USER = "00000000-0000-4000-8000-000000000011";
const ALERT = "00000000-0000-4000-8000-000000000012";
const mocks = vi.hoisted(() => ({
  stepUp: vi.fn(),
  secureAccount: vi.fn(),
  realPrompt: { on: false },
  stepUpOptions: vi.fn(),
  stepUpComplete: vi.fn(),
  assertOperatorPasskey: vi.fn(),
}));
vi.mock("@/lib/secopsApi", () => ({ secopsApi: { secureAccount: mocks.secureAccount } }));
vi.mock("@/components/OperatorStepUp", async (importActual) => {
  const real = await importActual<typeof import("@/components/OperatorStepUp")>();
  return { ...real, useStepUp: () => (mocks.realPrompt.on ? real.useStepUp() : mocks.stepUp) };
});
vi.mock("@/lib/api", async (importActual) => {
  const real = await importActual<typeof import("@/lib/api")>();
  return {
    ...real,
    assertOperatorPasskey: mocks.assertOperatorPasskey,
    api: { ...real.api, stepUpOptions: mocks.stepUpOptions, stepUpComplete: mocks.stepUpComplete },
  };
});

const RESULT = {
  user_id: USER,
  sessions_revoked: true,
  tokens_revoked: 2,
  passkeys_removed: 1,
  password_invalidated: true,
  notice: "sent",
  planted: {
    document_links: 0,
    report_links: 0,
    intake_links: 0,
    connection_codes: 0,
    claim_grants: 0,
    invitations: 0,
    schedules_paused: 0,
    emergency_grants: 0, emergency_requests: 0, emergency_changes: [],
    failed: false,
  },
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  mocks.realPrompt.on = false;
});

function open(alertId?: string) {
  const onClose = vi.fn();
  const onDone = vi.fn();
  render(<SecureAccountDialog open userId={USER} alertId={alertId} onClose={onClose} onDone={onDone} />);
  return { onClose, onDone };
}

const confirm = () => userEvent.click(screen.getByRole("button", { name: "Secure account" }));

it("renders nothing while closed", () => {
  render(<SecureAccountDialog open={false} userId={USER} onClose={vi.fn()} onDone={vi.fn()} />);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("shows both fixed warnings and the recovery phrase limit", () => {
  open();
  expect(
    screen.getByText("Unsent entries on this person's phones will be lost, because their devices are signed out."),
  ).toBeInTheDocument();
  expect(
    screen.getByText("Their two-factor setup stays. If an attacker enrolled it, the person will need support."),
  ).toBeInTheDocument();
  expect(screen.getByText(/An owner of the family should change its keys in the app/)).toBeInTheDocument();
});

it("steps up against the account and names the alert as evidence", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.secureAccount.mockResolvedValue(RESULT);
  open(ALERT);
  await confirm();
  expect(mocks.stepUp).toHaveBeenCalledWith("security_response", USER, "secure this account", expect.any(Function));
  expect(mocks.secureAccount).toHaveBeenCalledWith({ target: USER, alert_id: ALERT, user_id: USER }, "receipt-1");
});

it("steps up against the account with no alert", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.secureAccount.mockResolvedValue(RESULT);
  open();
  await confirm();
  expect(mocks.stepUp).toHaveBeenCalledWith("security_response", USER, "secure this account", expect.any(Function));
  expect(mocks.secureAccount).toHaveBeenCalledWith({ target: USER, alert_id: null, user_id: USER }, "receipt-1");
});

it("says what else securing ends", () => {
  open();
  expect(
    screen.getByText(
      "It also ends the share links, intake links, connection codes, claim grants and break-glass grants this account set up, cancels the invitations and break-glass requests it sent and pauses its report schedules.",
    ),
  ).toBeInTheDocument();
});

async function secureWith(planted: Partial<SecopsPlantedEndedOut>) {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.secureAccount.mockResolvedValue({ ...RESULT, planted: { ...RESULT.planted, ...planted } });
  open(ALERT);
  await confirm();
  await screen.findByText("Account secured");
}

it("lists changes to other admins' break-glass grants by id and state", async () => {
  const change = { family_id: "fam-1", changed_at: "2026-12-01T09:00:00Z" };
  await secureWith({
    emergency_changes: [
      { ...change, grant_id: "grant-1", state: "on" },
      { ...change, grant_id: "grant-2", state: "deleted" },
    ],
  });
  expect(screen.getByText(CHANGES_INTRO)).toBeInTheDocument();
  expect(screen.getByText(/^Family fam-1, grant grant-1: switched on, last changed .*2026/)).toBeInTheDocument();
  expect(screen.getByText(/^Family fam-1, grant grant-2: deleted, last changed /)).toBeInTheDocument();
});

it("says that no family was told when the changes can't be listed", async () => {
  await secureWith({ emergency_changes: null });
  expect(screen.getByText(CHANGES_UNKNOWN)).toBeInTheDocument();
  expect(screen.queryByText(CHANGES_INTRO)).not.toBeInTheDocument();
});

it("says nothing of other admins' grants when there are no changes", async () => {
  await secureWith({});
  expect(screen.queryByText(/other admins/)).not.toBeInTheDocument();
});

it("states what it ended that works without a session", async () => {
  await secureWith({ document_links: 2, report_links: 1, invitations: 1, schedules_paused: 3, emergency_grants: 1 });
  for (const line of [
    "2 document share links ended.",
    "1 report share link ended.",
    "1 invitation cancelled.",
    "3 report schedules paused.",
    "1 break-glass grant switched off.",
  ]) {
    expect(screen.getByText(line)).toBeInTheDocument();
  }
  expect(screen.queryByText(/intake link/)).not.toBeInTheDocument();
  expect(screen.queryByText(/could not be ended/)).not.toBeInTheDocument();
});

it("says so when nothing else was live", async () => {
  await secureWith({});
  expect(screen.getByText("Nothing else this account set up was still live.")).toBeInTheDocument();
});

it("tells the operator to check by hand when ending them failed", async () => {
  await secureWith({ document_links: 1, failed: true });
  expect(screen.getByText("1 document share link ended.")).toBeInTheDocument();
  expect(
    screen.getByText(
      "Some of what this account set up could not be ended, so it may still work. Check the person's share links, intake links, connection codes, claim grants, break-glass grants and requests, invitations and report schedules.",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByText("Nothing else this account set up was still live.")).not.toBeInTheDocument();
});

it("cancelling step-up changes nothing", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const { onClose, onDone } = open(ALERT);
  await confirm();
  await waitFor(() => expect(screen.getByRole("button", { name: "Secure account" })).toBeEnabled());
  expect(mocks.secureAccount).not.toHaveBeenCalled();
  expect(onDone).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it.each([
  ["sent", /handed to the mail service.*doesn't prove it arrived/i],
  ["failed", /could not be sent/i],
  ["not_configured", /mail isn't set up here/i],
  ["uncertain", /can't tell whether/i],
  ["pending", /still sending/i],
])("reports a %s notice honestly", async (notice, copy) => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.secureAccount.mockResolvedValue({ ...RESULT, notice });
  open(ALERT);
  await confirm();
  expect(await screen.findByText(copy)).toBeInTheDocument();
});

it("states what actually ended and leaves the result up until dismissed", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.secureAccount.mockResolvedValue({ ...RESULT, sessions_revoked: false, password_invalidated: false });
  const { onClose, onDone } = open(ALERT);
  await confirm();
  expect(await screen.findByText("2 API tokens revoked.")).toBeInTheDocument();
  expect(screen.getByText("1 passkey removed.")).toBeInTheDocument();
  expect(screen.getByText("Sessions were not ended.")).toBeInTheDocument();
  expect(screen.getByText("The password was not changed.")).toBeInTheDocument();
  expect(onDone).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(onDone).toHaveBeenCalledOnce();
  expect(onClose).toHaveBeenCalledOnce();
});

it("shows a refusal in its copy", async () => {
  mocks.stepUp.mockRejectedValue(new Error("erasure_pending"));
  const { onDone } = open(ALERT);
  await confirm();
  expect(await screen.findByRole("alert")).toHaveTextContent("This account is being erased, so this action can't run.");
  expect(onDone).not.toHaveBeenCalled();
});

it("stays open while step-up is being prepared, so a finished action keeps its result", async () => {
  let finish: (value: unknown) => void = () => {};
  mocks.stepUp.mockReturnValue(new Promise((resolve) => (finish = resolve)));
  const { onClose } = open(ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Secure account" }));
  const cancel = screen.getByRole("button", { name: "Cancel" });
  expect(cancel).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  await userEvent.keyboard("{Escape}");
  fireEvent.click(screen.getByRole("dialog").parentElement as HTMLElement);
  expect(onClose).not.toHaveBeenCalled();
  finish(RESULT);
  expect(await screen.findByText("2 API tokens revoked.")).toBeInTheDocument();
});

it("can be dismissed again once step-up is cancelled", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const { onClose } = open(ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Secure account" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled());
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledOnce();
});

function openWithTheRealPrompt() {
  mocks.realPrompt.on = true;
  mocks.stepUpOptions.mockResolvedValue({ challenge_id: "c" });
  mocks.stepUpComplete.mockResolvedValue("receipt-1");
  const onClose = vi.fn();
  render(
    <OperatorStepUpProvider>
      <SecureAccountDialog open userId={USER} alertId={ALERT} onClose={onClose} onDone={vi.fn()} />
    </OperatorStepUpProvider>,
  );
  return { onClose };
}

async function usePasskey() {
  await confirm();
  await userEvent.click(await screen.findByRole("button", { name: "Use passkey" }));
}

const cancelPrompt = () =>
  userEvent.click(
    within(screen.getByRole("dialog", { name: "Confirm it's you" })).getByRole("button", { name: "Cancel" }),
  );

it("a prompt cancelled once the action is sent still ends on what the action did", async () => {
  mocks.assertOperatorPasskey.mockResolvedValue({ id: "credential" });
  let answer: (value: unknown) => void = () => {};
  mocks.secureAccount.mockReturnValue(new Promise((resolve) => (answer = resolve)));
  const { onClose } = openWithTheRealPrompt();
  await usePasskey();
  await waitFor(() => expect(mocks.secureAccount).toHaveBeenCalledOnce());
  await cancelPrompt();
  expect(screen.getByRole("button", { name: "Secure account" })).toBeDisabled();
  await userEvent.keyboard("{Escape}");
  expect(onClose).not.toHaveBeenCalled();
  answer({ ...RESULT, notice: "failed" });
  expect(await screen.findByText("Account secured")).toBeInTheDocument();
  expect(screen.getByText(/could not be sent/i)).toBeInTheDocument();
  expect(mocks.secureAccount).toHaveBeenCalledOnce();
});

it("a refusal after the prompt was cancelled still reaches the form", async () => {
  mocks.assertOperatorPasskey.mockResolvedValue({ id: "credential" });
  let refuse: (reason: unknown) => void = () => {};
  mocks.secureAccount.mockReturnValue(new Promise((_resolve, reject) => (refuse = reject)));
  openWithTheRealPrompt();
  await usePasskey();
  await waitFor(() => expect(mocks.secureAccount).toHaveBeenCalledOnce());
  await cancelPrompt();
  refuse(new Error("erasure_pending"));
  expect(await screen.findByRole("alert")).toHaveTextContent("This account is being erased");
  expect(screen.getByRole("button", { name: "Secure account" })).toBeEnabled();
});

it("a prompt cancelled over a hung authenticator sends nothing, even if it answers later", async () => {
  let assertion: (value: unknown) => void = () => {};
  mocks.assertOperatorPasskey.mockReturnValue(new Promise((resolve) => (assertion = resolve)));
  openWithTheRealPrompt();
  await usePasskey();
  await cancelPrompt();
  await waitFor(() => expect(screen.getByRole("button", { name: "Secure account" })).toBeEnabled());
  assertion({ id: "credential" });
  await waitFor(() => expect(mocks.stepUpComplete).toHaveBeenCalledOnce());
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(mocks.secureAccount).not.toHaveBeenCalled();
});

it("an abandoned authenticator answering late leaves the newer prompt working", async () => {
  let assertion: (value: unknown) => void = () => {};
  mocks.assertOperatorPasskey.mockReturnValueOnce(new Promise((resolve) => (assertion = resolve)));
  openWithTheRealPrompt();
  await usePasskey();
  await cancelPrompt();
  await waitFor(() => expect(screen.getByRole("button", { name: "Secure account" })).toBeEnabled());
  await confirm();
  const usePasskeyAgain = await screen.findByRole("button", { name: "Use passkey" });
  expect(usePasskeyAgain).toBeEnabled();
  assertion({ id: "credential" });
  await waitFor(() => expect(mocks.stepUpComplete).toHaveBeenCalledOnce());
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(mocks.secureAccount).not.toHaveBeenCalled();
  mocks.assertOperatorPasskey.mockResolvedValue({ id: "credential" });
  mocks.secureAccount.mockResolvedValue(RESULT);
  await userEvent.click(screen.getByRole("button", { name: "Use passkey" }));
  expect(await screen.findByText("Account secured")).toBeInTheDocument();
  expect(mocks.secureAccount).toHaveBeenCalledOnce();
});
