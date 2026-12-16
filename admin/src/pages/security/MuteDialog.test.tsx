import "@testing-library/jest-dom/vitest";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "@/lib/api";
import type { SecopsAlertOut, SecopsRuleOut } from "@/lib/secopsTypes";
import { formatLocal } from "@/lib/secopsLabels";
import { MuteDialog } from "./MuteDialog";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const ACCOUNT = "00000000-0000-4000-8000-000000000091";
const HASH = "ab".repeat(32);
const mocks = vi.hoisted(() => ({
  stepUp: vi.fn(),
  alerts: vi.fn(),
  createMute: vi.fn(),
  toast: vi.fn(),
  isSuper: vi.fn(),
}));
vi.mock("@/lib/secopsApi", () => ({ secopsApi: { alerts: mocks.alerts, createMute: mocks.createMute } }));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));
vi.mock("@/components/Toast", () => ({ toast: mocks.toast }));
vi.mock("@/providers/AuthProvider", () => ({ useRoleAtLeast: mocks.isSuper }));

const TIME = "2026-11-05T14:03:22Z";
const RULE: SecopsRuleOut = {
  id: "ato.credential_stuffing",
  title: "Credential stuffing",
  category: "ato",
  severity: "medium",
  mode: "live",
  shape: "threshold",
  window_seconds: 900,
  threshold: 10,
  attack_id: "T1110.004",
  attack_url: "https://attack.mitre.org/techniques/T1110/004/",
  unmutable: false,
  entity_unmutable: false,
  reported_off: false,
  fires_30d: 2,
  last_failure_at: null,
  description: "",
  runbook: "",
  mutes: [],
};
function alert(id: string, entity: Partial<SecopsAlertOut>): SecopsAlertOut {
  return {
    id,
    rule_id: RULE.id,
    title: RULE.title,
    category: "ato",
    severity: "medium",
    mode: "live",
    state: "open",
    entity_type: "account",
    entity_key: ACCOUNT,
    entity_label: "Account 00000000",
    occurrences: 1,
    first_seen_at: TIME,
    last_seen_at: TIME,
    assignee_admin_id: null,
    disposition: null,
    breach_assessment: null,
    breach_aware_at: null,
    breach_deadline_at: null,
    notify_state: "none",
    notified_at: null,
    external_ref: null,
    attack_id: "T1110.004",
    ...entity,
  };
}

beforeEach(() => {
  mocks.isSuper.mockReturnValue(true);
  mocks.alerts.mockResolvedValue({ items: [], next_offset: null });
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.createMute.mockResolvedValue({ expires_at: "2026-11-12T14:03:22Z" });
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function open(rule: SecopsRuleOut = RULE) {
  const onClose = vi.fn();
  const onDone = vi.fn();
  const view = render(<MuteDialog open rule={rule} onClose={onClose} onDone={onDone} />);
  return { onClose, onDone, view };
}

const submit = () => screen.getByRole("button", { name: "Mute" });
const days = () => screen.getByLabelText(/^Days/);

async function setDays(value: string) {
  await userEvent.clear(days());
  await userEvent.type(days(), value);
}

it("an unmutable rule gets no form at all", () => {
  const { view } = open({ ...RULE, unmutable: true, entity_unmutable: true });
  expect(view.container).toBeEmptyDOMElement();
  expect(mocks.alerts).not.toHaveBeenCalled();
});

it("is super-admin only", () => {
  mocks.isSuper.mockReturnValue(false);
  const { view } = open();
  expect(mocks.isSuper).toHaveBeenCalledWith("super_admin");
  expect(view.container).toBeEmptyDOMElement();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("renders nothing while closed", () => {
  const { container } = render(<MuteDialog open={false} rule={RULE} onClose={vi.fn()} onDone={vi.fn()} />);
  expect(container).toBeEmptyDOMElement();
  expect(mocks.alerts).not.toHaveBeenCalled();
});

it("holds days to whole numbers from 1 to 30", async () => {
  open();
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "noisy_rule");
  for (const refused of ["0", "31", "1.5", "-1", ""]) {
    await userEvent.clear(days());
    if (refused) await userEvent.type(days(), refused);
    expect(submit()).toBeDisabled();
  }
  for (const accepted of ["1", "30"]) {
    await setDays(accepted);
    expect(submit()).toBeEnabled();
  }
});

it("the reason is a closed list with no free text, and required", async () => {
  open();
  const options = within(screen.getByLabelText("Reason")).getAllByRole("option");
  expect(options.map((o) => (o as HTMLOptionElement).value)).toEqual([
    "",
    "known_test",
    "noisy_rule",
    "planned_maintenance",
    "false_positive_pattern",
  ]);
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(submit()).toBeDisabled();
});

it("mutes the whole rule through step-up, and the minted target is the mute id", async () => {
  const { onClose, onDone } = open();
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "planned_maintenance");
  await setDays("14");
  await userEvent.click(submit());
  const target = mocks.stepUp.mock.calls[0][1];
  expect(target).toMatch(UUID);
  expect(mocks.stepUp).toHaveBeenCalledWith("security_response", target, "mute this rule", expect.any(Function));
  expect(mocks.createMute).toHaveBeenCalledWith(
    { target, rule_id: RULE.id, entity_type: null, entity_key: null, days: 14, reason: "planned_maintenance" },
    "receipt-1",
  );
  await waitFor(() => expect(onDone).toHaveBeenCalledOnce());
  expect(onClose).toHaveBeenCalledOnce();
  expect(mocks.toast).toHaveBeenCalledWith(`Muted until 2026-11-12 14:03:22 UTC (${formatLocal("2026-11-12T14:03:22Z")}).`);
});

it("mutes one entity with its real key, from this rule's unresolved alerts", async () => {
  mocks.alerts.mockImplementation(async ({ state }: { state: string }) => ({
    items:
      state === "open"
        ? [
            alert("a1", { entity_type: "network", entity_key: HASH, entity_label: "net-abababab" }),
            alert("a2", { rule_id: "ato.other_rule", entity_label: "Another rule's entity" }),
          ]
        : [alert("a3", { state: "acknowledged" })],
    next_offset: null,
  }));
  open();
  const scope = screen.getByLabelText("What to mute");
  await within(scope).findByRole("option", { name: "net-abababab" });
  expect(await within(scope).findByRole("option", { name: "Account 00000000" })).toBeInTheDocument();
  expect(mocks.alerts).toHaveBeenCalledWith({ state: "open", category: "ato", limit: 200, offset: 0 });
  expect(mocks.alerts).toHaveBeenCalledWith({ state: "acknowledged", category: "ato", limit: 200, offset: 0 });
  expect(within(scope).queryByRole("option", { name: "Another rule's entity" })).not.toBeInTheDocument();
  await userEvent.selectOptions(scope, "net-abababab");
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "known_test");
  await userEvent.click(submit());
  expect(mocks.createMute.mock.calls[0][0]).toMatchObject({
    rule_id: RULE.id,
    entity_type: "network",
    entity_key: HASH,
    days: 7,
    reason: "known_test",
  });
});

it("hides a summary row, an erased key and a cleared key, which SecopsMuteRequest refuses", async () => {
  mocks.alerts.mockImplementation(async ({ state }: { state: string }) => ({
    items:
      state === "open"
        ? [
            alert("a1", { entity_type: "instance", entity_key: "summary", entity_label: "Summary" }),
            alert("a2", { entity_key: `erased:${"0".repeat(32)}`, entity_label: "Erased" }),
            alert("a3", { entity_type: "network", entity_key: "cleared", entity_label: "Cleared" }),
            alert("a4", { entity_label: "Live account" }),
          ]
        : [],
    next_offset: null,
  }));
  open();
  const scope = screen.getByLabelText("What to mute");
  await within(scope).findByRole("option", { name: "Live account" });
  expect(within(scope).getAllByRole("option").map((o) => o.textContent)).toEqual(["The whole rule", "Live account"]);
});

it("offers a sweep alert by its namespace, and sends the key SecopsMuteRequest takes", async () => {
  const sweep = { ...RULE, id: "exfil.key_sweep", category: "exfil" };
  const namespaces = ["family", "totp", "inbound_address", "other"];
  mocks.alerts.mockImplementation(async ({ state }: { state: string }) => ({
    items:
      state === "open"
        ? [
            ...namespaces.map((key) =>
              alert(`a-${key}`, {
                rule_id: sweep.id,
                entity_type: "instance",
                entity_key: key,
                entity_label: `Namespace ${key}`,
              }),
            ),
            alert("a-summary", { rule_id: sweep.id, entity_type: "instance", entity_key: "summary", entity_label: "Summary" }),
            alert("a-instance", { rule_id: sweep.id, entity_type: "instance", entity_key: "instance", entity_label: "Instance" }),
          ]
        : [],
    next_offset: null,
  }));
  open(sweep);
  const scope = screen.getByLabelText("What to mute");
  await within(scope).findByRole("option", { name: "Namespace other" });
  expect(within(scope).getAllByRole("option").map((o) => o.textContent)).toEqual([
    "The whole rule",
    ...namespaces.map((key) => `Namespace ${key}`),
  ]);

  await userEvent.selectOptions(scope, "a-totp");
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "noisy_rule");
  await userEvent.click(submit());

  await waitFor(() => expect(mocks.createMute).toHaveBeenCalledOnce());
  expect(mocks.createMute.mock.calls[0][0]).toMatchObject({
    rule_id: "exfil.key_sweep",
    entity_type: "instance",
    entity_key: "totp",
  });
});

it("follows next_offset, so a rule buried under louder rules keeps its entities", async () => {
  mocks.alerts.mockImplementation(async ({ state, offset }: { state: string; offset: number }) => {
    if (state !== "open") return { items: [], next_offset: null };
    return offset === 0
      ? { items: [alert("a1", { rule_id: "ato.other_rule", entity_label: "Louder" })], next_offset: 200 }
      : { items: [alert("a2", { entity_label: "Buried account" })], next_offset: null };
  });
  open();
  const scope = screen.getByLabelText("What to mute");
  expect(await within(scope).findByRole("option", { name: "Buried account" })).toBeInTheDocument();
  expect(mocks.alerts).toHaveBeenCalledWith({ state: "open", category: "ato", limit: 200, offset: 200 });
  expect(screen.queryByText(/Only some of this rule's alerts/)).not.toBeInTheDocument();
});

it("an alert seen on two pages is one choice", async () => {
  const twice = alert("a1", { entity_label: "Moved between pages" });
  mocks.alerts.mockImplementation(async ({ state, offset }: { state: string; offset: number }) => ({
    items: state === "open" ? [twice] : [],
    next_offset: state === "open" && offset === 0 ? 200 : null,
  }));
  open();
  const scope = screen.getByLabelText("What to mute");
  await within(scope).findByRole("option", { name: "Moved between pages" });
  await waitFor(() => expect(mocks.alerts).toHaveBeenCalledTimes(3));
  expect(within(scope).getAllByRole("option")).toHaveLength(2);
});

it("stops at its bound and says the list is cut short", async () => {
  mocks.alerts.mockImplementation(async ({ state, offset }: { state: string; offset: number }) => ({
    items: state === "open" && offset === 0 ? [alert("a1", { entity_label: "Listed account" })] : [],
    next_offset: state === "open" ? offset + 200 : null,
  }));
  open();
  expect(await screen.findByText(/Only some of this rule's alerts are listed/)).toBeInTheDocument();
  expect(mocks.alerts.mock.calls.filter(([params]) => params.state === "open")).toHaveLength(10);
  expect(within(screen.getByLabelText("What to mute")).getByRole("option", { name: "Listed account" })).toBeInTheDocument();
});

it("an unreadable alert list still lets the whole rule be muted, and says so", async () => {
  mocks.alerts.mockRejectedValue(new ApiError(503, "Request failed (503)", true));
  open();
  expect(await screen.findByText(/only the whole rule can be muted/)).toBeInTheDocument();
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "known_test");
  expect(submit()).toBeEnabled();
});

it("cancelling step-up changes nothing", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const { onClose, onDone } = open();
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "known_test");
  await userEvent.click(submit());
  await waitFor(() => expect(submit()).toBeEnabled());
  expect(mocks.createMute).not.toHaveBeenCalled();
  expect(onDone).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
});

it("a refusal shows its refusalMessage", async () => {
  mocks.stepUp.mockRejectedValue(new ApiError(409, "rule_unmutable", true));
  const { onDone } = open();
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "known_test");
  await userEvent.click(submit());
  expect(await screen.findByRole("alert")).toHaveTextContent("This rule can't be muted.");
  expect(onDone).not.toHaveBeenCalled();
});

it("a retry keeps its target, and an edit gets a new one", async () => {
  // The server answers a repeated id with the row it already has, so a retry after a lost
  // response is safe, and an edited form under the old id would silently keep the old terms.
  mocks.stepUp.mockRejectedValue(new ApiError(503, "Request failed (503)", true));
  open();
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "known_test");
  await userEvent.click(submit());
  await screen.findByRole("alert");
  await userEvent.click(submit());
  await waitFor(() => expect(mocks.stepUp).toHaveBeenCalledTimes(2));
  expect(mocks.stepUp.mock.calls[1][1]).toBe(mocks.stepUp.mock.calls[0][1]);
  await waitFor(() => expect(submit()).toBeEnabled());
  await setDays("3");
  await userEvent.click(submit());
  await waitFor(() => expect(mocks.stepUp).toHaveBeenCalledTimes(3));
  expect(mocks.stepUp.mock.calls[2][1]).not.toBe(mocks.stepUp.mock.calls[0][1]);
});

it("says what a mute does and leaves alone", () => {
  open();
  expect(screen.getByText(/New fires go to Suppressed/)).toBeInTheDocument();
  expect(screen.getByText(/Alerts already open stay open/)).toBeInTheDocument();
  expect(screen.queryByText(/raises its own alert/)).not.toBeInTheDocument();
});

it("warns that muting a high or critical rule is itself an alert", () => {
  open({ ...RULE, severity: "high" });
  expect(screen.getByText(/raises its own alert/)).toBeInTheDocument();
});
