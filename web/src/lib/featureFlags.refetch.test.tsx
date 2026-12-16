import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, sessionEpoch } from "./api";
import { FeatureFlagProvider, useOperatorFlag } from "./featureFlags";

const owner = { user: "user-1", family: "family-1" };
const clients: QueryClient[] = [];
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: owner.user } }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: owner.family } }) }));
function Flags() {
  const flag = useOperatorFlag();
  return <output>{flag("medications") ? "enabled" : "disabled"}</output>;
}
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  clients.push(client);
  const tree = () => <QueryClientProvider client={client}><FeatureFlagProvider><Flags /></FeatureFlagProvider></QueryClientProvider>;
  const mounted = render(tree());
  return { client, rerender: () => mounted.rerender(tree()) };
}
function deferred() {
  let resolve!: (flags: Record<string, boolean>) => void;
  const promise = new Promise<Record<string, boolean>>(r => { resolve = r; });
  return { promise, resolve };
}
beforeEach(() => { owner.user = "user-1"; owner.family = "family-1"; });
afterEach(() => {
  cleanup();
  for (const client of clients.splice(0)) { void client.cancelQueries(); client.clear(); }
  vi.restoreAllMocks();
});

it("keeps confirmed same-scope flags during refetch until a resolved false", async () => {
  const pending = deferred();
  vi.spyOn(api, "featureFlags").mockResolvedValueOnce({ medications: true }).mockReturnValueOnce(pending.promise);
  const { client } = mount();
  expect(await screen.findByText("enabled")).toBeTruthy();
  let refetch!: Promise<void>;
  act(() => { refetch = client.invalidateQueries({ queryKey: ["feature-flags"] }); });
  await waitFor(() => expect(client.isFetching()).toBe(1));
  expect(screen.getByText("enabled")).toBeTruthy();
  await act(async () => { pending.resolve({ medications: false }); await refetch; });
  expect(await screen.findByText("disabled")).toBeTruthy();
});

it.each(["user", "family"] as const)("never inherits a confirmed map across a %s change", async key => {
  const pending = deferred();
  vi.spyOn(api, "featureFlags").mockResolvedValueOnce({ medications: true }).mockReturnValueOnce(pending.promise);
  const { rerender } = mount();
  await screen.findByText("enabled");
  owner[key] = "other";
  rerender();
  expect(screen.getByText("disabled")).toBeTruthy();
  await act(async () => pending.resolve({ medications: false }));
  expect(screen.getByText("disabled")).toBeTruthy();
});

it("keeps an unresolved or failed first read disabled", async () => {
  const read = vi.spyOn(api, "featureFlags").mockRejectedValue(new Error("Unavailable"));
  const { client } = mount();
  expect(screen.getByText("disabled")).toBeTruthy();
  await waitFor(() => expect(client.getQueryState(["feature-flags", owner.user, sessionEpoch(), owner.family])?.status).toBe("error"));
  expect(read).toHaveBeenCalledTimes(1);
  expect(screen.getByText("disabled")).toBeTruthy();
});
