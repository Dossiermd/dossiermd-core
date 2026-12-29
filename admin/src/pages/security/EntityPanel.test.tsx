import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { ApiError } from "@/lib/api";
import type { SecopsAccountPanelOut, SecopsEntityOut, SecopsNetworkPanelOut } from "@/lib/secopsTypes";
import { EntityPanel } from "./EntityPanel";

const USER = "00000000-0000-4000-8000-000000000051";
const ALERT = "00000000-0000-4000-8000-000000000052";
const TOKEN = "00000000-0000-4000-8000-000000000053";
const KEY = "cd".repeat(32);
const mocks = vi.hoisted(() => ({
  stepUp: vi.fn(),
  entity: vi.fn(),
  secureAccount: vi.fn(),
  revokeToken: vi.fn(),
  blockPreview: vi.fn(),
  createBlock: vi.fn(),
}));
vi.mock("@/lib/secopsApi", () => ({
  secopsApi: {
    entity: mocks.entity,
    secureAccount: mocks.secureAccount,
    revokeToken: mocks.revokeToken,
    blockPreview: mocks.blockPreview,
    createBlock: mocks.createBlock,
  },
}));
vi.mock("@/components/OperatorStepUp", () => ({ useStepUp: () => mocks.stepUp }));
vi.mock("@/components/Toast", () => ({ toast: vi.fn() }));

const TIME = "2026-11-05T14:03:22Z";
const ACCOUNT: SecopsAccountPanelOut = {
  user_id: USER,
  email: null,
  is_active: true,
  totp_enabled: true,
  passkeys: [{ id: "p1", created_at: TIME, last_used_at: null }],
  tokens: [
    {
      id: TOKEN,
      last_four: "1a2b",
      scope_count: 3,
      read_only: true,
      created_at: TIME,
      last_used_at: TIME,
      expires_at: null,
      revoked_at: null,
    },
    {
      id: "t2",
      last_four: "9z9z",
      scope_count: 1,
      read_only: false,
      created_at: TIME,
      last_used_at: null,
      expires_at: null,
      revoked_at: TIME,
    },
  ],
  devices: [{ id: "d1", platform: "android", first_seen_at: TIME, last_seen_at: TIME, revoked_at: null }],
  signins: [
    { at: TIME, network_label: "net-cdcdcdcd", network_key: KEY, first_seen: true, new_device: true },
    { at: TIME, network_label: "net-00000000", network_key: null, first_seen: false, new_device: false },
  ],
  credential_changes: [{ at: TIME, action: "password_change" }],
};
const NETWORK: SecopsNetworkPanelOut = {
  level: "coarse",
  network_key: KEY,
  label: "net-cdcdcdcd",
  accounts_seen_lower_bound: 7,
  successes: 3,
  failures: 9,
  failure_ratio: 0.75,
  first_seen_at: TIME,
  blocks: [
    {
      id: "b1",
      level: "coarse",
      network_key: KEY,
      label: "net-cdcdcdcd",
      alert_id: null,
      created_at: TIME,
      expires_at: TIME,
      lifted_at: TIME,
      enforced: false,
    },
  ],
};
const BASE = { label: "Account 00000000", token_id: null, open_alerts: [], account: null, network: null };
const ACCOUNT_ENTITY: SecopsEntityOut = { ...BASE, entity_type: "account", entity_key: USER, account: ACCOUNT };
const NETWORK_ENTITY: SecopsEntityOut = {
  ...BASE,
  entity_type: "coarse",
  entity_key: KEY,
  label: "net-cdcdcdcd",
  network: NETWORK,
};
const TOKEN_ENTITY: SecopsEntityOut = {
  ...BASE,
  entity_type: "token",
  entity_key: "ef".repeat(32),
  token_id: TOKEN,
  account: ACCOUNT,
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function show(entity: SecopsEntityOut, alertId?: string) {
  const onChanged = vi.fn();
  render(
    <MemoryRouter>
      <EntityPanel entity={entity} alertId={alertId} onChanged={onChanged} />
    </MemoryRouter>,
  );
  return { onChanged };
}

it("shows every account section", () => {
  show(ACCOUNT_ENTITY, ALERT);
  for (const name of ["Passkeys", "API tokens", "Devices", "Sign-ins", "Credential changes in 30 days", "Open alerts"]) {
    expect(screen.getByRole("heading", { name })).toBeInTheDocument();
  }
  expect(screen.getByText("Active")).toBeInTheDocument();
  expect(screen.getByText("Read only, 3 scopes")).toBeInTheDocument();
  expect(screen.getByText("Read and write, 1 scope")).toBeInTheDocument();
  expect(screen.getByText("On")).toBeInTheDocument();
  expect(screen.getByText("android")).toBeInTheDocument();
  expect(screen.getByText("Password changed")).toBeInTheDocument();
  expect(screen.getAllByText("2026-11-05 14:03:22 UTC").length).toBeGreaterThan(1);
  expect(screen.getByRole("link", { name: "Deactivate account" })).toHaveAttribute("href", "/users");
});

it("an unmapped credential action shows raw, never undefined", () => {
  show({ ...ACCOUNT_ENTITY, account: { ...ACCOUNT, credential_changes: [{ at: TIME, action: "retired_kind" }] } });
  expect(screen.getByText("retired_kind")).toBeInTheDocument();
});

it("hides the email until the reveal button, which calls with reveal_email", async () => {
  mocks.entity.mockResolvedValue({ ...ACCOUNT_ENTITY, account: { ...ACCOUNT, email: "a@example.test" } });
  show({ ...ACCOUNT_ENTITY, account: { ...ACCOUNT, email: "prop@example.test" } }, ALERT);
  expect(screen.queryByText("prop@example.test")).not.toBeInTheDocument();
  expect(mocks.entity).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Reveal email" }));
  expect(mocks.entity).toHaveBeenCalledWith("account", USER, ALERT, true);
  expect(await screen.findByText("a@example.test")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Reveal email" })).not.toBeInTheDocument();
});

it("a refused reveal shows its refusalMessage and no address", async () => {
  mocks.entity.mockRejectedValue(new ApiError(404, "entity_not_reachable", true));
  show(ACCOUNT_ENTITY, ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Reveal email" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Open this from an open alert that names it, or look it up with a reason.",
  );
  expect(screen.getByRole("button", { name: "Reveal email" })).toBeInTheDocument();
});

it("has no reveal button without alertId", () => {
  show(ACCOUNT_ENTITY);
  expect(screen.queryByRole("button", { name: "Reveal email" })).not.toBeInTheDocument();
});

it("network panel shows a count, never a list", () => {
  show(NETWORK_ENTITY, ALERT);
  expect(screen.getByText("7")).toBeInTheDocument();
  expect(screen.getByText("This count is a lower bound.")).toBeInTheDocument();
  expect(screen.getByText("75%")).toBeInTheDocument();
  expect(screen.getByText("Lifted")).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Sign-ins" })).not.toBeInTheDocument();
  expect(screen.queryByText(/@/)).not.toBeInTheDocument();
});

it("an unknown network count and ratio say so", () => {
  show({ ...NETWORK_ENTITY, network: { ...NETWORK, accounts_seen_lower_bound: null, failure_ratio: null, first_seen_at: null } });
  expect(screen.getAllByText("Unknown").length).toBeGreaterThan(0);
  expect(screen.getByText("No attempts seen")).toBeInTheDocument();
});

it("a network panel blocks at its own level", async () => {
  mocks.blockPreview.mockResolvedValue({
    level: "coarse",
    network_key: KEY,
    label: "net-cdcdcdcd",
    accounts_seen_lower_bound: 1,
    coverage_days: 9,
    coverage_complete: true,
    confirmation_phrase: null,
  });
  show(NETWORK_ENTITY, ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Block this network" }));
  await screen.findByRole("button", { name: "Block network" });
  expect(mocks.blockPreview).toHaveBeenCalledWith("coarse", KEY);
});

it("a token entity marks token_id's row and offers revoke", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.revokeToken.mockResolvedValue({ token_id: TOKEN, revoked_at: TIME, notice: "sent" });
  const { onChanged } = show(TOKEN_ENTITY, ALERT);
  const marked = screen.getByText("Named by this alert").closest("tr") as HTMLElement;
  expect(within(marked).getByText("…1a2b")).toBeInTheDocument();
  await userEvent.click(within(marked).getByRole("button", { name: "Revoke token ending 1a2b" }));
  await userEvent.click(screen.getByRole("button", { name: "Revoke token" }));
  expect(mocks.stepUp).toHaveBeenCalledWith("security_response", TOKEN, "revoke this token", expect.any(Function));
  expect(mocks.revokeToken).toHaveBeenCalledWith({ target: TOKEN, alert_id: ALERT, token_id: TOKEN }, "receipt-1");
  await userEvent.click(await screen.findByRole("button", { name: "Done" }));
  expect(onChanged).toHaveBeenCalledOnce();
  expect(screen.queryByRole("button", { name: "Revoke token" })).not.toBeInTheDocument();
});

it("a token alert is not evidence for revoking the owner's other tokens", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.revokeToken.mockResolvedValue({ token_id: "t4", revoked_at: TIME, notice: "sent" });
  const other = { ...ACCOUNT.tokens[0], id: "t4", last_four: "4444" };
  show({ ...TOKEN_ENTITY, account: { ...ACCOUNT, tokens: [...ACCOUNT.tokens, other] } }, ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Revoke token ending 4444" }));
  await userEvent.click(screen.getByRole("button", { name: "Revoke token" }));
  expect(mocks.revokeToken).toHaveBeenCalledWith({ target: "t4", alert_id: null, token_id: "t4" }, "receipt-1");
});

it("an account alert is evidence for revoking any of its tokens", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.revokeToken.mockResolvedValue({ token_id: TOKEN, revoked_at: TIME, notice: "sent" });
  show(ACCOUNT_ENTITY, ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Revoke token ending 1a2b" }));
  await userEvent.click(screen.getByRole("button", { name: "Revoke token" }));
  expect(mocks.revokeToken).toHaveBeenCalledWith({ target: TOKEN, alert_id: ALERT, token_id: TOKEN }, "receipt-1");
});

it("a revoked token offers no revoke", () => {
  show(TOKEN_ENTITY, ALERT);
  expect(screen.getByText("…9z9z")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Revoke token ending 9z9z" })).not.toBeInTheDocument();
});

it("an expired token says so with its time and offers no revoke", () => {
  const expired = { ...ACCOUNT.tokens[0], id: "t3", last_four: "0ld0", expires_at: "2020-01-02T03:04:05Z" };
  show({ ...ACCOUNT_ENTITY, account: { ...ACCOUNT, tokens: [expired] } }, ALERT);
  const row = screen.getByText("…0ld0").closest("tr") as HTMLElement;
  expect(within(row).getByText(/^Expired/)).toBeInTheDocument();
  expect(within(row).getByText("2020-01-02 03:04:05 UTC")).toBeInTheDocument();
  expect(within(row).queryByRole("button")).not.toBeInTheDocument();
});

it("a token that has yet to expire still offers revoke", () => {
  const live = { ...ACCOUNT.tokens[0], expires_at: "2099-01-02T03:04:05Z" };
  show({ ...ACCOUNT_ENTITY, account: { ...ACCOUNT, tokens: [live] } }, ALERT);
  expect(screen.getByRole("button", { name: "Revoke token ending 1a2b" })).toBeInTheDocument();
});

it.each([
  ["a block past its end", { expires_at: "2020-01-02T03:04:05Z", lifted_at: null, enforced: false }, "Expired"],
  ["a live block failing its MAC", { expires_at: "2099-01-02T03:04:05Z", lifted_at: null, enforced: false }, "Not enforced"],
  ["a live block", { expires_at: "2099-01-02T03:04:05Z", lifted_at: null, enforced: true }, "Active"],
  ["a lifted block", { expires_at: "2099-01-02T03:04:05Z", lifted_at: TIME, enforced: false }, "Lifted"],
])("%s has its own status", (_name, block, status) => {
  const row = { ...NETWORK.blocks[0], ...block };
  show({ ...NETWORK_ENTITY, network: { ...NETWORK, blocks: [row] } }, ALERT);
  expect(screen.getByText(status)).toBeInTheDocument();
});

it("a sign-in row with a network_key offers a block at the network level", async () => {
  mocks.blockPreview.mockResolvedValue({
    level: "network",
    network_key: KEY,
    label: "net-cdcdcdcd",
    accounts_seen_lower_bound: 1,
    coverage_days: 9,
    coverage_complete: true,
    confirmation_phrase: null,
  });
  show(ACCOUNT_ENTITY, ALERT);
  expect(screen.queryByRole("button", { name: "Block net-00000000" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Block net-cdcdcdcd" }));
  await screen.findByRole("button", { name: "Block network" });
  expect(mocks.blockPreview).toHaveBeenCalledWith("network", KEY);
});

const NOTHING_PLANTED = {
  document_links: 0,
  report_links: 0,
  intake_links: 0,
  connection_codes: 0,
  claim_grants: 0,
  invitations: 0,
  schedules_paused: 0,
  emergency_grants: 0, emergency_requests: 0, emergency_changes: [],
  failed: false,
};

it("secure account runs from the panel for the panel's account", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.secureAccount.mockResolvedValue({
    user_id: USER,
    sessions_revoked: true,
    tokens_revoked: 1,
    passkeys_removed: 1,
    password_invalidated: true,
    notice: "failed",
    planted: NOTHING_PLANTED,
  });
  const { onChanged } = show(ACCOUNT_ENTITY, ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Secure this account" }));
  await userEvent.click(screen.getByRole("button", { name: "Secure account" }));
  expect(mocks.stepUp).toHaveBeenCalledWith("security_response", USER, "secure this account", expect.any(Function));
  expect(mocks.secureAccount).toHaveBeenCalledWith({ target: USER, alert_id: ALERT, user_id: USER }, "receipt-1");
  await userEvent.click(await screen.findByRole("button", { name: "Done" }));
  await waitFor(() => expect(onChanged).toHaveBeenCalledOnce());
});

it("a token alert is not evidence for securing its owner", async () => {
  mocks.stepUp.mockImplementation((_p, _t, _a, mutate) => mutate("receipt-1"));
  mocks.secureAccount.mockResolvedValue({
    user_id: USER,
    sessions_revoked: true,
    tokens_revoked: 1,
    passkeys_removed: 1,
    password_invalidated: true,
    notice: "failed",
    planted: NOTHING_PLANTED,
  });
  show(TOKEN_ENTITY, ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Secure this account" }));
  await userEvent.click(screen.getByRole("button", { name: "Secure account" }));
  expect(mocks.secureAccount).toHaveBeenCalledWith({ target: USER, alert_id: null, user_id: USER }, "receipt-1");
});

it("a reveal refused because monitoring is off says so", async () => {
  mocks.entity.mockRejectedValue(new ApiError(409, "secops_disabled", true));
  show(ACCOUNT_ENTITY, ALERT);
  await userEvent.click(screen.getByRole("button", { name: "Reveal email" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Security monitoring is switched off here");
});

it("a reissued recovery phrase is called out, and only then", () => {
  show(ACCOUNT_ENTITY, ALERT);
  expect(screen.queryByText(/reissued recovery phrase/)).not.toBeInTheDocument();
  cleanup();
  show(
    {
      ...ACCOUNT_ENTITY,
      account: { ...ACCOUNT, credential_changes: [{ at: TIME, action: "key_rewrap_recovery" }] },
    },
    ALERT,
  );
  expect(screen.getByText(/does not end a reissued recovery phrase/)).toHaveTextContent(
    "An owner of the family should change its keys in the app, under Security.",
  );
  expect(screen.getByText("Recovery phrase reissued")).toBeInTheDocument();
});

it("lists open alerts", () => {
  show(
    {
      ...ACCOUNT_ENTITY,
      open_alerts: [
        {
          id: ALERT,
          rule_id: "ato.brute_force",
          title: "Brute force on one account",
          category: "ato",
          severity: "medium",
          mode: "live",
          state: "open",
          entity_type: "account",
          entity_key: USER,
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
          attack_id: "T1110.001",
        },
      ],
    },
    ALERT,
  );
  expect(screen.getByText("Brute force on one account")).toBeInTheDocument();
});

it("a subject with no account says so", () => {
  show({ ...BASE, entity_type: "subject", entity_key: "aa", label: "Subject aaaaaaaa" });
  expect(screen.getByText("No account matches that address.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Secure this account" })).not.toBeInTheDocument();
});

it("an unresolved token has a label and no panel", () => {
  show({ ...BASE, entity_type: "token", entity_key: "aa", label: "Token aaaaaaaa" });
  expect(screen.getByText("Nothing more is known about this entity.")).toBeInTheDocument();
});

// The panel says nothing about who suggests an action: the caller's notice and copy are shown.
it("shows a suggestion in the caller's own words", () => {
  render(
    <MemoryRouter>
      <EntityPanel
        entity={NETWORK_ENTITY}
        onChanged={vi.fn()}
        suggested={{
          kind: "secure",
          approve: vi.fn(),
          label: "Caller suggestion",
          notice: <p>Caller notice</p>,
          mismatch: "Caller mismatch.",
          notApproved: "it was not recorded.",
        }}
      />
    </MemoryRouter>,
  );
  const section = screen.getByRole("region", { name: "Caller suggestion" });
  expect(within(section).getByText("Caller notice")).toBeInTheDocument();
  expect(within(section).getByText("Caller mismatch.")).toBeInTheDocument();
  expect(screen.queryByText(/agent/i)).toBeNull();
});
