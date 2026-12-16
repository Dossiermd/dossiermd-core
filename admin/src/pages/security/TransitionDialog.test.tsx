import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "@/lib/api";
import { formatLocal } from "@/lib/secopsLabels";
import type { SecopsAlertDetailOut } from "@/lib/secopsTypes";
import { TransitionDialog, type TransitionDialogProps } from "./TransitionDialog";

const ID = "00000000-0000-4000-8000-000000000041";
const AGENTS = [
  { id: "00000000-0000-4000-8000-000000000042", display_name: "Sam" },
  { id: "00000000-0000-4000-8000-000000000043", display_name: "Ana" },
];
const mocks = vi.hoisted(() => ({ stepUp: vi.fn(), transitionAlert: vi.fn(), assignees: vi.fn() }));
vi.mock("@/lib/secopsApi", () => ({
  secopsApi: { transitionAlert: mocks.transitionAlert, assignees: mocks.assignees },
}));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));

const ALERT: SecopsAlertDetailOut = {
  id: ID,
  rule_id: "ato.brute_force",
  title: "Brute force on one account",
  category: "ato",
  severity: "medium",
  mode: "live",
  state: "open",
  entity_type: "account",
  entity_key: "00000000-0000-4000-8000-000000000044",
  entity_label: "Account 00000000",
  occurrences: 3,
  first_seen_at: "2026-11-05T14:03:22Z",
  last_seen_at: "2026-11-05T14:03:22Z",
  assignee_admin_id: null,
  disposition: null,
  breach_assessment: null,
  breach_aware_at: null,
  breach_deadline_at: null,
  notify_state: "none",
  notified_at: null,
  external_ref: null,
  attack_id: "T1110.001",
  description: "Fires when",
  runbook: "Check",
  attack_url: "https://attack.mitre.org/techniques/T1110/001/",
  actions_taken: [],
  checks_performed: [],
  evidence: { observed: 10, threshold: 10, window_seconds: 900 },
  recent_events: [],
  resolved_at: null,
  resolved_by: null,
};
const HIGH = { ...ALERT, severity: "high" as const };
const CRITICAL_DATA = { ...ALERT, severity: "critical" as const, category: "exfil" as const };

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function open(props: Partial<TransitionDialogProps> = {}) {
  const onClose = vi.fn();
  const onDone = vi.fn();
  const onStale = vi.fn();
  mocks.assignees.mockResolvedValue(AGENTS);
  render(
    <TransitionDialog
      open
      alert={ALERT}
      action="resolve"
      agents={AGENTS}
      onClose={onClose}
      onDone={onDone}
      onStale={onStale}
      {...props}
    />,
  );
  return { onClose, onDone, onStale };
}

const close = () => screen.getByRole("button", { name: "Close alert" });
const assignTo = () => screen.findByLabelText("Assign to");
const assign = () => screen.getByRole("button", { name: "Assign" });
const optionNames = (select: HTMLElement) => within(select).getAllByRole("option").map((o) => o.textContent);

it("closing a high alert asks for step-up against the alert id", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.transitionAlert.mockResolvedValue(HIGH);
  const { onClose, onDone } = open({ alert: HIGH });
  expect(close()).toBeDisabled();
  await userEvent.selectOptions(screen.getByLabelText("Disposition"), "contained");
  await userEvent.click(close());
  expect(mocks.stepUp).toHaveBeenCalledWith("security_response", ID, "close this alert", expect.any(Function));
  expect(mocks.transitionAlert).toHaveBeenCalledWith(
    ID,
    {
      action: "resolve",
      actions_taken: [],
      checks_performed: [],
      external_ref: null,
      disposition: "contained",
      breach_assessment: null,
    },
    "receipt-1",
  );
  await waitFor(() => expect(onDone).toHaveBeenCalledOnce());
  expect(onClose).toHaveBeenCalledOnce();
});

it("closing a medium alert needs no step-up and no disposition", async () => {
  mocks.transitionAlert.mockResolvedValue(ALERT);
  open();
  await userEvent.click(close());
  expect(mocks.stepUp).not.toHaveBeenCalled();
  expect(mocks.transitionAlert).toHaveBeenCalledWith(ID, expect.objectContaining({ action: "resolve", disposition: null }));
  expect(mocks.transitionAlert.mock.calls[0]).toHaveLength(2);
});

it("cancelling step-up closes nothing", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const { onClose, onDone } = open({ alert: HIGH });
  await userEvent.selectOptions(screen.getByLabelText("Disposition"), "benign");
  await userEvent.click(close());
  await waitFor(() => expect(close()).toBeEnabled());
  expect(mocks.transitionAlert).not.toHaveBeenCalled();
  expect(onDone).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
});

const DEADLINE = { ...HIGH, state: "resolved" as const, breach_deadline_at: "2026-11-08T14:03:22Z" };

it("stays open while step-up is being prepared, so a close keeps its deadline", async () => {
  let finish: (value: unknown) => void = () => {};
  mocks.stepUp.mockReturnValue(new Promise((resolve) => (finish = resolve)));
  const { onClose, onDone } = open({ alert: HIGH });
  await userEvent.selectOptions(screen.getByLabelText("Disposition"), "benign");
  await userEvent.click(close());
  expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  await userEvent.keyboard("{Escape}");
  fireEvent.click(screen.getByRole("dialog").parentElement as HTMLElement);
  expect(onClose).not.toHaveBeenCalled();
  finish(DEADLINE);
  expect(await screen.findByText(/72-hour deadline ends at/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(onDone).toHaveBeenCalledOnce();
});

it("can be dismissed again once step-up is cancelled", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const { onClose } = open({ alert: HIGH });
  await userEvent.selectOptions(screen.getByLabelText("Disposition"), "benign");
  await userEvent.click(close());
  await waitFor(() => expect(screen.getByRole("button", { name: "Cancel" })).toBeEnabled());
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledOnce();
});

it.each([
  ["exfil", true],
  ["database", true],
  ["ato", false],
] as const)("a critical %s alert needs a breach assessment: %s", async (category, needed) => {
  open({ alert: { ...CRITICAL_DATA, category } });
  await userEvent.selectOptions(screen.getByLabelText("Disposition"), "contained");
  if (needed) expect(close()).toBeDisabled();
  else expect(close()).toBeEnabled();
  await userEvent.selectOptions(screen.getByLabelText("Breach assessment"), "not_a_breach");
  expect(close()).toBeEnabled();
});

it("suspected says the clock starts, then shows the server's deadline", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.transitionAlert.mockResolvedValue({
    ...CRITICAL_DATA,
    state: "resolved",
    breach_assessment: "suspected",
    breach_deadline_at: "2026-11-08T14:03:22Z",
  });
  const { onClose, onDone } = open({ alert: CRITICAL_DATA });
  await userEvent.selectOptions(screen.getByLabelText("Disposition"), "contained");
  await userEvent.selectOptions(screen.getByLabelText("Breach assessment"), "suspected");
  expect(screen.getByText(/starts the 72-hour countdown/)).toBeInTheDocument();
  await userEvent.click(close());
  expect(await screen.findByText(/2026-11-08 14:03:22 UTC/)).toBeInTheDocument();
  expect(onDone).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(onDone).toHaveBeenCalledOnce();
  expect(onClose).toHaveBeenCalledOnce();
});

it("a deadline already running shows before closing", async () => {
  open({
    alert: { ...CRITICAL_DATA, breach_assessment: "suspected", breach_deadline_at: "2026-11-08T14:03:22Z" },
  });
  await userEvent.selectOptions(screen.getByLabelText("Breach assessment"), "suspected");
  expect(screen.getByText(/2026-11-08 14:03:22 UTC/)).toBeInTheDocument();
});

it("a kept assessment stays chosen, so reclosing never drops it", () => {
  open({ alert: { ...CRITICAL_DATA, breach_assessment: "suspected" } });
  expect(screen.getByLabelText("Breach assessment")).toHaveValue("suspected");
});

it("has no free-text notes field", () => {
  open();
  expect(screen.queryByRole("textbox", { name: /note/i })).not.toBeInTheDocument();
  expect(document.querySelector("textarea")).toBeNull();
  expect(screen.getAllByRole("textbox")).toEqual([screen.getByLabelText("Ticket reference")]);
});

it("external_ref is strict", async () => {
  mocks.transitionAlert.mockResolvedValue(ALERT);
  open();
  const ref = screen.getByLabelText("Ticket reference");
  await userEvent.type(ref, "sec-12");
  expect(close()).toBeDisabled();
  expect(screen.getByText(/like SEC-1234/)).toBeInTheDocument();
  await userEvent.clear(ref);
  await userEvent.type(ref, "SEC-12");
  await userEvent.click(close());
  expect(mocks.transitionAlert).toHaveBeenCalledWith(ID, expect.objectContaining({ external_ref: "SEC-12" }));
});

it("closed choices carry the handover, keeping what was already recorded", async () => {
  mocks.transitionAlert.mockResolvedValue(ALERT);
  open({ alert: { ...ALERT, checks_performed: ["reviewed_audit"], external_ref: "SEC-9" } });
  await userEvent.click(screen.getByRole("checkbox", { name: "Reviewed sign-ins" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "Blocked a network" }));
  await userEvent.click(close());
  expect(mocks.transitionAlert).toHaveBeenCalledWith(
    ID,
    expect.objectContaining({
      checks_performed: ["reviewed_audit", "reviewed_signins"],
      actions_taken: ["blocked_network"],
      external_ref: "SEC-9",
    }),
  );
});

it("a recorded check or action can't be unticked, because the server keeps it", async () => {
  mocks.transitionAlert.mockResolvedValue(ALERT);
  open({ alert: { ...ALERT, checks_performed: ["reviewed_audit"], actions_taken: ["escalated"] } });
  for (const name of ["Reviewed the audit log", "Escalated"]) {
    const box = screen.getByRole("checkbox", { name });
    expect(box).toBeChecked();
    expect(box).toBeDisabled();
  }
  expect(screen.getByRole("checkbox", { name: "Reviewed sign-ins" })).toBeEnabled();
  expect(screen.getByText("Recorded checks and actions stay on this alert.")).toBeInTheDocument();
  await userEvent.click(close());
  expect(mocks.transitionAlert).toHaveBeenCalledWith(
    ID,
    expect.objectContaining({ checks_performed: ["reviewed_audit"], actions_taken: ["escalated"] }),
  );
});

it("a recorded ticket can be replaced but not blanked", async () => {
  mocks.transitionAlert.mockResolvedValue(ALERT);
  open({ alert: { ...ALERT, external_ref: "SEC-9" } });
  const ref = screen.getByLabelText("Ticket reference");
  expect(ref).toHaveValue("SEC-9");
  await userEvent.clear(ref);
  expect(close()).toBeDisabled();
  expect(screen.getByText(/can be replaced, not removed/)).toBeInTheDocument();
  await userEvent.type(ref, "SEC-10");
  await userEvent.click(close());
  expect(mocks.transitionAlert).toHaveBeenCalledWith(ID, expect.objectContaining({ external_ref: "SEC-10" }));
});

it("a stored assessment can change but offers no way back to none", async () => {
  mocks.transitionAlert.mockResolvedValue(ALERT);
  open({ alert: { ...ALERT, breach_assessment: "suspected" } });
  const select = screen.getByLabelText("Breach assessment");
  expect(within(select).queryByRole("option", { name: "None" })).not.toBeInTheDocument();
  await userEvent.selectOptions(select, "not_a_breach");
  await userEvent.click(close());
  expect(mocks.transitionAlert).toHaveBeenCalledWith(ID, expect.objectContaining({ breach_assessment: "not_a_breach" }));
});

it("an alert with nothing recorded still offers None", () => {
  open();
  expect(within(screen.getByLabelText("Breach assessment")).getByRole("option", { name: "None" })).toBeInTheDocument();
});

it.each([
  [403, "operator_step_up_required"],
  [409, "invalid_transition"],
  [422, "disposition_required"],
  [422, "breach_assessment_required"],
])("a %i %s means the alert moved, so it reloads the alert and stays open", async (status, code) => {
  mocks.transitionAlert.mockRejectedValue(new ApiError(status, code, true));
  const { onStale, onDone, onClose } = open();
  await userEvent.click(close());
  await screen.findByRole("alert");
  expect(onStale).toHaveBeenCalledOnce();
  expect(onDone).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
});

it("any other refusal reloads nothing", async () => {
  mocks.transitionAlert.mockRejectedValue(new ApiError(403, "own_alert_refused", true));
  const { onStale } = open();
  await userEvent.click(close());
  await screen.findByRole("alert");
  expect(onStale).not.toHaveBeenCalled();
});

it("once the reloaded state no longer allows the action, the submit is held", () => {
  open({ alert: { ...ALERT, state: "resolved" } });
  expect(close()).toBeDisabled();
});

it("assigning posts action=assign with the chosen operator", async () => {
  mocks.transitionAlert.mockResolvedValue(ALERT);
  const { onDone } = open({ action: "assign" });
  await userEvent.selectOptions(await assignTo(), "Ana");
  await userEvent.click(assign());
  expect(mocks.stepUp).not.toHaveBeenCalled();
  expect(mocks.transitionAlert).toHaveBeenCalledWith(ID, expect.objectContaining({ action: "assign", assignee_admin_id: AGENTS[1].id }));
  await waitFor(() => expect(onDone).toHaveBeenCalledOnce());
});

it("an assignee no longer on the list stays named, not silently swapped", async () => {
  open({ action: "assign", alert: { ...ALERT, assignee_admin_id: "00000000-0000-4000-8000-000000000049" } });
  expect(await assignTo()).toHaveDisplayValue("Current assignee");
});

it("offers only who the server accepts, and never everyone the name list knows", async () => {
  const support = { id: "00000000-0000-4000-8000-000000000045", display_name: "Support Pat" };
  open({ action: "assign", agents: [...AGENTS, support] });
  const select = await assignTo();
  expect(optionNames(select)).toEqual(["Unassigned", "Sam", "Ana"]);
});

it("a demoted assignee keeps their row and their name", async () => {
  const demoted = { id: "00000000-0000-4000-8000-000000000046", display_name: "Demoted Dee" };
  open({ action: "assign", agents: [...AGENTS, demoted], alert: { ...ALERT, assignee_admin_id: demoted.id } });
  const select = await assignTo();
  expect(select).toHaveDisplayValue("Demoted Dee");
  expect(optionNames(select)).toEqual(["Unassigned", "Demoted Dee", "Sam", "Ana"]);
});

it("never offers the operator an alert names, whom the server refuses to assign", async () => {
  const alert = { ...ALERT, entity_type: "operator" as const, entity_key: AGENTS[1].id };
  open({ action: "assign", alert });
  expect(optionNames(await assignTo())).toEqual(["Unassigned", "Sam"]);
});

it("only an operator alert drops anyone from the list", async () => {
  open({ action: "assign", alert: { ...ALERT, entity_key: AGENTS[1].id } });
  expect(optionNames(await assignTo())).toEqual(["Unassigned", "Sam", "Ana"]);
});

it("only the Assign form asks who can be assigned", async () => {
  mocks.transitionAlert.mockResolvedValue(ALERT);
  open();
  await userEvent.click(close());
  expect(mocks.assignees).not.toHaveBeenCalled();
});

it("holds the form until it knows who can be assigned", async () => {
  mocks.assignees.mockReturnValue(new Promise(() => {}));
  const onClose = vi.fn();
  render(<TransitionDialog open alert={ALERT} action="assign" agents={AGENTS} onClose={onClose} onDone={vi.fn()} onStale={vi.fn()} />);
  expect(screen.queryByLabelText("Assign to")).not.toBeInTheDocument();
  expect(assign()).toBeDisabled();
});

it("a failed list offers no stale names, and a retry brings the form back", async () => {
  mocks.assignees.mockRejectedValueOnce(new ApiError(503, "Request failed (503)", true));
  mocks.assignees.mockResolvedValue(AGENTS);
  render(<TransitionDialog open alert={ALERT} action="assign" agents={AGENTS} onClose={vi.fn()} onDone={vi.fn()} onStale={vi.fn()} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load who can be assigned.");
  expect(screen.queryByLabelText("Assign to")).not.toBeInTheDocument();
  expect(assign()).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  await userEvent.selectOptions(await assignTo(), "Ana");
  expect(assign()).toBeEnabled();
});

it("own_alert_refused shows its refusalMessage", async () => {
  mocks.transitionAlert.mockRejectedValue(new Error("own_alert_refused"));
  const { onDone } = open({ action: "assign" });
  await userEvent.selectOptions(await assignTo(), "Sam");
  await userEvent.click(assign());
  expect(await screen.findByRole("alert")).toHaveTextContent("This alert is about you, so another operator has to handle it.");
  expect(onDone).not.toHaveBeenCalled();
});

it("an operator who can't work alerts is refused in words, with the form still open to pick another", async () => {
  mocks.transitionAlert.mockRejectedValue(new ApiError(422, "invalid_assignee", true));
  const { onDone, onClose, onStale } = open({ action: "assign" });
  await userEvent.selectOptions(await assignTo(), "Sam");
  mocks.assignees.mockResolvedValue([AGENTS[1]]);
  await userEvent.click(assign());
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Only an active admin can work security alerts. Choose another operator.",
  );
  expect(onDone).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
  expect(onStale).not.toHaveBeenCalled();
  await waitFor(() => expect(optionNames(screen.getByLabelText("Assign to"))).toEqual(["Unassigned", "Ana"]));
  expect(screen.getByLabelText("Assign to")).toHaveDisplayValue("Unassigned");
  mocks.transitionAlert.mockResolvedValue(ALERT);
  await userEvent.selectOptions(screen.getByLabelText("Assign to"), "Ana");
  await userEvent.click(assign());
  expect(mocks.transitionAlert).toHaveBeenLastCalledWith(
    ID,
    expect.objectContaining({ action: "assign", assignee_admin_id: AGENTS[1].id }),
  );
  await waitFor(() => expect(onDone).toHaveBeenCalledOnce());
});

it("only the assign action names an assignee, so a demoted assignee can't block a close", async () => {
  mocks.transitionAlert.mockResolvedValue(ALERT);
  open({ alert: { ...ALERT, assignee_admin_id: AGENTS[0].id } });
  await userEvent.click(close());
  expect(mocks.transitionAlert.mock.calls[0][1]).not.toHaveProperty("assignee_admin_id");
});

it("acknowledging posts its action", async () => {
  mocks.transitionAlert.mockResolvedValue(ALERT);
  open({ action: "acknowledge" });
  await userEvent.click(screen.getByRole("button", { name: "Acknowledge" }));
  expect(mocks.transitionAlert).toHaveBeenLastCalledWith(ID, expect.objectContaining({ action: "acknowledge" }));
});

const RESOLVED = { ...ALERT, state: "resolved" as const };
const reopen = () => screen.getByRole("button", { name: "Reopen" });

it.each(["account", "token", "network", "coarse"] as const)(
  "reopening a resolved %s alert carries a receipt against the alert id",
  async (entity_type) => {
    mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
    mocks.transitionAlert.mockResolvedValue(ALERT);
    const { onClose, onDone } = open({ action: "reopen", alert: { ...RESOLVED, entity_type } });
    await userEvent.click(reopen());
    expect(mocks.stepUp).toHaveBeenCalledWith("security_response", ID, "reopen this alert", expect.any(Function));
    expect(mocks.transitionAlert).toHaveBeenCalledWith(ID, { action: "reopen" }, "receipt-1");
    await waitFor(() => expect(onDone).toHaveBeenCalledOnce());
    expect(onClose).toHaveBeenCalledOnce();
  },
);

it("the server asks for the receipt by type, so an erased account still needs one", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.transitionAlert.mockResolvedValue(ALERT);
  open({ action: "reopen", alert: { ...RESOLVED, entity_key: "erased:00000000000000000000000000000000" } });
  await userEvent.click(reopen());
  expect(mocks.transitionAlert).toHaveBeenCalledWith(ID, { action: "reopen" }, "receipt-1");
});

it.each(["subject", "family", "operator", "instance"] as const)(
  "reopening a %s alert has no panel to reach, so even a high one needs no step-up",
  async (entity_type) => {
    mocks.transitionAlert.mockResolvedValue(ALERT);
    open({ action: "reopen", alert: { ...RESOLVED, severity: "high", entity_type } });
    await userEvent.click(reopen());
    expect(mocks.stepUp).not.toHaveBeenCalled();
    expect(mocks.transitionAlert.mock.calls).toEqual([[ID, { action: "reopen" }]]);
  },
);

it("cancelling step-up reopens nothing", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const { onClose, onDone, onStale } = open({ action: "reopen", alert: RESOLVED });
  await userEvent.click(reopen());
  await waitFor(() => expect(reopen()).toBeEnabled());
  expect(mocks.transitionAlert).not.toHaveBeenCalled();
  expect(onDone).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
  expect(onStale).not.toHaveBeenCalled();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

// The legal deadline is shown UTC first and local second, as `Stamp` does.
it("the deadline after closing shows UTC, then local time", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.transitionAlert.mockResolvedValue(DEADLINE);
  open({ alert: HIGH });
  await userEvent.selectOptions(screen.getByLabelText("Disposition"), "contained");
  await userEvent.click(close());
  const dialog = await screen.findByRole("dialog", { name: "Alert closed" });
  expect(dialog).toHaveTextContent(
    `The 72-hour deadline ends at 2026-11-08 14:03:22 UTC (${formatLocal("2026-11-08T14:03:22Z")}).`,
  );
});

it("a running deadline shows UTC, then local time, before closing", async () => {
  open({
    alert: { ...CRITICAL_DATA, breach_assessment: "suspected", breach_deadline_at: "2026-11-08T14:03:22Z" },
  });
  expect(screen.getByRole("dialog")).toHaveTextContent(
    `The 72-hour deadline ends at 2026-11-08 14:03:22 UTC (${formatLocal("2026-11-08T14:03:22Z")}).`,
  );
});

// The step-up prompt takes focus and gives it back to a disabled button, so
// focus lands on body. The form must take it back and keep answering its keys.
function dropFocus() {
  const elsewhere = document.createElement("button");
  document.body.append(elsewhere);
  elsewhere.focus();
  elsewhere.remove();
}

it("after a step-up cancel the form has focus and Escape still dismisses it", async () => {
  mocks.stepUp.mockImplementation(async () => {
    dropFocus();
    return undefined;
  });
  const { onClose } = open({ alert: HIGH });
  await userEvent.selectOptions(screen.getByLabelText("Disposition"), "benign");
  await userEvent.click(close());
  await waitFor(() => expect(close()).toBeEnabled());
  expect(screen.getByRole("dialog", { name: "Close alert" })).toContainElement(document.activeElement as HTMLElement);
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledOnce();
});

it("after a refusal the form has focus and Tab stays inside it", async () => {
  mocks.transitionAlert.mockImplementation(async () => {
    dropFocus();
    throw new ApiError(403, "own_alert_refused", true);
  });
  render(<button>Behind</button>);
  open();
  await userEvent.click(close());
  await screen.findByRole("alert");
  const dialog = screen.getByRole("dialog", { name: "Close alert" });
  expect(dialog).toContainElement(document.activeElement as HTMLElement);
  for (let i = 0; i < 12; i += 1) {
    await userEvent.tab();
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
  }
});
