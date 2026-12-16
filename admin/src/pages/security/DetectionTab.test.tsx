import "@testing-library/jest-dom/vitest";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "@/lib/api";
import type { SecopsMuteOut, SecopsRuleOut, SecopsSensorListOut } from "@/lib/secopsTypes";
import { DetectionTab } from "./DetectionTab";

const mocks = vi.hoisted(() => ({
  stepUp: vi.fn(),
  rules: vi.fn(),
  sensors: vi.fn(),
  alerts: vi.fn(),
  createMute: vi.fn(),
  endMute: vi.fn(),
  toast: vi.fn(),
  isSuper: vi.fn(),
}));
vi.mock("@/lib/secopsApi", () => ({ secopsApi: mocks }));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));
vi.mock("@/components/Toast", () => ({ toast: mocks.toast }));
vi.mock("@/providers/AuthProvider", () => ({ useRoleAtLeast: mocks.isSuper }));

const MUTE_ID = "00000000-0000-4000-8000-0000000000a1";
const WHOLE_RULE_END = "End mute on Credential stuffing: Whole rule";
const TIME = "2026-11-05T14:03:22Z";
const MUTE: SecopsMuteOut = {
  id: MUTE_ID,
  rule_id: "ato.credential_stuffing",
  entity_type: null,
  entity_key: null,
  reason: "noisy_rule",
  created_at: TIME,
  expires_at: "2026-11-12T14:03:22Z",
  enforced: true,
};
const RULE: SecopsRuleOut = {
  id: "ato.credential_stuffing",
  title: "Credential stuffing",
  category: "ato",
  severity: "high",
  mode: "live",
  shape: "threshold",
  window_seconds: 900,
  threshold: 10,
  attack_id: "T1110.004",
  attack_url: "https://attack.mitre.org/techniques/T1110/004/",
  unmutable: false,
  entity_unmutable: false,
  reported_off: false,
  fires_30d: 12,
  last_failure_at: null,
  description: "",
  runbook: "",
  mutes: [],
};
const SENSORS: SecopsSensorListOut = {
  items: [
    { id: "http", label: "HTTP sensor", state: "live", since: null, cannot_see: "Requests that never reach the app" },
    { id: "feeds", label: "Threat feeds", state: "stale", since: TIME, cannot_see: "Networks on no list" },
  ],
  feeds: [
    { id: "feodo", enabled: true, fetched_at: TIME, count: 512, licence: "abuse.ch states commercial use is allowed" },
    { id: "tor", enabled: false, fetched_at: null, count: 0, licence: "Public list, terms unverified" },
  ],
};

beforeEach(() => {
  mocks.isSuper.mockReturnValue(false);
  mocks.sensors.mockResolvedValue(SENSORS);
  mocks.alerts.mockResolvedValue({ items: [], next_offset: null });
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.endMute.mockResolvedValue(true);
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

async function show(rules: SecopsRuleOut[] = [RULE]) {
  mocks.rules.mockResolvedValue({ items: rules, attack_version: "v16" });
  render(<DetectionTab />);
  return (await screen.findByText(rules[0].title)).closest("tr") as HTMLElement;
}

it("lists each rule with mode, threshold, ATT&CK and 30-day fires as a lower bound", async () => {
  const row = await show();
  expect(within(row).getByText("High")).toBeInTheDocument();
  expect(within(row).getByText("Live")).toBeInTheDocument();
  expect(within(row).getByText("10 in 15 min")).toBeInTheDocument();
  const link = within(row).getByRole("link", { name: "T1110.004" });
  expect(link).toHaveAttribute("href", RULE.attack_url);
  expect(link).toHaveAttribute("rel", "noreferrer");
  expect(within(row).getByText("At least 12")).toBeInTheDocument();
  expect(within(row).getByText("Not muted")).toBeInTheDocument();
  expect(screen.getByText(/ATT&CK v16/)).toBeInTheDocument();
});

it("a shadow rule and a custom rule read as what they are", async () => {
  const row = await show([{ ...RULE, mode: "shadow", shape: "custom", threshold: 20, window_seconds: 86400 }]);
  expect(within(row).getByText("Shadow")).toBeInTheDocument();
  expect(within(row).getByText("Custom: 20 in 24 h")).toBeInTheDocument();
});

it("labels a rule reported off", async () => {
  const row = await show([{ ...RULE, reported_off: true }]);
  expect(within(row).getByText(/Reported off/)).toBeInTheDocument();
});

it("shows when a rule last failed", async () => {
  const row = await show([{ ...RULE, last_failure_at: TIME }]);
  expect(within(row).getByText(/Last failed/)).toBeInTheDocument();
  expect(within(row).getByText("2026-11-05 14:03:22 UTC")).toBeInTheDocument();
});

it("shows mute state, with the entity's short label and never its full key", async () => {
  const key = "ab".repeat(32);
  const row = await show([
    { ...RULE, mutes: [MUTE, { ...MUTE, id: "m2", entity_type: "network", entity_key: key }] },
  ]);
  expect(within(row).getByText(/Whole rule/)).toBeInTheDocument();
  expect(within(row).getByText(/One network net-abababab/)).toBeInTheDocument();
  expect(within(row).getAllByText(/A noisy rule/)).toHaveLength(2);
  expect(within(row).getAllByText("2026-11-12 14:03:22 UTC")).toHaveLength(2);
  expect(row.outerHTML).not.toContain(key);
});

it("labels each kind of entity mute by its short key", async () => {
  const uuid = "12345678-0000-4000-8000-0000000000a2";
  const row = await show([
    {
      ...RULE,
      mutes: [
        { ...MUTE, id: "m2", entity_type: "account", entity_key: uuid },
        { ...MUTE, id: "m3", entity_type: "coarse", entity_key: "cd".repeat(32) },
        { ...MUTE, id: "m4", entity_type: "token", entity_key: "ef".repeat(32) },
        { ...MUTE, id: "m5", entity_type: "instance", entity_key: "instance" },
      ],
    },
  ]);
  expect(within(row).getByText(/One account 12345678/)).toBeInTheDocument();
  expect(within(row).getByText(/One wider network net-cdcdcdcd/)).toBeInTheDocument();
  expect(within(row).getByText(/One API token efefefef/)).toBeInTheDocument();
  expect(within(row).getByText(/^This instance:/)).toBeInTheDocument();
});

it("two entity mutes on one rule can be told apart, and ending one ends that one", async () => {
  mocks.isSuper.mockReturnValue(true);
  const first = { ...MUTE, id: "m1", entity_type: "network" as const, entity_key: "ab".repeat(32) };
  const second = { ...MUTE, id: "m2", entity_type: "network" as const, entity_key: "cd".repeat(32) };
  const row = await show([{ ...RULE, mutes: [first, second] }]);
  expect(within(row).getByText(/net-abababab/)).toBeInTheDocument();
  expect(within(row).getByText(/net-cdcdcdcd/)).toBeInTheDocument();
  within(row).getByRole("button", { name: "End mute on Credential stuffing: One network net-abababab" });
  await userEvent.click(
    within(row).getByRole("button", { name: "End mute on Credential stuffing: One network net-cdcdcdcd" }),
  );
  expect(mocks.stepUp).toHaveBeenCalledWith(
    "security_response",
    "m2",
    "end the mute on Credential stuffing: One network net-cdcdcdcd",
    expect.any(Function),
  );
  expect(mocks.endMute).toHaveBeenCalledWith("m2", "receipt-1");
});

it("labels a mute that is no longer enforced", async () => {
  const row = await show([{ ...RULE, mutes: [{ ...MUTE, enforced: false }] }]);
  expect(within(row).getByText("Not enforced")).toBeInTheDocument();
  expect(screen.getByText(/silences nothing/)).toBeInTheDocument();
});

it("lists threat feeds with their licence", async () => {
  await show();
  const table = (await screen.findByRole("table", { name: "Threat feeds" })) as HTMLElement;
  const feodo = within(table).getByText("Feodo Tracker").closest("tr") as HTMLElement;
  expect(within(feodo).getByText("On")).toBeInTheDocument();
  expect(within(feodo).getByText("512")).toBeInTheDocument();
  expect(within(feodo).getByText("abuse.ch states commercial use is allowed")).toBeInTheDocument();
  const tor = within(table).getByText("Tor exit list").closest("tr") as HTMLElement;
  expect(within(tor).getByText("Off")).toBeInTheDocument();
  expect(within(tor).getByText("Never")).toBeInTheDocument();
  expect(within(tor).getByText("Public list, terms unverified")).toBeInTheDocument();
});

it("lists sensors with the server's state and what each cannot see", async () => {
  await show();
  const table = (await screen.findByRole("table", { name: "Sensors" })) as HTMLElement;
  const http = within(table).getByText("HTTP sensor").closest("tr") as HTMLElement;
  expect(within(http).getByText("Live")).toBeInTheDocument();
  expect(within(http).getByText("Requests that never reach the app")).toBeInTheDocument();
  const feeds = within(table).getByText("Threat feeds").closest("tr") as HTMLElement;
  expect(within(feeds).getByText("Stale")).toBeInTheDocument();
  expect(within(feeds).getByText("2026-11-05 14:03:22 UTC")).toBeInTheDocument();
  expect(within(feeds).getByText("Networks on no list")).toBeInTheDocument();
});

it("a super_admin ends an active mute with step-up on the mute id, then reloads", async () => {
  mocks.isSuper.mockReturnValue(true);
  const row = await show([{ ...RULE, mutes: [MUTE] }]);
  expect(mocks.isSuper).toHaveBeenCalledWith("super_admin");
  mocks.rules.mockResolvedValue({ items: [RULE], attack_version: "v16" });
  await userEvent.click(within(row).getByRole("button", { name: WHOLE_RULE_END }));
  expect(mocks.stepUp).toHaveBeenCalledWith(
    "security_response",
    MUTE_ID,
    "end the mute on Credential stuffing: Whole rule",
    expect.any(Function),
  );
  expect(mocks.endMute).toHaveBeenCalledWith(MUTE_ID, "receipt-1");
  await waitFor(() => expect(mocks.rules).toHaveBeenCalledTimes(2));
  expect(mocks.toast).toHaveBeenCalledWith("Mute ended.");
  expect(await screen.findByText("Not muted")).toBeInTheDocument();
});

it("cancelling that step-up ends nothing", async () => {
  mocks.isSuper.mockReturnValue(true);
  mocks.stepUp.mockResolvedValue(undefined);
  const row = await show([{ ...RULE, mutes: [MUTE] }]);
  const end = within(row).getByRole("button", { name: WHOLE_RULE_END });
  await userEvent.click(end);
  await waitFor(() => expect(end).toBeEnabled());
  expect(mocks.endMute).not.toHaveBeenCalled();
  expect(mocks.toast).not.toHaveBeenCalled();
  expect(mocks.rules).toHaveBeenCalledOnce();
});

it("a refused end shows its refusalMessage, and a mute already gone reloads", async () => {
  mocks.isSuper.mockReturnValue(true);
  mocks.stepUp.mockRejectedValue(new ApiError(404, "mute_not_found", true));
  const row = await show([{ ...RULE, mutes: [MUTE] }]);
  await userEvent.click(within(row).getByRole("button", { name: WHOLE_RULE_END }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That mute no longer exists.");
  await waitFor(() => expect(mocks.rules).toHaveBeenCalledTimes(2));
});

it("other roles see mute state with no end or mute control", async () => {
  const row = await show([{ ...RULE, mutes: [MUTE] }]);
  expect(within(row).getByText(/Whole rule/)).toBeInTheDocument();
  expect(within(row).queryByRole("button")).not.toBeInTheDocument();
});

it("an unmutable rule has no mute control, even for a super_admin", async () => {
  mocks.isSuper.mockReturnValue(true);
  const row = await show([{ ...RULE, unmutable: true, entity_unmutable: true }]);
  expect(within(row).getByText("Can't be muted")).toBeInTheDocument();
  expect(within(row).queryByRole("button")).not.toBeInTheDocument();
});

it("a super_admin mutes a rule through the dialog, and the list reloads", async () => {
  mocks.isSuper.mockReturnValue(true);
  mocks.createMute.mockResolvedValue({ expires_at: TIME });
  const row = await show();
  await userEvent.click(within(row).getByRole("button", { name: "Mute Credential stuffing" }));
  const dialog = await screen.findByRole("dialog", { name: "Mute Credential stuffing" });
  await userEvent.selectOptions(within(dialog).getByLabelText("Reason"), "known_test");
  await userEvent.click(within(dialog).getByRole("button", { name: "Mute" }));
  await waitFor(() => expect(mocks.rules).toHaveBeenCalledTimes(2));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("each section fails alone, with a Retry", async () => {
  mocks.rules.mockRejectedValue(new ApiError(503, "Request failed (503)", true));
  render(<DetectionTab />);
  expect(await screen.findByText("Couldn't load the rules.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  expect(await screen.findByRole("table", { name: "Sensors" })).toBeInTheDocument();
});
