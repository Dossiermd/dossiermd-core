import "@testing-library/jest-dom/vitest";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { ApiError } from "@/lib/api";
import type { SecopsBlockListOut, SecopsBlockOut, SecopsEntityOut } from "@/lib/secopsTypes";
import { ResponseTab } from "./ResponseTab";

const KEY = "ab".repeat(32);
const BLOCK_ID = "00000000-0000-4000-8000-0000000000b1";
const RESOURCE = "00000000-0000-4000-8000-0000000000b2";
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const mocks = vi.hoisted(() => ({
  stepUp: vi.fn(),
  blocks: vi.fn(),
  liftBlock: vi.fn(),
  lookupEntity: vi.fn(),
  blockPreview: vi.fn(),
  createBlock: vi.fn(),
  toast: vi.fn(),
}));
vi.mock("@/lib/secopsApi", () => ({ secopsApi: mocks }));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));
vi.mock("@/components/Toast", () => ({ toast: mocks.toast }));

const TIME = "2026-11-05T14:03:22Z";
const BLOCK: SecopsBlockOut = {
  id: BLOCK_ID,
  level: "network",
  network_key: KEY,
  label: "net-abababab",
  alert_id: null,
  created_at: TIME,
  expires_at: "2026-11-06T14:03:22Z",
  lifted_at: null,
  enforced: true,
};
const VIEW: SecopsBlockListOut = {
  items: [BLOCK],
  history: [
    { at: TIME, action: "secops_block_create", reason: "network_1h", resource: RESOURCE },
    { at: TIME, action: "secops_account_secured", reason: "console", resource: null },
    { at: TIME, action: "some_future_action", reason: null, resource: null },
  ],
};
const NETWORK: SecopsEntityOut = {
  entity_type: "network",
  entity_key: KEY,
  label: "net-cdcdcdcd",
  account: null,
  network: {
    level: "coarse",
    network_key: KEY,
    label: "net-cdcdcdcd",
    accounts_seen_lower_bound: 2,
    successes: 1,
    failures: 1,
    failure_ratio: 0.5,
    first_seen_at: TIME,
    blocks: [],
  },
  token_id: null,
  open_alerts: [],
};

beforeEach(() => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.liftBlock.mockResolvedValue(true);
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

async function show(view: SecopsBlockListOut = VIEW) {
  mocks.blocks.mockResolvedValue(view);
  render(
    <MemoryRouter>
      <ResponseTab />
    </MemoryRouter>,
  );
  return screen.findByRole("table", { name: "Active blocks" });
}

it("lists active blocks with level, expiry and an enforced state", async () => {
  const table = await show();
  const row = within(table).getByText("net-abababab").closest("tr") as HTMLElement;
  expect(within(row).getByText("One IPv4 address or IPv6 /64")).toBeInTheDocument();
  expect(within(row).getByText("2026-11-06 14:03:22 UTC")).toBeInTheDocument();
  expect(within(row).getByText("Enforced")).toBeInTheDocument();
  expect(screen.queryByText(/refuses nobody\. Either/)).not.toBeInTheDocument();
});

it("labels a block with enforced false, and says what that means", async () => {
  const table = await show({ ...VIEW, items: [{ ...BLOCK, enforced: false }] });
  expect(within(table).getByText("Not enforced")).toBeInTheDocument();
  expect(within(table).queryByText("Enforced")).not.toBeInTheDocument();
  expect(screen.getByText(/refuses nobody\. Either/)).toBeInTheDocument();
});

it("says Enforced proves nothing on an install that can't verify client addresses", async () => {
  await show();
  expect(screen.getByText(/can't verify client addresses/)).toBeInTheDocument();
});

it("lifting asks for step-up on the block id, then reloads", async () => {
  const table = await show();
  mocks.blocks.mockResolvedValue({ ...VIEW, items: [] });
  await userEvent.click(within(table).getByRole("button", { name: "Lift block on net-abababab" }));
  expect(mocks.stepUp).toHaveBeenCalledWith("security_response", BLOCK_ID, "lift this block", expect.any(Function));
  expect(mocks.liftBlock).toHaveBeenCalledWith(BLOCK_ID, "receipt-1");
  await waitFor(() => expect(mocks.blocks).toHaveBeenCalledTimes(2));
  expect(await screen.findByText("No active blocks.")).toBeInTheDocument();
  expect(mocks.toast.mock.calls[0][0]).toMatch(/^Block lifted\./);
});

it("cancelling that step-up lifts nothing", async () => {
  mocks.stepUp.mockResolvedValue(undefined);
  const table = await show();
  const lift = within(table).getByRole("button", { name: "Lift block on net-abababab" });
  await userEvent.click(lift);
  await waitFor(() => expect(lift).toBeEnabled());
  expect(mocks.liftBlock).not.toHaveBeenCalled();
  expect(mocks.toast).not.toHaveBeenCalled();
  expect(mocks.blocks).toHaveBeenCalledOnce();
});

it("a refused lift shows its refusalMessage, and a block already gone reloads", async () => {
  mocks.stepUp.mockRejectedValue(new ApiError(404, "block_not_found", true));
  const table = await show();
  await userEvent.click(within(table).getByRole("button", { name: "Lift block on net-abababab" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That block no longer exists.");
  await waitFor(() => expect(mocks.blocks).toHaveBeenCalledTimes(2));
});

it("shows response history, with an unknown action as its raw kind", async () => {
  await show();
  const table = screen.getByRole("table", { name: "Response history" });
  const created = within(table).getByText("Network blocked").closest("tr") as HTMLElement;
  expect(within(created).getByText("network_1h")).toBeInTheDocument();
  expect(within(created).getByText(RESOURCE)).toBeInTheDocument();
  expect(within(table).getByText("Account secured")).toBeInTheDocument();
  expect(within(table).getByText("some_future_action")).toBeInTheDocument();
});

it("EntityLookup is the way into a free-standing block, with a real network_key", async () => {
  await show({ items: [], history: [] });
  mocks.lookupEntity.mockResolvedValue(NETWORK);
  mocks.blockPreview.mockResolvedValue({
    level: "coarse",
    network_key: KEY,
    label: "net-cdcdcdcd",
    accounts_seen_lower_bound: 2,
    coverage_days: 9,
    coverage_complete: true,
    confirmation_phrase: null,
  });
  mocks.createBlock.mockResolvedValue({ expires_at: TIME });
  await userEvent.click(screen.getByRole("button", { name: "Look up account or network" }));
  await userEvent.selectOptions(screen.getByLabelText("Look up by"), "ip");
  await userEvent.type(screen.getByLabelText("IP address"), "203.0.113.9");
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "incident");
  await userEvent.click(screen.getByRole("button", { name: "Look up" }));
  const drawer = await screen.findByRole("dialog", { name: "net-cdcdcdcd" });
  await userEvent.click(within(drawer).getByRole("button", { name: "Block this network" }));
  await userEvent.click(await screen.findByRole("button", { name: "Block network" }));
  const target = mocks.stepUp.mock.calls[1][1];
  expect(target).toMatch(UUID);
  expect(mocks.createBlock).toHaveBeenCalledWith(
    { target, alert_id: null, level: "coarse", network_key: KEY, duration: "1h", confirmation: null },
    "receipt-1",
  );
});

it("a block made from the lookup reaches the list without a Refresh", async () => {
  await show({ items: [], history: [] });
  mocks.lookupEntity.mockResolvedValue(NETWORK);
  mocks.blockPreview.mockResolvedValue({
    level: "coarse",
    network_key: KEY,
    label: "net-cdcdcdcd",
    accounts_seen_lower_bound: 2,
    coverage_days: 9,
    coverage_complete: true,
    confirmation_phrase: null,
  });
  mocks.createBlock.mockResolvedValue({ expires_at: TIME });
  mocks.blocks.mockResolvedValue(VIEW);
  await userEvent.click(screen.getByRole("button", { name: "Look up account or network" }));
  await userEvent.selectOptions(screen.getByLabelText("Look up by"), "ip");
  await userEvent.type(screen.getByLabelText("IP address"), "203.0.113.9");
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "incident");
  await userEvent.click(screen.getByRole("button", { name: "Look up" }));
  const drawer = await screen.findByRole("dialog", { name: "net-cdcdcdcd" });
  await userEvent.click(within(drawer).getByRole("button", { name: "Block this network" }));
  await userEvent.click(await screen.findByRole("button", { name: "Block network" }));
  await waitFor(() => expect(mocks.blocks).toHaveBeenCalledTimes(2));
  expect(await screen.findByText("net-abababab")).toBeInTheDocument();
});

it("Refresh shows a block made from the lookup", async () => {
  await show({ items: [], history: [] });
  mocks.blocks.mockResolvedValue(VIEW);
  await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(await screen.findByText("net-abababab")).toBeInTheDocument();
});

it("a failed load keeps the lookup, so a block stays reachable", async () => {
  mocks.blocks.mockRejectedValue(new ApiError(503, "Request failed (503)", true));
  render(
    <MemoryRouter>
      <ResponseTab />
    </MemoryRouter>,
  );
  expect(await screen.findByText("Couldn't load the active blocks.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Look up account or network" })).toBeInTheDocument();
});
