import { establishSession as saveTokens } from "@/lib/browserSession.apiTestSupport";
import { vi } from "vitest";

vi.mock("@/lib/opaqueAccount", async (original) =>
  (await import("@/test/passwordProof")).withoutExchange(await original()));
vi.unmock("@/lib/api");
const policy = vi.hoisted(() => ({ allowed: true }));
vi.mock("@/lib/featureFlags", () => ({ useOperatorFlag: () => () => policy.allowed }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@simplewebauthn/browser", () => ({ startAuthentication: vi.fn(async () => ({ id: "cred" })) }));

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { demoUnit } from "../../.storybook/withApp";
import { api, ApiError, clearTokens, NetworkError } from "@/lib/api";
import { resetOfflineState } from "@/lib/offlineState";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import type { Schemas } from "@/lib/schema";
import { FORM_WRITE_TIMEOUT_MS, UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import { UnitContext } from "@/providers/UnitProvider";
import { DeveloperPage } from "./DeveloperPage";
import { proofOf } from "@/test/passwordProof";

const minted: Schemas["ApiTokenOut"] = {
  id: "key-1", name: "Home dashboard", family_id: "family-1", scopes: ["measurements:read"],
  read_only: true, last_four: "1234", token: "dmk_shown_once_1234", created_at: "2026-10-12T09:00:00Z",
  expires_at: null, revoked_at: null, last_used_at: null,
};
const factorLabel = "Two-factor or recovery code";
const clipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, "clipboard");

function mount(enabled = false, familyId = "family-1", tokens: Schemas["ApiTokenOut"][] = []) {
  vi.spyOn(api, "listApiTokens").mockResolvedValue(tokens);
  vi.spyOn(api, "apiScopes").mockResolvedValue([]);
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled, recovery_acknowledged: false, recovery_codes_remaining: enabled ? 10 : 0, has_passkey: false });
  const create = vi.spyOn(api, "createApiToken").mockResolvedValue(minted);
  const client = new QueryClient({ defaultOptions: {
    queries: { retry: false, networkMode: "always" }, mutations: { retry: false, networkMode: "always" },
  } });
  const units = [{ ...demoUnit, id: "family-first" }, { ...demoUnit, id: familyId }];
  render(<QueryClientProvider client={client}><MemoryRouter>
    <UnitContext.Provider value={{ units, activeUnit: units[1], setActiveUnitId: () => {} }}>
      <DeveloperPage />
    </UnitContext.Provider>
  </MemoryRouter></QueryClientProvider>);
  return create;
}

async function open(password = "current-password", code?: string) {
  fireEvent.click(await screen.findByRole("button", { name: "Create API key" }));
  fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Home dashboard" } });
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: password } });
  if (code !== undefined) {
    fireEvent.change(await screen.findByLabelText(factorLabel), { target: { value: code } });
  }
  await waitFor(() => expect(screen.getByRole("button", { name: "Create key" })).toHaveProperty("disabled", false));
}

it("keeps API key options and both proofs during a denied create wait", async () => {
  const create = mount(true);
  create.mockRejectedValue(new ApiError(429, "raw limit"));
  await open("current-password", "123456");
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByText("Too many attempts. Try again in 1 minute.")).toBeTruthy();
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "current-password");
  expect(screen.getByLabelText(factorLabel)).toHaveProperty("value", "123456");
  expect(screen.getByLabelText("Name")).toHaveProperty("value", "Home dashboard");
  expect(screen.getByRole("button", { name: "Create key" })).toHaveProperty("disabled", true);
  expect(create).toHaveBeenCalledTimes(1);
});

// A passkey-only account mints a key with the password AND a reauth assertion.
it("after passkey_required, the next create runs the passkey ceremony and sends the assertion", async () => {
  const create = mount();
  const begin = vi.spyOn(api, "stepUpPasskeyBegin").mockResolvedValue({ handle: "h3", options: {} } as never);
  create.mockRejectedValueOnce(new ApiError(400, "Use your passkey to confirm it's you.", { code: "passkey_required", message: "Use your passkey to confirm it's you." }, true));
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByText("Use your passkey to confirm it's you.")).toBeTruthy();
  expect(screen.getByText("You'll also confirm with your passkey.")).toBeTruthy();
  expect(begin).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current-password" } });
  await waitFor(() => expect(screen.getByRole("button", { name: "Create key" })).toHaveProperty("disabled", false));
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
  expect(begin).toHaveBeenCalledWith({ purpose: "reauth", family_id: "family-1" });
  expect(create.mock.calls[1][0]).toMatchObject({ current_password: "", ...proofOf("current-password"), passkey_handle: "h3", passkey_assertion: { id: "cred" } });
});

// A ceremony that cannot begin sent nothing, so the key is not "unconfirmed".
it("a passkey ceremony that cannot begin says so, not that the key is unconfirmed", async () => {
  const create = mount();
  vi.spyOn(api, "stepUpPasskeyBegin").mockRejectedValue(new NetworkError());
  create.mockRejectedValueOnce(new ApiError(400, "Use your passkey to confirm it's you.", { code: "passkey_required", message: "Use your passkey to confirm it's you." }, true));
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  await screen.findByText("Use your passkey to confirm it's you.");
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current-password" } });
  await waitFor(() => expect(screen.getByRole("button", { name: "Create key" })).toHaveProperty("disabled", false));
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByText("Could not confirm it's you. Try again.")).toBeTruthy();
  expect(screen.queryByText(UNCONFIRMED_WRITE_MESSAGE)).toBeNull();
  expect(create).toHaveBeenCalledTimes(1);
});

it("a security hold shows the server's sentence, not a wrong password", async () => {
  const message = "For your safety, this change is available 1 minute after signing in on a new device.";
  const create = mount();
  create.mockRejectedValue(new ApiError(403, message, { code: "security_hold", message, retry_after_seconds: 60 }, true));
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByText(message)).toBeTruthy();
  expect(screen.queryByText("That password didn't match.")).toBeNull();
});

it("holds a denied key revocation while leaving Cancel available", async () => {
  vi.spyOn(api, "revokeApiToken").mockRejectedValue(new ApiError(429, "raw limit"));
  mount(false, "family-1", [minted]);
  fireEvent.click(await screen.findByRole("button", { name: "Revoke" }));
  fireEvent.click(screen.getByRole("button", { name: "Revoke key" }));
  expect(await screen.findByText("Too many attempts. Try again in 1 minute.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Revoke key" })).toHaveProperty("disabled", true);
  expect(screen.getByRole("button", { name: "Cancel" })).toHaveProperty("disabled", false);
});

afterEach(() => {
  cleanup();
  policy.allowed = true;
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  if (clipboardDescriptor) Object.defineProperty(navigator, "clipboard", clipboardDescriptor);
  else Reflect.deleteProperty(navigator, "clipboard");
  clearTokens();
  resetOfflineState();
});

function mountUsage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, networkMode: "always" } } });
  const app = (id: string) => <QueryClientProvider client={client}><MemoryRouter>
    <UnitContext.Provider value={{ units: [{ ...demoUnit, id }], activeUnit: { ...demoUnit, id }, setActiveUnitId: () => {} }}>
      <DeveloperPage />
    </UnitContext.Provider>
  </MemoryRouter></QueryClientProvider>;
  const view = render(app("family-1"));
  return { client, unmount: view.unmount, changeFamily: (id: string) => view.rerender(app(id)) };
}

describe("usage reads", () => {
  const point = { day: "2026-10-25", requests: 1, errors: 0 };
  function reads(two = false) {
    const rows = [{ ...minted, token: null }, ...(two ? [{ ...minted, token: null, id: "key-2", name: "Second key" }] : [])];
    const list = vi.spyOn(api, "listApiTokens").mockResolvedValue(rows);
    const usage = vi.spyOn(api, "apiTokenUsage").mockImplementation(async (id) => ({ key_id: id, points: [point] }));
    const create = vi.spyOn(api, "createApiToken");
    const revoke = vi.spyOn(api, "revokeApiToken");
    const view = mountUsage();
    return { ...view, rows, list, usage, create, revoke };
  }
  async function expand() {
    fireEvent.click((await screen.findAllByRole("button", { name: "Usage" }))[0]);
    await screen.findByText("1 request in the last 30 days");
  }
  async function tick(ms: number) {
    await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  }

  it("offers Refresh usage only when there is a key", async () => {
    vi.spyOn(api, "listApiTokens").mockResolvedValue([]);
    mountUsage();
    await waitFor(() => expect(api.listApiTokens).toHaveBeenCalled());
    await screen.findByText(/You don't have any API keys/);
    expect(screen.queryByRole("button", { name: "Refresh usage" })).toBeNull();
  });

  it("uses singular counts and replaces Never used on manual refresh without closing Usage", async () => {
    const r = reads();
    await expand();
    expect(screen.queryByText(/n =/)).toBeNull();
    r.list.mockResolvedValue([{ ...r.rows[0], last_used_at: "2026-10-25T12:00:00Z" }]);
    fireEvent.click(screen.getByRole("button", { name: "Refresh usage" }));
    await waitFor(() => expect(screen.queryByText(/Never used/)).toBeNull());
    expect(screen.getByText("1 request in the last 30 days")).toBeTruthy();
    expect(r.usage).toHaveBeenCalledTimes(2);
    expect(r.create).not.toHaveBeenCalled();
    expect(r.revoke).not.toHaveBeenCalled();
  });

  it("updates account formatting while keeping expanded usage scoped to its key", async () => {
    setUserFormatPreferences({ country: "GB", timezone: "UTC" });
    try {
      const r = reads();
      await expand();
      expect(screen.getByText(/Created 12\/10\/2026/)).toBeTruthy();
      r.list.mockResolvedValue([{ ...r.rows[0], last_used_at: "2026-10-25T23:30:00Z" }]);
      fireEvent.click(screen.getByRole("button", { name: "Refresh usage" }));
      await screen.findByText(/Last used 25\/10\/2026 23:30/);
      const calls = [r.list.mock.calls.length, r.usage.mock.calls.length];

      act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }));

      expect(screen.getByText(/Created 10\/12\/2026/)).toBeTruthy();
      expect(screen.getByText(/Last used 10\/26\/2026 5:15 AM/)).toBeTruthy();
      expect(screen.getByRole("button", { name: "Usage" }).getAttribute("aria-expanded")).toBe("true");
      expect(screen.getByText("1 request in the last 30 days")).toBeTruthy();
      expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(calls);
      expect(r.usage).toHaveBeenLastCalledWith("key-1", 30);
    } finally {
      cleanup();
      clearUserFormatPreferences();
    }
  });

  it("polls once at 30 seconds and stops on collapse and unmount", async () => {
    const r = reads(); await expand();
    vi.useFakeTimers();
    // Restart the page's visible clock under fake timers.
    fireEvent(document, new Event("visibilitychange"));
    await tick(0);
    const before = [r.list.mock.calls.length, r.usage.mock.calls.length];
    await tick(29_999);
    expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(before);
    await tick(1);
    expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(before.map((n) => n + 1));
    fireEvent.click(screen.getByRole("button", { name: "Usage" }));
    const collapsed = [r.list.mock.calls.length, r.usage.mock.calls.length];
    await tick(60_000);
    expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(collapsed);
    r.unmount(); await tick(60_000);
    expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(collapsed);
  });

  // TWIN: Android hideAndResumeBeforeRecompositionDiscardTheOldPollingDeadline.
  it("invalidates the pending tick on collapse before React commits the closed row", async () => {
    const r = reads(); await expand();
    vi.useFakeTimers();
    fireEvent(document, new Event("visibilitychange")); await tick(0);
    await tick(29_999);
    const before = [r.list.mock.calls.length, r.usage.mock.calls.length];
    const disclosure = screen.getByRole("button", { name: "Usage" });
    act(() => {
      // Native dispatch keeps React's update batched until this act returns.
      disclosure.click();
      vi.advanceTimersByTime(1);
      expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(before);
    });
    await tick(60_000);
    expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(before);
    fireEvent.click(screen.getByRole("button", { name: "Usage" }));
    await tick(0);
    const reopened = [r.list.mock.calls.length, r.usage.mock.calls.length];
    await tick(29_999);
    expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(reopened);
    await tick(1);
    expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(reopened.map((n) => n + 1));
    expect(r.create).not.toHaveBeenCalled();
    expect(r.revoke).not.toHaveBeenCalled();
  });

  it("excludes a collapsed key before commit while another open key keeps polling", async () => {
    const r = reads(true); await expand();
    fireEvent.click(screen.getAllByRole("button", { name: "Usage" })[1]);
    await waitFor(() => expect(r.usage).toHaveBeenCalledTimes(2));
    vi.useFakeTimers();
    fireEvent(document, new Event("visibilitychange")); await tick(0);
    await tick(29_999);
    const listCalls = r.list.mock.calls.length, usageCalls = r.usage.mock.calls.length;
    const firstDisclosure = screen.getAllByRole("button", { name: "Usage" })[0];
    act(() => {
      firstDisclosure.click();
      vi.advanceTimersByTime(1);
      expect(r.list).toHaveBeenCalledTimes(listCalls + 1);
      expect(r.usage.mock.calls.slice(usageCalls)).toEqual([["key-2", 30]]);
    });
    await tick(0);
    expect(r.create).not.toHaveBeenCalled();
    expect(r.revoke).not.toHaveBeenCalled();
  });

  it("coalesces focus/visibility and refreshes both expanded keys, then pauses while hidden", async () => {
    const r = reads(true); await expand();
    fireEvent.click(screen.getAllByRole("button", { name: "Usage" })[1]);
    await waitFor(() => expect(r.usage).toHaveBeenCalledTimes(2));
    let visible = true;
    vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visible ? "visible" : "hidden");
    fireEvent.focus(window);
    fireEvent(document, new Event("visibilitychange"));
    await waitFor(() => expect(r.list).toHaveBeenCalledTimes(2));
    expect(r.usage).toHaveBeenCalledTimes(4);
    vi.useFakeTimers(); visible = false;
    fireEvent(document, new Event("visibilitychange"));
    await tick(60_000);
    expect(r.list).toHaveBeenCalledTimes(2);
    visible = true; fireEvent(document, new Event("visibilitychange")); await tick(0);
    expect(r.list).toHaveBeenCalledTimes(3);
    expect(r.usage).toHaveBeenCalledTimes(6);
    await tick(29_999);
    expect(r.list).toHaveBeenCalledTimes(3);
    await tick(1);
    expect(r.list).toHaveBeenCalledTimes(4);
    expect(r.usage).toHaveBeenCalledTimes(8);
  });

  // TWIN: Android hideAndResumeBeforeRecomposition / Swift testOldPollCannotReadAfterHideResumeOrCollapseReopen.
  it("restarts the deadline when hide and resume arrive before another render", async () => {
    const r = reads(); await expand();
    let visible = true;
    vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visible ? "visible" : "hidden");
    vi.useFakeTimers();
    fireEvent(document, new Event("visibilitychange")); await tick(0);
    await tick(10_000);
    act(() => {
      visible = false; fireEvent(document, new Event("visibilitychange"));
      visible = true; fireEvent(document, new Event("visibilitychange"));
    });
    await tick(0);
    const before = [r.list.mock.calls.length, r.usage.mock.calls.length];
    expect(before).toEqual([3, 3]);
    await tick(29_999);
    expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(before);
    await tick(1);
    expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual([4, 4]);
    expect(r.create).not.toHaveBeenCalled();
    expect(r.revoke).not.toHaveBeenCalled();
  });

  it("stops an expanded screen's polling and event handlers on navigation", async () => {
    const r = reads(); await expand();
    vi.useFakeTimers();
    fireEvent(document, new Event("visibilitychange")); await tick(0);
    const before = [r.list.mock.calls.length, r.usage.mock.calls.length];
    r.unmount();
    await tick(60_000);
    fireEvent.focus(window);
    fireEvent(document, new Event("visibilitychange")); await tick(0);
    expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(before);
  });

  it("removes revoked keys from expanded reads and stops their polling", async () => {
    const r = reads(); await expand();
    r.list.mockResolvedValue([{ ...r.rows[0], revoked_at: "2026-10-25T12:00:00Z" }]);
    fireEvent.click(screen.getByRole("button", { name: "Refresh usage" }));
    await screen.findByRole("button", { name: "Revoked keys (1)" });
    expect(screen.queryByText("1 request in the last 30 days")).toBeNull();
    vi.useFakeTimers();
    const before = [r.list.mock.calls.length, r.usage.mock.calls.length];
    await tick(60_000);
    expect([r.list.mock.calls.length, r.usage.mock.calls.length]).toEqual(before);
  });

  it("refreshes the list on focus/manual with closed Usage without reading usage", async () => {
    const r = reads(); await screen.findByText(/Never used/);
    fireEvent.focus(window);
    await waitFor(() => expect(r.list).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole("button", { name: "Refresh usage" }));
    await waitFor(() => expect(r.list).toHaveBeenCalledTimes(3));
    expect(r.usage).not.toHaveBeenCalled();
  });

  it("shows initial failure with Retry usage, and retains successful data after refresh failure", async () => {
    const r = reads(); r.usage.mockRejectedValue(new NetworkError("offline"));
    fireEvent.click((await screen.findAllByRole("button", { name: "Usage" }))[0]);
    await screen.findByText("Couldn't load usage.");
    expect(screen.queryByText("No requests yet")).toBeNull();
    r.usage.mockResolvedValue({ key_id: minted.id, points: [point] });
    fireEvent.click(screen.getByRole("button", { name: "Retry usage" }));
    await screen.findByText("1 request in the last 30 days");
    r.usage.mockRejectedValue(new NetworkError("offline"));
    fireEvent.click(screen.getByRole("button", { name: "Refresh usage" }));
    await screen.findByText("Couldn't refresh usage. Showing the last successful usage.");
    expect(screen.getByText("1 request in the last 30 days")).toBeTruthy();
  });

  it.each([401, 403])("clears protected retained reads on JSON %i", async (status) => {
    const r = reads(); await expand();
    r.usage.mockRejectedValue(new ApiError(status, "revoked", undefined, true));
    fireEvent.click(screen.getByRole("button", { name: "Refresh usage" }));
    await screen.findByText("Access to API keys was rejected.");
    expect(screen.queryByText("1 request in the last 30 days")).toBeNull();
    expect(screen.queryByText(minted.name)).toBeNull();
  });

  it("coalesces repeated triggers while a usage response is still pending", async () => {
    const r = reads(); await expand();
    let resolve!: (value: Schemas["ApiUsageOut"]) => void;
    r.usage.mockImplementation(() => new Promise((done) => { resolve = done; }));
    fireEvent.focus(window);
    await waitFor(() => expect(r.usage).toHaveBeenCalledTimes(2));
    fireEvent.focus(window);
    fireEvent(document, new Event("visibilitychange"));
    fireEvent.click(screen.getByRole("button", { name: "Refresh usage" }));
    expect(r.usage).toHaveBeenCalledTimes(2);
    expect(r.list).toHaveBeenCalledTimes(2);
    await act(async () => resolve({ key_id: minted.id, points: [point] }));
  });

  // TWIN: Android ApiKeysUsageRefreshTest ↔ Swift ApiKeysUsageRefreshTests deferred reads.
  it("loads a newly expanded key while another key's refresh is pending", async () => {
    const r = reads(true); await expand();
    let resolve!: (value: Schemas["ApiUsageOut"]) => void;
    r.usage.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    fireEvent.focus(window);
    await waitFor(() => expect(r.usage).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getAllByRole("button", { name: "Usage" })[1]);
    await waitFor(() => expect(r.usage).toHaveBeenCalledTimes(3));
    expect(r.usage).toHaveBeenLastCalledWith("key-2", 30);
    await waitFor(() => expect(screen.getAllByText("1 request in the last 30 days")).toHaveLength(2));
    await act(async () => resolve({ key_id: minted.id, points: [{ ...point, requests: 2 }] }));
    await screen.findByText("2 requests in the last 30 days");
    expect(screen.getByText("1 request in the last 30 days")).toBeTruthy();
  });

  it("refreshes after creation while a pre-create list response is pending", async () => {
    const r = reads(); await screen.findByText(/Never used/);
    let resolve!: (value: Schemas["ApiTokenOut"][]) => void;
    r.list.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    fireEvent.focus(window);
    await waitFor(() => expect(r.list).toHaveBeenCalledTimes(2));
    vi.spyOn(api, "apiScopes").mockResolvedValue([]);
    vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
    const created = { ...minted, id: "key-2", name: "New key" };
    r.create.mockResolvedValue(created);
    r.list.mockResolvedValue([...r.rows, { ...created, token: null }]);
    await open();
    fireEvent.click(screen.getByRole("button", { name: "Create key" }));
    await screen.findByText(minted.token!);
    await waitFor(() => expect(r.list).toHaveBeenCalledTimes(3));
    await act(async () => resolve(r.rows));
    fireEvent.click(screen.getByRole("button", { name: "Done — I've saved it" }));
    expect(await screen.findByText("New key")).toBeTruthy();
    expect(r.create).toHaveBeenCalledTimes(1);
    expect(r.usage).not.toHaveBeenCalled();
    expect(r.revoke).not.toHaveBeenCalled();
  });

  it("fences late usage after a new signed-in session", async () => {
    const r = reads();
    let resolve!: (value: Schemas["ApiUsageOut"]) => void;
    r.usage.mockImplementation(() => new Promise((done) => { resolve = done; }));
    fireEvent.click((await screen.findAllByRole("button", { name: "Usage" }))[0]);
    await waitFor(() => expect(r.usage).toHaveBeenCalledTimes(1));
    saveTokens({ access_token: "new-session", refresh_token: "new-refresh", token_type: "bearer" });
    r.list.mockResolvedValue([]); r.changeFamily("family-1");
    await act(async () => resolve({ key_id: minted.id, points: [point] }));
    expect(screen.queryByText("1 request in the last 30 days")).toBeNull();
  });

  it("fences late usage after a family change", async () => {
    const r = reads();
    let resolve!: (value: Schemas["ApiUsageOut"]) => void;
    r.usage.mockImplementation(() => new Promise((done) => { resolve = done; }));
    fireEvent.click((await screen.findAllByRole("button", { name: "Usage" }))[0]);
    await waitFor(() => expect(r.usage).toHaveBeenCalledTimes(1));
    r.list.mockResolvedValue([]); r.changeFamily("family-2");
    await act(async () => resolve({ key_id: minted.id, points: [point] }));
    expect(screen.queryByText("1 request in the last 30 days")).toBeNull();
  });
});

it("sends the unchanged password and trimmed authenticator or recovery code, then clears credentials", async () => {
  const create = mount(true);
  await open(" current-password ", "  abcd-1234  ");
  expect(screen.getByLabelText("Current password")).toHaveProperty("type", "password");
  expect(screen.getByLabelText("Current password")).toHaveProperty("autocomplete", "current-password");
  expect(screen.getByLabelText("Current password").getAttribute("aria-describedby")).toBeNull();
  expect(screen.getByLabelText("Current password").getAttribute("aria-invalid")).toBeNull();
  expect(screen.getByLabelText(factorLabel)).toHaveProperty("autocomplete", "one-time-code");
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByText(minted.token!)).toBeTruthy();
  expect(create).toHaveBeenCalledExactlyOnceWith({
    name: "Home dashboard", family_id: "family-1", scopes: ["read"], read_only: true, expires_in: "90d",
    current_password: "", ...proofOf(" current-password "), totp_code: "abcd-1234",
  });
  fireEvent.click(screen.getByRole("button", { name: "Done — I've saved it" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.queryByText(minted.token!)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Create API key" }));
  expect(await screen.findByLabelText("Current password")).toHaveProperty("value", "");
  expect(screen.getByLabelText("Current password").getAttribute("aria-describedby")).toBeNull();
  expect(screen.getByLabelText("Current password").getAttribute("aria-invalid")).toBeNull();
  expect(await screen.findByLabelText(factorLabel)).toHaveProperty("value", "");
  expect(screen.queryByText(minted.token!)).toBeNull();
});

it("omits the factor field and code when two-factor authentication is off", async () => {
  const create = mount();
  await open();
  expect(screen.queryByLabelText(factorLabel)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  await screen.findByText(minted.token!);
  expect(create).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ current_password: "", ...proofOf("current-password") }));
  expect(create.mock.calls[0][0]).not.toHaveProperty("totp_code");
});

it("keeps every access description visible when Read only or Custom is selected", async () => {
  mount();
  await open();
  const descriptions = [
    /Can look at data, can never change it\. Recommended\./,
    /Can also log readings, doses and events\./,
    /Pick exactly which permissions the key gets\./,
  ];
  for (const description of descriptions) expect(screen.getByText(description)).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: /^Custom…/ }));
  for (const description of descriptions) expect(screen.getByText(description)).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: /^Read only/ }));
  for (const description of descriptions) expect(screen.getByText(description)).toBeTruthy();
});

it("binds a new key to the active family rather than the first family", async () => {
  const create = mount(false, "family-selected");
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  await screen.findByText(minted.token!);
  expect(create).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ family_id: "family-selected" }));
});

it("keeps a shown-once key open through Escape and outside dismissal until Done", async () => {
  mount();
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  await screen.findByText(minted.token!);
  fireEvent.keyDown(document, { key: "Escape" });
  fireEvent.pointerDown(document.body);
  expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect(screen.getByText(minted.token!)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Done — I've saved it" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it.each(["rejected", "unavailable"])("reports a clipboard failure while keeping the key available for manual copying (%s)", async (clipboard) => {
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: clipboard === "unavailable" ? undefined : { writeText: vi.fn().mockRejectedValue(new Error("denied")) } });
  mount();
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  await screen.findByText(minted.token!);
  fireEvent.click(screen.getByRole("button", { name: "Copy API key" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledExactlyOnceWith("Could not copy the API key. Select and copy it manually."));
  expect(screen.getByText(minted.token!)).toBeTruthy();
  expect(screen.getByText(minted.token!).classList.contains("select-all")).toBe(true);
  expect(screen.getByRole("button", { name: "Copy API key" }).querySelector(".lucide-check")).toBeNull();
  expect(toast.success).not.toHaveBeenCalled();
});

it("reports a successful clipboard write and shows the copied tick", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  mount();
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  await screen.findByText(minted.token!);
  const button = screen.getByRole("button", { name: "Copy API key" });
  expect(button.querySelector(".lucide-check")).toBeNull();
  fireEvent.click(button);
  await waitFor(() => expect(toast.success).toHaveBeenCalledExactlyOnceWith("API key copied"));
  expect(writeText).toHaveBeenCalledExactlyOnceWith(minted.token);
  expect(button.querySelector(".lucide-check")).not.toBeNull();
  expect(toast.error).not.toHaveBeenCalled();
});

it.each([
  [400, "current password is incorrect", "That password didn't match."],
  [400, "two-factor code is required", "Enter the 6-digit code from your app or a recovery code."],
  [400, "invalid two-factor code", "Invalid code. Try again."],
  [429, "Too many attempts. Please wait a moment and try again.", "Too many attempts. Try again in 1 minute."],
  [404, "family not found", "family not found"],
  [422, "Field required", "Check the name and options, then try again."],
] as const)("shows the step-up refusal and clears credentials (%s %s)", async (status, detail, message) => {
  const create = mount(true);
  create.mockRejectedValue(new ApiError(status, detail, undefined, true));
  await open("current-password", "123456");
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByText(message)).toBeTruthy();
  expect(screen.getAllByRole("alert")).toHaveLength(1);
  expect(screen.getByRole("alert").textContent).toBe(message);
  expect(screen.getByRole("alert").id).not.toBe("");
  expect(screen.getByLabelText("Current password").getAttribute("aria-describedby")).toBe(screen.getByRole("alert").id);
  expect(screen.getByLabelText("Current password").getAttribute("aria-invalid")).toBe("true");
  expect(toast.error).not.toHaveBeenCalled();
  if (status !== 429) await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("Current password")));
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", status === 429 ? "current-password" : "");
  expect(screen.getByLabelText(factorLabel)).toHaveProperty("value", status === 429 ? "123456" : "");
  expect(screen.getByLabelText("Name")).toHaveProperty("value", "Home dashboard");
  expect(screen.getByRole("button", { name: "Create key" })).toHaveProperty("disabled", true);
  expect(create).toHaveBeenCalledTimes(1);
});

it.each([
  ["a string", { detail: "Field required" }],
  ["a validation array", { detail: [{ loc: ["body", "name"], msg: "Field required", type: "missing" }] }],
] as const)("shows the shared key-create copy for a DossierMD 422 with %s", async (_kind, body) => {
  const createApiToken = api.createApiToken;
  const create = mount();
  create.mockImplementation(createApiToken);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(body), {
    status: 422, headers: { "content-type": "application/json" },
  })));
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Check the name and options, then try again.");
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "");
  expect(create).toHaveBeenCalledTimes(1);
});

it.each([
  new ApiError(422, "Proxy refusal", undefined, false),
  new ApiError(422, "Refusal without response metadata"),
  new ApiError(400, "current password is incorrect", undefined, false),
  new ApiError(400, "invalid two-factor code", undefined, false),
  new ApiError(404, "Proxy not found", undefined, false),
  new ApiError(429, "Proxy rate limit", undefined, false),
])("uses the form fallback for a non-DossierMD refusal (%s)", async (error) => {
  const create = mount();
  create.mockRejectedValue(error);
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", error.status === 429 ? "Too many attempts. Try again in 1 minute." : "Could not create the API key.");
  expect(screen.queryByLabelText(factorLabel)).toBeNull();
  expect(api.twofaStatus).toHaveBeenCalledTimes(1);
});

it.each(["two-factor code is required", "invalid two-factor code"])("reveals the code field and refetches a stale off-status after %s", async (detail) => {
  const create = mount();
  create.mockRejectedValueOnce(new ApiError(400, detail, undefined, true));
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByLabelText(factorLabel)).toHaveProperty("value", "");
  await waitFor(() => expect(api.twofaStatus).toHaveBeenCalledTimes(2));
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "");
  expect(screen.getByRole("button", { name: "Create key" })).toHaveProperty("disabled", true);
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "new-password" } });
  fireEvent.change(screen.getByLabelText(factorLabel), { target: { value: "recovery-code" } });
  await waitFor(() => expect(screen.getByRole("button", { name: "Create key" })).toHaveProperty("disabled", false));
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  await screen.findByText(minted.token!);
  expect(create).toHaveBeenLastCalledWith(expect.objectContaining({ current_password: "", ...proofOf("new-password"), totp_code: "recovery-code" }));
});

it.each([
  ["an empty non-JSON", "", "text/html", "Could not create the API key."],
  ["a whitespace-only JSON", JSON.stringify({ detail: "   " }), "application/json", "Could not create the API key."],
] as const)("announces %s 400 refusal and returns focus to the cleared password", async (_kind, body, contentType, message) => {
  const createApiToken = api.createApiToken;
  const create = mount(true);
  create.mockImplementation(createApiToken);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(body, {
    status: 400, statusText: "", headers: { "content-type": contentType },
  })));
  await open("current-password", "123456");
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  const alert = await screen.findByRole("alert");
  expect(screen.getAllByRole("alert")).toHaveLength(1);
  expect(alert.textContent).toBe(message);
  expect(alert.id).not.toBe("");
  const password = screen.getByLabelText("Current password");
  expect(password.getAttribute("aria-describedby")).toBe(alert.id);
  expect(password.getAttribute("aria-invalid")).toBe("true");
  expect(password).toHaveProperty("value", "");
  await waitFor(() => expect(document.activeElement).toBe(password));
  expect(screen.getByLabelText(factorLabel)).toHaveProperty("value", "");
  expect(screen.getByLabelText("Name")).toHaveProperty("value", "Home dashboard");
  expect(screen.getByRole("button", { name: "Create key" })).toHaveProperty("disabled", true);
  expect(toast.error).not.toHaveBeenCalled();
  expect(create).toHaveBeenCalledTimes(1);
});

it.each([new NetworkError(), new ApiError(503, "proxy")])("keeps an unknown create outcome truthful without replaying (%s)", async (error) => {
  const create = mount();
  create.mockRejectedValue(error);
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByText(UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "");
  expect(create).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(api.listApiTokens).toHaveBeenCalledTimes(2));
});

it.each(["html502", "transportTimeout"])("keeps an unconfirmed API-key outcome on the actual %s wire path without replaying", async (kind) => {
  const createApiToken = api.createApiToken;
  const create = mount();
  create.mockImplementation(createApiToken);
  const fetch = vi.fn();
  if (kind === "html502") fetch.mockResolvedValue(new Response("<html>Proxy unavailable</html>", {
    status: 502, headers: { "content-type": "text/html" },
  }));
  else fetch.mockRejectedValue(new DOMException("Synthetic dispatched timeout", "TimeoutError"));
  vi.stubGlobal("fetch", fetch);
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", UNCONFIRMED_WRITE_MESSAGE);
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "");
  expect(create).toHaveBeenCalledTimes(1);
  expect(fetch).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(api.listApiTokens).toHaveBeenCalledTimes(2));
});

it("blocks creation until two-factor status has been checked and allows retrying that read", async () => {
  const create = mount();
  vi.mocked(api.twofaStatus).mockRejectedValue(new NetworkError());
  fireEvent.click(await screen.findByRole("button", { name: "Create API key" }));
  expect(await screen.findByText("Two-factor status couldn't be checked. Connect to the internet and try again.")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Home dashboard" } });
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "current-password" } });
  expect(screen.getByRole("button", { name: "Create key" })).toHaveProperty("disabled", true);
  await act(async () => { fireEvent.submit(screen.getByLabelText("Name").closest("form")!); });
  expect(create).not.toHaveBeenCalled();
  vi.mocked(api.twofaStatus).mockResolvedValue({ enabled: true, recovery_acknowledged: false, recovery_codes_remaining: 10, has_passkey: false });
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByLabelText(factorLabel)).toBeTruthy();
});

it("sends one forced submit and keeps the dialog open while creation has no response", async () => {
  const create = mount();
  create.mockReturnValue(new Promise(() => {}));
  await open();
  const form = screen.getByLabelText("Name").closest("form")!;
  fireEvent.submit(form);
  fireEvent.submit(form);
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  fireEvent.keyDown(document, { key: "Escape" });
  fireEvent.pointerDown(document.body);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "current-password");
  expect(create).toHaveBeenCalledTimes(1);
});

it("treats a 200 response without the shown-once token as unconfirmed", async () => {
  const createApiToken = api.createApiToken;
  const create = mount();
  create.mockImplementation(createApiToken);
  const receipt = { ...minted };
  delete receipt.token;
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(receipt), {
    status: 200, headers: { "content-type": "application/json" },
  })));
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", UNCONFIRMED_WRITE_MESSAGE);
  expect(screen.queryByText(minted.token!)).toBeNull();
  expect(screen.queryByRole("button", { name: "Done — I've saved it" })).toBeNull();
  expect(screen.getByLabelText("Current password")).toHaveProperty("value", "");
  expect(create).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(api.listApiTokens).toHaveBeenCalledTimes(2));
});

it("bounds PAT creation at the security-form deadline and sends no idempotency key", async () => {
  const deadline = vi.spyOn(AbortSignal, "timeout");
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify(minted), {
    status: 201, headers: { "content-type": "application/json" },
  }));
  vi.stubGlobal("fetch", fetch);
  await api.createApiToken({ name: "Home dashboard", current_password: "", ...proofOf("current-password"), scopes: ["read"], read_only: true, expires_in: "90d", totp_code: "123456" });
  const [url, request] = fetch.mock.calls[0];
  expect(url).toMatch(/\/me\/api-tokens$/);
  expect(JSON.parse(request.body)).toEqual(expect.objectContaining({ current_password: "", ...proofOf("current-password"), totp_code: "123456" }));
  expect(new Headers(request.headers).has("Idempotency-Key")).toBe(false);
  expect(deadline).toHaveBeenCalledWith(FORM_WRITE_TIMEOUT_MS);
});


describe("API-key creation wire contract", () => {
  const token = {
    id: "key-1", family_id: "family-1", name: "Weight script", last_four: "1234",
    scopes: ["measurements:read"], read_only: true, created_at: "2026-10-11T12:00:00Z",
    last_used_at: null, expires_at: "2027-01-09T12:00:00Z", revoked_at: null,
    token: "dmk_shown_once",
  };
  let enabled = false;
  let statusUnavailable = false;
  let createStatus = 200;
  let fetchMock: ReturnType<typeof vi.fn>;

  function response(status: number, body: unknown) {
    return new Response(JSON.stringify(body), {
      status, headers: { "content-type": "application/json" },
    });
  }

  beforeEach(async () => {
    enabled = false;
    statusUnavailable = false;
    createStatus = 200;
    await saveTokens({ access_token: "access", refresh_token: "refresh", token_type: "bearer" });
    fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/auth/2fa/status")) {
        return statusUnavailable
          ? response(503, { detail: "unavailable" })
          : response(200, { enabled, recovery_acknowledged: false, recovery_codes_remaining: enabled ? 10 : 0, has_passkey: false });
      }
      if (url.endsWith("/me/api-tokens/scopes")) return response(200, []);
      if (url.endsWith("/me/api-tokens") && init?.method === "POST") {
        return response(createStatus, createStatus === 200 ? token : { detail: "current password is incorrect" });
      }
      if (url.endsWith("/me/api-tokens")) return response(200, []);
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    cleanup();
    clearTokens();
    vi.unstubAllGlobals();
  });

  async function openDialog() {
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })}><MemoryRouter><UnitContext.Provider value={{ units: [{ ...demoUnit, id: "family-1" }], activeUnit: { ...demoUnit, id: "family-1" }, setActiveUnitId: () => {} }}><DeveloperPage /></UnitContext.Provider></MemoryRouter></QueryClientProvider>);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Create API key" }));
    await user.type(screen.getByLabelText("Name"), " Weight script ");
    return user;
  }

  function creates() {
    return fetchMock.mock.calls.filter(([, init]) => init?.method === "POST");
  }

  it.each([false, true])("API token creation requires password and any enabled second factor (%s)", async (twofaEnabled) => {
    enabled = twofaEnabled;
    const user = await openDialog();
    const submit = screen.getByRole("button", { name: "Create key" });
    expect(submit).toHaveProperty("disabled", true);
    expect(creates()).toHaveLength(0);
    expect(screen.getByText("Confirm with your current password.")).toBeTruthy();
    await user.type(screen.getByLabelText("Current password"), " current password ");
    if (enabled) {
      expect(submit).toHaveProperty("disabled", true);
      expect(screen.getByText("Enter a code from your authenticator app or a recovery code.")).toBeTruthy();
      await user.type(screen.getByLabelText("Two-factor or recovery code"), " RECOVERY-CODE ");
    } else expect(screen.queryByLabelText("Two-factor or recovery code")).toBeNull();
    await user.click(submit);
    await screen.findByText("dmk_shown_once");
    expect(creates()).toHaveLength(1);
    expect(JSON.parse(creates()[0][1].body as string)).toEqual({
      name: "Weight script", family_id: "family-1", scopes: ["read"], read_only: true, expires_in: "90d",
      current_password: "", ...proofOf(" current password "), ...(enabled ? { totp_code: "RECOVERY-CODE" } : {}),
    });
    expect(screen.queryByLabelText("Current password")).toBeNull();
  });

  it("API token creation sends explicit null only when Never is selected", async () => {
    const user = await openDialog();
    await user.type(screen.getByLabelText("Current password"), "current password");
    await user.click(screen.getByRole("button", { name: "Advanced options" }));
    expect(screen.getByLabelText("Expires")).toHaveProperty("value", "90d");
    await user.selectOptions(screen.getByLabelText("Expires"), "never");
    await user.click(screen.getByRole("button", { name: "Create key" }));
    await screen.findByText("dmk_shown_once");
    expect(JSON.parse(creates()[0][1].body as string).expires_in).toBeNull();
  });

  it("a refused API token creation keeps the confirmation form and displays the backend error", async () => {
    createStatus = 400;
    const user = await openDialog();
    await user.type(screen.getByLabelText("Current password"), "wrong password");
    await user.click(screen.getByRole("button", { name: "Create key" }));
    expect((await screen.findByRole("alert")).textContent).toBe("That password didn't match.");
    expect(screen.getByLabelText("Name")).toHaveProperty("value", " Weight script ");
    expect(screen.queryByText("dmk_shown_once")).toBeNull();
  });

  it("closing API token creation clears credentials and restores the 90-day expiry", async () => {
    enabled = true;
    const user = await openDialog();
    await user.type(screen.getByLabelText("Current password"), "current password");
    await user.type(await screen.findByLabelText("Two-factor or recovery code"), "123456");
    await user.click(screen.getByRole("button", { name: "Advanced options" }));
    await user.selectOptions(screen.getByLabelText("Expires"), "never");
    await user.click(screen.getByRole("button", { name: "Close" }));
    await user.click(screen.getByRole("button", { name: "Create API key" }));
    expect(screen.getByLabelText("Current password")).toHaveProperty("value", "");
    expect(screen.getByLabelText("Two-factor or recovery code")).toHaveProperty("value", "");
    await user.click(screen.getByRole("button", { name: "Advanced options" }));
    expect(screen.getByLabelText("Expires")).toHaveProperty("value", "90d");
    expect(creates()).toHaveLength(0);
  });

  it("API token creation blocks submission until the second-factor status can be checked", async () => {
    statusUnavailable = true;
    const user = await openDialog();
    await user.type(screen.getByLabelText("Current password"), "current password");
    await screen.findByRole("alert");
    expect(screen.getByRole("button", { name: "Create key" })).toHaveProperty("disabled", true);
    statusUnavailable = false;
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Create key" })).toHaveProperty("disabled", false));
  });

});

it("does not reveal a late API key after the active family changes", async () => {
  vi.spyOn(api, "listApiTokens").mockResolvedValue([]);
  vi.spyOn(api, "apiScopes").mockResolvedValue([]);
  vi.spyOn(api, "twofaStatus").mockResolvedValue({ enabled: false, recovery_acknowledged: false, recovery_codes_remaining: 0, has_passkey: false });
  let resolve!: (result: Schemas["ApiTokenOut"]) => void;
  const create = vi.spyOn(api, "createApiToken").mockImplementation(() => new Promise((done) => { resolve = done; }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const app = (id: string) => <QueryClientProvider client={client}><MemoryRouter>
    <UnitContext.Provider value={{ units: [{ ...demoUnit, id }], activeUnit: { ...demoUnit, id }, setActiveUnitId: () => {} }}>
      <DeveloperPage />
    </UnitContext.Provider>
  </MemoryRouter></QueryClientProvider>;
  const view = render(app("family-1"));
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Create key" }));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  view.rerender(app("family-2"));
  await act(async () => resolve(minted));
  expect(screen.queryByText(minted.token!)).toBeNull();
});

it("links to the credential-free static API reference independently of API transport", () => {
  mount();
  const link = screen.getByRole("link", { name: "API reference" });
  expect(link.getAttribute("href")).toBe("https://docs.dossiermd.com/reference/api/dossiermd-api");
  expect(link.getAttribute("target")).toBe("_blank");
  expect(link.getAttribute("rel")).toBe("noreferrer");
  expect(document.querySelector('a[href*="/api/api/v1"]')).toBeNull();
});

it("keeps listing and revoking available with public_api off", async () => {
  policy.allowed = false;
  const revoke = vi.spyOn(api, "revokeApiToken").mockResolvedValue(undefined);
  const create = mount(false, "family-1", [minted]);
  expect(await screen.findByRole("button", { name: "Revoke" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Create API key" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Revoke" }));
  fireEvent.click(screen.getByRole("button", { name: "Revoke key" }));
  await waitFor(() => expect(revoke).toHaveBeenCalled());
  expect(create).not.toHaveBeenCalled();
});
