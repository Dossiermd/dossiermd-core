import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import type { SecopsEntityOut } from "@/lib/secopsTypes";
import { EntityLookup } from "./EntityLookup";

const USER = "00000000-0000-4000-8000-000000000061";
const KEY = "ab".repeat(32);
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const mocks = vi.hoisted(() => ({
  stepUp: vi.fn(),
  lookupEntity: vi.fn(),
  secureAccount: vi.fn(),
  blockPreview: vi.fn(),
  createBlock: vi.fn(),
  entity: vi.fn(),
}));
vi.mock("@/lib/secopsApi", () => ({ secopsApi: mocks }));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));
vi.mock("@/components/Toast", () => ({ toast: vi.fn() }));

const TIME = "2026-11-05T14:03:22Z";
const BASE = { token_id: null, open_alerts: [], account: null, network: null };
const ACCOUNT: SecopsEntityOut = {
  ...BASE,
  entity_type: "account",
  entity_key: USER,
  label: "Account 00000000",
  account: {
    user_id: USER,
    email: null,
    is_active: true,
    totp_enabled: false,
    passkeys: [],
    tokens: [],
    devices: [],
    signins: [],
    credential_changes: [],
  },
};
const NETWORK: SecopsEntityOut = {
  ...BASE,
  entity_type: "network",
  entity_key: KEY,
  label: "net-abababab",
  network: {
    level: "network",
    network_key: KEY,
    label: "net-abababab",
    accounts_seen_lower_bound: 2,
    successes: 1,
    failures: 1,
    failure_ratio: 0.5,
    first_seen_at: TIME,
    blocks: [],
  },
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

async function lookUp(result: SecopsEntityOut, kind: "email" | "ip", value: string) {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.lookupEntity.mockResolvedValue(result);
  render(
    <MemoryRouter>
      <EntityLookup />
    </MemoryRouter>,
  );
  await userEvent.click(screen.getByRole("button", { name: "Look up account or network" }));
  await userEvent.selectOptions(screen.getByLabelText("Look up by"), kind);
  await userEvent.type(screen.getByLabelText(kind === "email" ? "Email address" : "IP address"), value);
  await userEvent.selectOptions(screen.getByLabelText("Reason"), "incident");
  await userEvent.click(screen.getByRole("button", { name: "Look up" }));
  return screen.findByRole("dialog", { name: result.label });
}

it("email lookup opens the account panel, then SecureAccountDialog with no alert and the account as its target", async () => {
  mocks.secureAccount.mockResolvedValue({
    user_id: USER,
    sessions_revoked: true,
    tokens_revoked: 0,
    passkeys_removed: 0,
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
  });
  const drawer = await lookUp(ACCOUNT, "email", "a@example.test");
  expect(screen.queryByRole("textbox", { name: "Email address" })).not.toBeInTheDocument();
  expect(within(drawer).queryByRole("button", { name: "Reveal email" })).not.toBeInTheDocument();
  await userEvent.click(within(drawer).getByRole("button", { name: "Secure this account" }));
  await userEvent.click(screen.getByRole("button", { name: "Secure account" }));
  const target = mocks.stepUp.mock.calls[1][1];
  expect(target).toBe(USER);
  expect(mocks.secureAccount).toHaveBeenCalledWith({ target, alert_id: null, user_id: USER }, "receipt-1");
});

it("IP lookup opens the network panel, then BlockDialog with a minted target", async () => {
  mocks.blockPreview.mockResolvedValue({
    level: "network",
    network_key: KEY,
    label: "net-abababab",
    accounts_seen_lower_bound: 2,
    coverage_days: 9,
    coverage_complete: true,
    confirmation_phrase: null,
  });
  mocks.createBlock.mockResolvedValue({ expires_at: TIME });
  const drawer = await lookUp(NETWORK, "ip", "203.0.113.9");
  await userEvent.click(within(drawer).getByRole("button", { name: "Block this network" }));
  await userEvent.click(await screen.findByRole("button", { name: "Block network" }));
  const target = mocks.stepUp.mock.calls[1][1];
  expect(target).toMatch(UUID);
  expect(mocks.createBlock).toHaveBeenCalledWith(
    { target, alert_id: null, level: "network", network_key: KEY, duration: "1h", confirmation: null },
    "receipt-1",
  );
});

it("says the panel is out of date after an action, because a re-read needs a new lookup", async () => {
  mocks.blockPreview.mockResolvedValue({
    level: "network",
    network_key: KEY,
    label: "net-abababab",
    accounts_seen_lower_bound: 2,
    coverage_days: 9,
    coverage_complete: true,
    confirmation_phrase: null,
  });
  mocks.createBlock.mockResolvedValue({ expires_at: TIME });
  const drawer = await lookUp(NETWORK, "ip", "203.0.113.9");
  expect(within(drawer).queryByText(/Look it up again/)).not.toBeInTheDocument();
  await userEvent.click(within(drawer).getByRole("button", { name: "Block this network" }));
  await userEvent.click(await screen.findByRole("button", { name: "Block network" }));
  expect(await within(drawer).findByText(/Look it up again/)).toBeInTheDocument();
  expect(mocks.entity).not.toHaveBeenCalled();
});

it("closing the drawer drops the entity", async () => {
  await lookUp(ACCOUNT, "email", "a@example.test");
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});
