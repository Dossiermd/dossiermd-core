import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { ApiError } from "@/lib/api";
import type { SecopsAlertDetailOut, SecopsEntityOut } from "@/lib/secopsTypes";
import { AlertDrawer } from "./AlertDrawer";

const ID = "00000000-0000-4000-8000-000000000071";
const USER = "00000000-0000-4000-8000-000000000072";
const AGENT = { id: "00000000-0000-4000-8000-000000000073", display_name: "Sam" };
const mocks = vi.hoisted(() => ({
  stepUp: vi.fn(),
  alert: vi.fn(),
  entity: vi.fn(),
  transitionAlert: vi.fn(),
  secureAccount: vi.fn(),
  assignees: vi.fn(),
}));
vi.mock("@/lib/secopsApi", () => ({ secopsApi: mocks }));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));
vi.mock("@/components/Toast", () => ({ toast: vi.fn() }));

const TIME = "2026-11-05T14:03:22Z";
const ALERT: SecopsAlertDetailOut = {
  id: ID,
  rule_id: "ato.brute_force",
  title: "Brute force on one account",
  category: "ato",
  severity: "high",
  mode: "live",
  state: "open",
  entity_type: "account",
  entity_key: USER,
  entity_label: "Account 00000000",
  occurrences: 3,
  first_seen_at: TIME,
  last_seen_at: TIME,
  assignee_admin_id: AGENT.id,
  disposition: null,
  breach_assessment: null,
  breach_aware_at: null,
  breach_deadline_at: null,
  notify_state: "sent",
  notified_at: TIME,
  external_ref: "SEC-12",
  attack_id: "T1110.001",
  description: "Fires when ten sign-ins fail.",
  runbook: "Check the account's sign-ins.",
  attack_url: "https://attack.mitre.org/techniques/T1110/001/",
  actions_taken: ["contacted_user"],
  checks_performed: ["reviewed_signins"],
  evidence: { observed: 12, threshold: 10, window_seconds: 900 },
  recent_events: [],
  resolved_at: null,
  resolved_by: null,
};
const ENTITY: SecopsEntityOut = {
  entity_type: "account",
  entity_key: USER,
  label: "Account 00000000",
  account: {
    user_id: USER,
    email: null,
    is_active: true,
    totp_enabled: true,
    passkeys: [],
    tokens: [],
    devices: [],
    signins: [],
    credential_changes: [],
  },
  network: null,
  token_id: null,
  open_alerts: [],
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.useRealTimers();
});

function show(alert: SecopsAlertDetailOut) {
  mocks.alert.mockResolvedValue(alert);
  mocks.entity.mockResolvedValue(ENTITY);
  const onClose = vi.fn();
  const onChanged = vi.fn();
  render(
    <MemoryRouter>
      <AlertDrawer alertId={ID} agents={[AGENT]} onClose={onClose} onChanged={onChanged} />
    </MemoryRouter>,
  );
  return { onClose, onChanged };
}

const ready = () => screen.findByRole("dialog", { name: "Brute force on one account" });

const NETWORK_ALERT: SecopsAlertDetailOut = {
  ...ALERT,
  entity_type: "network",
  entity_key: "ab".repeat(32),
  entity_label: "Network abababab",
  recent_events: [
    {
      bucket: TIME,
      kind: "login.failed",
      category: "account",
      route_class: "auth",
      threat_tag: "feodo",
      attrs: { reason: "signature" },
      count: 12,
      first_seen_at: TIME,
      last_seen_at: TIME,
    },
  ],
};
const EVENTS_CAPTION = "Recent events behind this alert";

it("shows evidence, rule explanation, runbook and the ATT&CK link", async () => {
  show(NETWORK_ALERT);
  await ready();
  expect(await screen.findByText("12 observed against a threshold of 10, in 15 min.")).toBeInTheDocument();
  expect(screen.getByText("login.failed")).toBeInTheDocument();
  expect(screen.getByText("feodo")).toBeInTheDocument();
  expect(screen.getByText("reason=signature")).toBeInTheDocument();
  expect(screen.getByText("Fires when ten sign-ins fail.")).toBeInTheDocument();
  expect(screen.getByText("Check the account's sign-ins.")).toBeInTheDocument();
  const link = screen.getByRole("link", { name: "T1110.001" });
  expect(link).toHaveAttribute("href", ALERT.attack_url);
  expect(link).toHaveAttribute("rel", expect.stringContaining("noreferrer"));
  expect(screen.getByText("SEC-12")).toBeInTheDocument();
  expect(screen.getByText("Sam")).toBeInTheDocument();
  expect(screen.getByText("Reviewed sign-ins")).toBeInTheDocument();
  expect(screen.getByText("Contacted the person")).toBeInTheDocument();
});

it("an open account alert's empty events point to the account panel below", async () => {
  show(ALERT);
  await ready();
  const events = await screen.findByRole("table", { name: EVENTS_CAPTION });
  // The pointer waits for the entity read, which can land after the table renders.
  await waitFor(() =>
    expect(events).toHaveTextContent(
      "Events naming one person are not listed on an alert. The account panel below shows their sign-ins and credential changes, and opening it is recorded.",
    ),
  );
  expect(await screen.findByRole("button", { name: "Secure this account" })).toBeInTheDocument();
});

it.each([
  ["a closed account", { state: "resolved" }],
  ["an operator", { entity_type: "operator", entity_key: USER, entity_label: "Operator 00000000" }],
  ["a subject", { entity_type: "subject", entity_key: "cd".repeat(32), entity_label: "Subject cdcdcdcd" }],
] as const)("%s alert's empty events point to no panel it does not show", async (_name, change) => {
  show({ ...ALERT, ...change });
  await ready();
  const events = await screen.findByRole("table", { name: EVENTS_CAPTION });
  expect(events).toHaveTextContent("Events naming one person are not listed on an alert.");
  expect(events).not.toHaveTextContent(/panel below/);
  expect(mocks.entity).not.toHaveBeenCalled();
});

const TOKEN_ALERT: SecopsAlertDetailOut = {
  ...ALERT,
  entity_type: "token",
  entity_key: "ef".repeat(32),
  entity_label: "Token efefefef",
};

it("an open token alert points to the panel once its owner's account loaded", async () => {
  show(TOKEN_ALERT);
  mocks.entity.mockResolvedValue({ ...ENTITY, entity_type: "token", entity_key: TOKEN_ALERT.entity_key });
  await ready();
  const events = await screen.findByRole("table", { name: EVENTS_CAPTION });
  await waitFor(() => expect(events).toHaveTextContent(/The account panel below shows their sign-ins/));
});

it("an open token alert whose owner is unknown points to no panel", async () => {
  show(TOKEN_ALERT);
  mocks.entity.mockResolvedValue({ ...ENTITY, entity_type: "token", entity_key: TOKEN_ALERT.entity_key, account: null });
  await ready();
  expect(await screen.findByText("Nothing more is known about this entity.")).toBeInTheDocument();
  const events = screen.getByRole("table", { name: EVENTS_CAPTION });
  expect(events).toHaveTextContent("Events naming one person are not listed on an alert.");
  expect(events).not.toHaveTextContent(/panel/);
});

it("an open account alert whose account read is refused points to no panel", async () => {
  mocks.alert.mockResolvedValue(ALERT);
  mocks.entity.mockRejectedValue(new ApiError(404, "account_not_found", true));
  render(
    <MemoryRouter>
      <AlertDrawer alertId={ID} agents={[]} onClose={vi.fn()} onChanged={vi.fn()} />
    </MemoryRouter>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("No matching account.");
  const events = screen.getByRole("table", { name: EVENTS_CAPTION });
  expect(events).toHaveTextContent("Events naming one person are not listed on an alert.");
  expect(events).not.toHaveTextContent(/panel/);
});

it("a network alert with no events says so plainly", async () => {
  show({ ...NETWORK_ALERT, recent_events: [] });
  await ready();
  expect(await screen.findByRole("table", { name: EVENTS_CAPTION })).toHaveTextContent("No recent events.");
});

it("loads the entity panel with its response actions", async () => {
  show(ALERT);
  await ready();
  expect(await screen.findByRole("button", { name: "Secure this account" })).toBeInTheDocument();
  expect(mocks.entity).toHaveBeenCalledWith("account", USER, ID);
});

it.each([
  ["uncertain", /may not have gone out/],
  ["undelivered", /Not delivered/],
  ["pending", /Waiting to send/],
] as const)("shows a %s notify state", async (notify_state, copy) => {
  show({ ...ALERT, notify_state });
  await ready();
  expect(await screen.findByText(copy)).toBeInTheDocument();
});

it("counts down to the server's deadline", async () => {
  vi.useFakeTimers({ now: new Date("2026-11-08T12:03:22Z"), toFake: ["Date", "setInterval", "clearInterval"] });
  show({ ...ALERT, breach_assessment: "suspected", breach_aware_at: TIME, breach_deadline_at: "2026-11-08T14:03:22Z" });
  await screen.findByText("2h 0m left");
  expect(screen.getByText("2026-11-08 14:03:22 UTC")).toBeInTheDocument();
  // Let the entity read land and its re-render's effects run, so the countdown's interval is
  // registered before the clock moves (CI once advanced first and the interval never fired).
  await waitFor(() => expect(mocks.entity).toHaveBeenCalled());
  await act(async () => {});
  await act(async () => {
    vi.advanceTimersByTime(121 * 60_000);
  });
  expect(await screen.findByText("Overdue by 0h 1m")).toBeInTheDocument();
});

it("no deadline, no countdown", async () => {
  show(ALERT);
  await ready();
  await screen.findByText("Evidence");
  expect(screen.queryByText(/left$/)).not.toBeInTheDocument();
});

it.each([
  ["erased:0123456789abcdef", "Erased"],
  ["cleared", "Cleared"],
])("a %s entity renders its label, not an error, and reads nothing", async (entity_key, entity_label) => {
  show({ ...ALERT, entity_key, entity_label });
  await ready();
  expect(await screen.findByText(entity_label)).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(mocks.entity).not.toHaveBeenCalled();
});

it.each([
  ["instance", "summary", "Summary"],
  ["operator", "00000000-0000-4000-8000-000000000079", "Operator 00000000"],
] as const)("a %s alert records no entity view", async (entity_type, entity_key, entity_label) => {
  show({ ...ALERT, entity_type, entity_key, entity_label });
  await ready();
  expect(await screen.findByText(entity_label)).toBeInTheDocument();
  expect(mocks.entity).not.toHaveBeenCalled();
});

it.each(["suppressed", "resolved"] as const)("a %s alert reads no entity and raises no refusal", async (state) => {
  show({ ...ALERT, state });
  await ready();
  expect(await screen.findByText(/while this alert is open or acknowledged/)).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(mocks.entity).not.toHaveBeenCalled();
});

it("an entity refused after the alert moved is a refusal, never a crash", async () => {
  mocks.alert.mockResolvedValue(ALERT);
  mocks.entity.mockRejectedValue(new ApiError(404, "entity_not_reachable", true));
  render(
    <MemoryRouter>
      <AlertDrawer alertId={ID} agents={[]} onClose={vi.fn()} onChanged={vi.fn()} />
    </MemoryRouter>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Open this from an open alert that names it, or look it up with a reason.",
  );
  expect(screen.getByText("Fires when ten sign-ins fail.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Secure this account" })).not.toBeInTheDocument();
});

it("a failed alert read shows its refusal and a retry", async () => {
  mocks.alert.mockRejectedValueOnce(new ApiError(404, "alert_not_found", true));
  mocks.alert.mockResolvedValue(ALERT);
  mocks.entity.mockResolvedValue(ENTITY);
  render(
    <MemoryRouter>
      <AlertDrawer alertId={ID} agents={[]} onClose={vi.fn()} onChanged={vi.fn()} />
    </MemoryRouter>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("That alert no longer exists.");
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("Fires when ten sign-ins fail.")).toBeInTheDocument();
});

it.each([
  ["open", ["Acknowledge", "Assign", "Close alert"], ["Reopen"]],
  ["acknowledged", ["Assign", "Close alert"], ["Acknowledge", "Reopen"]],
  ["suppressed", ["Assign", "Close alert"], ["Acknowledge", "Reopen"]],
  ["resolved", ["Reopen"], ["Acknowledge", "Assign", "Close alert"]],
] as const)("offers the transitions a %s alert allows", async (state, offered, absent) => {
  show({ ...ALERT, state });
  const drawer = await ready();
  await within(drawer).findByRole("button", { name: offered[0] });
  for (const name of offered) expect(within(drawer).getByRole("button", { name })).toBeInTheDocument();
  for (const name of absent) expect(within(drawer).queryByRole("button", { name })).not.toBeInTheDocument();
});

it("acknowledging keeps the one audited entity read", async () => {
  show({ ...ALERT, severity: "medium" });
  const drawer = await ready();
  await within(drawer).findByRole("button", { name: "Secure this account" });
  mocks.transitionAlert.mockResolvedValue(ALERT);
  mocks.alert.mockResolvedValue({ ...ALERT, severity: "medium", state: "acknowledged" });
  await userEvent.click(within(drawer).getByRole("button", { name: "Acknowledge" }));
  const dialog = await screen.findByRole("dialog", { name: "Acknowledge alert" });
  await userEvent.click(within(dialog).getByRole("button", { name: "Acknowledge" }));
  await waitFor(() => expect(within(drawer).queryByRole("button", { name: "Acknowledge" })).not.toBeInTheDocument());
  expect(mocks.entity).toHaveBeenCalledTimes(1);
  expect(within(drawer).getByRole("button", { name: "Secure this account" })).toBeInTheDocument();
});

it("a reopened alert reads its entity again", async () => {
  show({ ...ALERT, state: "resolved" });
  const drawer = await ready();
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.transitionAlert.mockResolvedValue(ALERT);
  mocks.alert.mockResolvedValue(ALERT);
  await userEvent.click(await within(drawer).findByRole("button", { name: "Reopen" }));
  const dialog = await screen.findByRole("dialog", { name: "Reopen alert" });
  await userEvent.click(within(dialog).getByRole("button", { name: "Reopen" }));
  expect(mocks.transitionAlert).toHaveBeenCalledWith(ID, { action: "reopen" }, "receipt-1");
  expect(await within(drawer).findByRole("button", { name: "Secure this account" })).toBeInTheDocument();
  expect(mocks.entity).toHaveBeenCalledOnce();
});

it("a severity that rose while the drawer was open takes the close to step-up", async () => {
  const { onChanged } = show({ ...ALERT, severity: "medium" });
  const drawer = await ready();
  mocks.transitionAlert.mockRejectedValueOnce(new ApiError(403, "operator_step_up_required", true));
  mocks.alert.mockResolvedValue(ALERT);
  await userEvent.click(await within(drawer).findByRole("button", { name: "Close alert" }));
  const dialog = await screen.findByRole("dialog", { name: "Close alert" });
  await userEvent.click(within(dialog).getByRole("button", { name: "Close alert" }));
  await waitFor(() => expect(mocks.alert).toHaveBeenCalledTimes(2));
  expect(onChanged).toHaveBeenCalledOnce();
  await within(dialog).findByRole("option", { name: "Choose a disposition" });
  await userEvent.selectOptions(within(dialog).getByLabelText("Disposition"), "contained");
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.transitionAlert.mockResolvedValue(ALERT);
  await userEvent.click(within(dialog).getByRole("button", { name: "Close alert" }));
  expect(mocks.stepUp).toHaveBeenCalledWith("security_response", ID, "close this alert", expect.any(Function));
  expect(mocks.transitionAlert).toHaveBeenLastCalledWith(ID, expect.objectContaining({ action: "resolve" }), "receipt-1");
});

it("losing a close to another operator refreshes the drawer's actions and the queue", async () => {
  const { onChanged } = show(ALERT);
  const drawer = await ready();
  mocks.stepUp.mockRejectedValue(new ApiError(409, "invalid_transition", true));
  mocks.alert.mockResolvedValue({ ...ALERT, state: "resolved" });
  await userEvent.click(await within(drawer).findByRole("button", { name: "Close alert" }));
  const dialog = await screen.findByRole("dialog", { name: "Close alert" });
  await userEvent.selectOptions(within(dialog).getByLabelText("Disposition"), "contained");
  await userEvent.click(within(dialog).getByRole("button", { name: "Close alert" }));
  expect(await within(dialog).findByRole("alert")).toHaveTextContent("This alert has changed.");
  await waitFor(() => expect(mocks.alert).toHaveBeenCalledTimes(2));
  expect(onChanged).toHaveBeenCalledOnce();
  expect(await within(drawer).findByRole("button", { name: "Reopen" })).toBeInTheDocument();
  expect(within(dialog).getByRole("button", { name: "Close alert" })).toBeDisabled();
});

it("the Assign form offers who the server accepts, while a demoted assignee stays named", async () => {
  mocks.assignees.mockResolvedValue([{ id: "00000000-0000-4000-8000-000000000074", display_name: "Ana" }]);
  show(ALERT);
  const drawer = await ready();
  expect(await within(drawer).findByText("Sam")).toBeInTheDocument();
  await userEvent.click(within(drawer).getByRole("button", { name: "Assign" }));
  const dialog = await screen.findByRole("dialog", { name: "Assign alert" });
  const select = await within(dialog).findByLabelText("Assign to");
  expect(select).toHaveDisplayValue("Sam");
  expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(["Unassigned", "Sam", "Ana"]);
});

it("a transition reloads the alert, tells the queue, and drops the entity once it closed", async () => {
  const { onChanged } = show({ ...ALERT, severity: "medium" });
  const drawer = await ready();
  await within(drawer).findByRole("button", { name: "Secure this account" });
  mocks.transitionAlert.mockResolvedValue(ALERT);
  mocks.alert.mockResolvedValue({ ...ALERT, severity: "medium", state: "resolved" });
  await userEvent.click(within(drawer).getByRole("button", { name: "Close alert" }));
  const dialog = await screen.findByRole("dialog", { name: "Close alert" });
  await userEvent.click(within(dialog).getByRole("button", { name: "Close alert" }));
  await waitFor(() => expect(onChanged).toHaveBeenCalledOnce());
  expect(mocks.alert).toHaveBeenCalledTimes(2);
  expect(await screen.findByText(/look it up with a reason/)).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(mocks.entity).toHaveBeenCalledOnce();
  expect(screen.queryByRole("button", { name: "Secure this account" })).not.toBeInTheDocument();
  expect(within(drawer).getByRole("button", { name: "Reopen" })).toBeInTheDocument();
});

it("an account gone since the alert fired is a refusal", async () => {
  mocks.alert.mockResolvedValue(ALERT);
  mocks.entity.mockRejectedValue(new ApiError(404, "account_not_found", true));
  render(
    <MemoryRouter>
      <AlertDrawer alertId={ID} agents={[]} onClose={vi.fn()} onChanged={vi.fn()} />
    </MemoryRouter>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("No matching account.");
});

it("a response action re-reads the entity once its result is dismissed, keeping the result on screen", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.secureAccount.mockResolvedValue({
    user_id: USER,
    sessions_revoked: true,
    tokens_revoked: 0,
    passkeys_removed: 0,
    password_invalidated: true,
    notice: "uncertain",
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
  });
  show(ALERT);
  const drawer = await ready();
  await userEvent.click(await within(drawer).findByRole("button", { name: "Secure this account" }));
  await userEvent.click(screen.getByRole("button", { name: "Secure account" }));
  expect(await screen.findByText(/can't tell whether/)).toBeInTheDocument();
  expect(mocks.entity).toHaveBeenCalledTimes(1);
  await userEvent.click(screen.getByRole("button", { name: "Done" }));
  await waitFor(() => expect(mocks.entity).toHaveBeenCalledTimes(2));
  expect(screen.queryByRole("dialog", { name: "Account secured" })).not.toBeInTheDocument();
});

it("says who closed a resolved alert", async () => {
  show({ ...ALERT, state: "resolved", resolved_at: TIME, resolved_by: "system", disposition: "no_action" });
  await ready();
  expect(await screen.findByText("Automatic closure")).toBeInTheDocument();
  expect(screen.getByText("No action needed")).toBeInTheDocument();
});

it.each([
  ["not_a_breach", "Not a breach"],
  ["suspected", "Suspected breach"],
  ["confirmed", "Confirmed breach"],
] as const)("a closed alert states its %s assessment", async (breach_assessment, label) => {
  show({ ...ALERT, state: "resolved", resolved_at: TIME, resolved_by: "operator", breach_assessment });
  await ready();
  expect(await screen.findByText(label)).toBeInTheDocument();
});

it("shows when awareness first began", async () => {
  show({ ...ALERT, breach_assessment: "not_a_breach", breach_aware_at: "2026-11-04T01:02:03Z" });
  await ready();
  expect(await screen.findByText("First aware")).toBeInTheDocument();
  expect(screen.getByText("2026-11-04 01:02:03 UTC")).toBeInTheDocument();
});

it("an alert with no assessment names none", async () => {
  show(ALERT);
  await ready();
  await screen.findByText("Evidence");
  expect(screen.queryByText("Breach assessment")).not.toBeInTheDocument();
  expect(screen.queryByText("First aware")).not.toBeInTheDocument();
});

it("a retired rule says so, with no empty link or section", async () => {
  show({ ...ALERT, description: "", runbook: "", attack_url: "", attack_id: "" });
  await ready();
  expect(await screen.findByText("This rule is no longer in the catalog.")).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "" })).not.toBeInTheDocument();
  expect(screen.queryByText(/MITRE ATT&CK/)).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Runbook" })).not.toBeInTheDocument();
});

it("a check and an action sharing a label stay apart, with no key collision", async () => {
  const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
  show({ ...ALERT, checks_performed: ["contacted_user"], actions_taken: ["contacted_user"] });
  await ready();
  const check = (await screen.findByText("Checks performed")).nextElementSibling as HTMLElement;
  const action = screen.getByText("Actions taken").nextElementSibling as HTMLElement;
  expect(within(check).getByText("Contacted the person")).toBeInTheDocument();
  expect(within(action).getByText("Contacted the person")).toBeInTheDocument();
  expect(errors).not.toHaveBeenCalledWith(expect.stringContaining("same key"), expect.anything(), expect.anything());
  errors.mockRestore();
});

it("a transport failure drops useLoad's Error prefix", async () => {
  mocks.alert.mockRejectedValue(new Error("Can't reach DossierMD. You may be offline."));
  render(
    <MemoryRouter>
      <AlertDrawer alertId={ID} agents={[]} onClose={vi.fn()} onChanged={vi.fn()} />
    </MemoryRouter>,
  );
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Can't reach DossierMD.");
  expect(alert).not.toHaveTextContent("Error:");
});
