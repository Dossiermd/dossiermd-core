import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import type { SecopsAlertOut } from "@/lib/secopsTypes";
import { AlertsTab } from "./AlertsTab";

const ID = "00000000-0000-4000-8000-000000000081";
const AGENT = { id: "00000000-0000-4000-8000-000000000082", display_name: "Sam" };
const mocks = vi.hoisted(() => ({
  stepUp: vi.fn(),
  alerts: vi.fn(),
  alert: vi.fn(),
  entity: vi.fn(),
  transitionAlert: vi.fn(),
  assignees: vi.fn(),
}));
vi.mock("@/lib/secopsApi", () => ({
  secopsApi: {
    alerts: mocks.alerts,
    alert: mocks.alert,
    entity: mocks.entity,
    transitionAlert: mocks.transitionAlert,
    assignees: mocks.assignees,
  },
}));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));
vi.mock("@/components/Toast", () => ({ toast: vi.fn() }));

const TIME = "2026-11-05T14:03:22Z";
const ALERT: SecopsAlertOut = {
  id: ID,
  rule_id: "ato.credential_stuffing",
  title: "Credential stuffing",
  category: "ato",
  severity: "high",
  mode: "live",
  state: "open",
  entity_type: "instance",
  entity_key: "summary",
  entity_label: "Summary",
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
  external_ref: null,
  attack_id: "T1110.004",
};
const DETAIL = {
  ...ALERT,
  description: "Fires when",
  runbook: "Check",
  attack_url: "https://attack.mitre.org/techniques/T1110/004/",
  actions_taken: [],
  checks_performed: [],
  evidence: { observed: 10, threshold: 10, window_seconds: 900 },
  recent_events: [],
  resolved_at: null,
  resolved_by: null,
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function show(items: SecopsAlertOut[] = [ALERT], next_offset: number | null = null) {
  mocks.alerts.mockImplementation(async ({ state }: { state?: string }) =>
    state === "acknowledged" ? { items: [], next_offset: null } : { items, next_offset },
  );
  mocks.assignees.mockResolvedValue([AGENT]);
  mocks.alert.mockResolvedValue(DETAIL);
  render(
    <MemoryRouter>
      <AlertsTab />
    </MemoryRouter>,
  );
}

it("starts on everything unresolved and shows severity, entity, assignee and last seen", async () => {
  show();
  const row = (await screen.findByText("Credential stuffing")).closest("tr") as HTMLElement;
  expect(screen.getByLabelText("State")).toHaveDisplayValue("Unresolved");
  expect(mocks.alerts).toHaveBeenCalledWith({ state: "open", limit: 50, offset: 0 });
  expect(mocks.alerts).toHaveBeenCalledWith({ state: "acknowledged", limit: 50, offset: 0 });
  expect(within(row).getByText("High")).toBeInTheDocument();
  expect(within(row).getByText("Summary")).toBeInTheDocument();
  expect(await within(row).findByText("Sam")).toBeInTheDocument();
  expect(within(row).getByText("2026-11-05 14:03:22 UTC")).toBeInTheDocument();
});

it("an acknowledged critical is on the first screen, even with nothing open", async () => {
  mocks.alerts.mockImplementation(async ({ state }: { state?: string }) => ({
    items: state === "acknowledged" ? [{ ...ALERT, severity: "critical", state }] : [],
    next_offset: null,
  }));
  mocks.assignees.mockResolvedValue([]);
  render(
    <MemoryRouter>
      <AlertsTab />
    </MemoryRouter>,
  );
  const row = (await screen.findByText("Credential stuffing")).closest("tr") as HTMLElement;
  expect(within(row).getByText("Critical")).toBeInTheDocument();
  expect(within(row).getByText("Acknowledged")).toBeInTheDocument();
  expect(screen.getByText("No open alerts match these filters.")).toBeInTheDocument();
});

it("the unresolved view pages each state on its own offsets", async () => {
  show([ALERT], 50);
  await userEvent.click(await screen.findByRole("button", { name: "Next page" }));
  await waitFor(() => expect(mocks.alerts).toHaveBeenLastCalledWith({ state: "open", limit: 50, offset: 50 }));
  expect(mocks.alerts).toHaveBeenCalledTimes(3);
});

it("a transition reloads both unresolved queues", async () => {
  show([{ ...ALERT, severity: "medium" }]);
  mocks.alert.mockResolvedValue({ ...DETAIL, severity: "medium" });
  mocks.transitionAlert.mockResolvedValue({ ...DETAIL, state: "acknowledged" });
  await userEvent.click(await screen.findByText("Credential stuffing"));
  const drawer = await screen.findByRole("dialog", { name: "Credential stuffing" });
  await userEvent.click(await within(drawer).findByRole("button", { name: "Acknowledge" }));
  const dialog = await screen.findByRole("dialog", { name: "Acknowledge alert" });
  await userEvent.click(within(dialog).getByRole("button", { name: "Acknowledge" }));
  await waitFor(() => expect(mocks.alerts).toHaveBeenCalledTimes(4));
});

it("filters by state, severity, category and assignee, with names from the assignees", async () => {
  show();
  await screen.findByRole("option", { name: "Sam" });
  await userEvent.selectOptions(screen.getByLabelText("State"), "acknowledged");
  await userEvent.selectOptions(screen.getByLabelText("Severity"), "critical");
  await userEvent.selectOptions(screen.getByLabelText("Category"), "database");
  await userEvent.selectOptions(screen.getByLabelText("Assignee"), "Sam");
  await waitFor(() =>
    expect(mocks.alerts).toHaveBeenLastCalledWith({
      state: "acknowledged",
      severity: "critical",
      category: "database",
      assignee: AGENT.id,
      limit: 50,
      offset: 0,
    }),
  );
});

it("Any state sends no state filter", async () => {
  show();
  await screen.findByText("Credential stuffing");
  await userEvent.selectOptions(screen.getByLabelText("State"), "");
  await waitFor(() => expect(mocks.alerts).toHaveBeenLastCalledWith({ limit: 50, offset: 0 }));
  expect(screen.getByText("Credential stuffing")).toBeInTheDocument();
});

it("an operator the list doesn't hold is unnamed, and unassigned says so", async () => {
  show([
    { ...ALERT, id: "a", assignee_admin_id: "00000000-0000-4000-8000-000000000089", title: "One" },
    { ...ALERT, id: "b", assignee_admin_id: null, title: "Two" },
  ]);
  await screen.findByRole("option", { name: "Sam" });
  expect(screen.getByText("Another operator")).toBeInTheDocument();
  expect(screen.getByText("Unassigned")).toBeInTheDocument();
});

it("says when operator names are unavailable, and keeps the queue", async () => {
  mocks.alerts.mockImplementation(async ({ state }: { state?: string }) => ({
    items: state === "open" ? [ALERT] : [],
    next_offset: null,
  }));
  mocks.assignees.mockRejectedValue(new Error("Request failed (503)"));
  render(
    <MemoryRouter>
      <AlertsTab />
    </MemoryRouter>,
  );
  expect(await screen.findByText("Credential stuffing")).toBeInTheDocument();
  expect(await screen.findByText("Operator names are unavailable.")).toBeInTheDocument();
});

it("labels shadow alerts", async () => {
  show([{ ...ALERT, mode: "shadow" }]);
  const row = (await screen.findByText("Credential stuffing")).closest("tr") as HTMLElement;
  expect(within(row).getByText("Shadow")).toBeInTheDocument();
});

it("a row opens the drawer, closing it returns to the queue", async () => {
  show();
  await userEvent.click(await screen.findByText("Credential stuffing"));
  const drawer = await screen.findByRole("dialog", { name: "Credential stuffing" });
  expect(mocks.alert).toHaveBeenCalledWith(ID);
  await userEvent.click(within(drawer).getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("shows the empty state", async () => {
  show([]);
  expect(await screen.findByText("No open alerts match these filters.")).toBeInTheDocument();
  expect(await screen.findByText("No acknowledged alerts match these filters.")).toBeInTheDocument();
});

it("mounts EntityLookup", async () => {
  show();
  expect(await screen.findByRole("button", { name: "Look up account or network" })).toBeInTheDocument();
});

it("pages through next_offset, and a filter returns to the first page", async () => {
  show([ALERT], 50);
  await userEvent.click(await screen.findByRole("button", { name: "Next page" }));
  await waitFor(() => expect(mocks.alerts).toHaveBeenLastCalledWith({ state: "open", limit: 50, offset: 50 }));
  await userEvent.click(await screen.findByRole("button", { name: "Previous page" }));
  await waitFor(() => expect(mocks.alerts).toHaveBeenLastCalledWith({ state: "open", limit: 50, offset: 0 }));
  await userEvent.click(await screen.findByRole("button", { name: "Next page" }));
  await userEvent.selectOptions(screen.getByLabelText("Severity"), "low");
  await waitFor(() =>
    expect(mocks.alerts).toHaveBeenCalledWith({ state: "open", severity: "low", limit: 50, offset: 0 }),
  );
});

it("a failed load shows a refusal with Retry, never a stale or empty queue", async () => {
  mocks.alerts.mockImplementation(async ({ state }: { state?: string }) => {
    if (state === "acknowledged") return { items: [], next_offset: null };
    throw new Error("Request failed (503)");
  });
  mocks.assignees.mockResolvedValue([]);
  render(
    <MemoryRouter>
      <AlertsTab />
    </MemoryRouter>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load the open alerts.");
  expect(screen.queryByText("No open alerts match these filters.")).not.toBeInTheDocument();
  mocks.alerts.mockResolvedValue({ items: [ALERT], next_offset: null });
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("Credential stuffing")).toBeInTheDocument();
});

it("a transition in a single-state view reloads its queue", async () => {
  show([{ ...ALERT, severity: "medium" }]);
  await screen.findByText("Credential stuffing");
  await userEvent.selectOptions(screen.getByLabelText("State"), "open");
  await waitFor(() => expect(mocks.alerts).toHaveBeenCalledTimes(3));
  mocks.alert.mockResolvedValue({ ...DETAIL, severity: "medium" });
  mocks.transitionAlert.mockResolvedValue({ ...DETAIL, state: "acknowledged" });
  await userEvent.click(await screen.findByText("Credential stuffing"));
  const drawer = await screen.findByRole("dialog", { name: "Credential stuffing" });
  await userEvent.click(await within(drawer).findByRole("button", { name: "Acknowledge" }));
  const dialog = await screen.findByRole("dialog", { name: "Acknowledge alert" });
  await userEvent.click(within(dialog).getByRole("button", { name: "Acknowledge" }));
  await waitFor(() => expect(mocks.alerts).toHaveBeenCalledTimes(4));
});

// The banner polls, so the queue beside it needs its own way to catch up.
it("Refresh reloads both unresolved queues", async () => {
  show();
  await screen.findByText("Credential stuffing");
  expect(mocks.alerts).toHaveBeenCalledTimes(2);
  mocks.alerts.mockImplementation(async ({ state }: { state?: string }) => ({
    items: state === "open" ? [ALERT, { ...ALERT, id: "b", title: "Token forgery" }] : [],
    next_offset: null,
  }));
  await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(await screen.findByText("Token forgery")).toBeInTheDocument();
  expect(mocks.alerts).toHaveBeenCalledTimes(4);
});

it("each row opens from a button named by the alert", async () => {
  show();
  const row = (await screen.findByText("Credential stuffing")).closest("tr") as HTMLElement;
  const open = within(row).getByRole("button", { name: "Credential stuffing" });
  open.focus();
  await userEvent.keyboard("{Enter}");
  expect(await screen.findByRole("dialog", { name: "Credential stuffing" })).toBeInTheDocument();
  expect(mocks.alert).toHaveBeenCalledWith(ID);
});
