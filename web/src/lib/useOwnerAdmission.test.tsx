import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
vi.unmock("@/lib/api");
import { api, ApiError, clearTokens } from "./api";
import { useOwnerAdmission } from "./useOwnerAdmission";

afterEach(() => { clearTokens(); vi.restoreAllMocks(); });
it("serializes duplicate exchange taps and discards a cancelled late grant", async () => {
  let resolve!: (value: { attempt_grant: string; expires_in: 300 }) => void;
  const exchange = vi.spyOn(api, "exchangeSigninLink").mockImplementation(() => new Promise(done => { resolve = done; }));
  const { result } = renderHook(() => useOwnerAdmission("a@example.com", "primary"));
  let first!: Promise<void>;
  act(() => { first = result.current.exchange("00000000000000000000000001"); void result.current.exchange("00000000000000000000000001"); });
  expect(exchange).toHaveBeenCalledTimes(1);
  act(() => result.current.clear());
  await act(async () => { resolve({ attempt_grant: "stale", expires_in: 300 }); await first; });
  expect(result.current.ready).toBe(false);
  expect(result.current.take()).toBeUndefined();
});
it.each(["account", "dialog", "session"])("discards a late exchange after changing the %s", async kind => {
  let resolve!: (value: { attempt_grant: string; expires_in: 300 }) => void;
  vi.spyOn(api, "exchangeSigninLink").mockImplementation(() => new Promise(done => { resolve = done; }));
  const { result, rerender } = renderHook(({ email, flow }) => useOwnerAdmission(email, "reauth", flow), { initialProps: { email: "a@example.com", flow: "first" } });
  let work!: Promise<void>;
  act(() => { work = result.current.exchange("00000000000000000000000001"); });
  if (kind === "session") act(() => clearTokens());
  else rerender({ email: kind === "account" ? "b@example.com" : "a@example.com", flow: kind === "dialog" ? "second" : "first" });
  await act(async () => { resolve({ attempt_grant: "stale", expires_in: 300 }); await work; });
  expect(result.current.ready).toBe(false);
});
it("preserves nonproof form input and waits without automatically resending", async () => {
  vi.useFakeTimers();
  const request = vi.spyOn(api, "requestSigninLink").mockRejectedValue(new ApiError(429, "limit"));
  const { result } = renderHook(() => useOwnerAdmission("a@example.com", "primary"));
  await act(async () => result.current.request());
  expect(result.current.retry.canRetry("mail")).toBe(false);
  await act(async () => vi.advanceTimersByTimeAsync(60_000));
  expect(request).toHaveBeenCalledTimes(1);
  expect(result.current.retry.canRetry("mail")).toBe(true);
  vi.useRealTimers();
});

it("keeps an explicit landing handoff through StrictMode setup and still consumes it once", async () => {
  const { StrictMode } = await import("react");
  const { OwnerAdmission } = await import("./ownerAdmission");
  const { handoffOwnerAdmission } = await import("./useOwnerAdmission");
  const admission = new OwnerAdmission();
  admission.accept(admission.begin()!, { attempt_grant: "landing-grant", expires_in: 300 });
  handoffOwnerAdmission("a@example.com", "primary", admission);
  const { result } = renderHook(() => useOwnerAdmission("a@example.com", "primary"), { wrapper: ({ children }) => <StrictMode>{children}</StrictMode> });
  await act(async () => {});
  expect(result.current.ready).toBe(true);
  act(() => { expect(result.current.take()?.attempt_grant).toBe("landing-grant"); });
  expect(result.current.ready).toBe(false);
});

it("keeps the landing grant while the same-session recipient opens its reauth dialog", async () => {
  const { OwnerAdmission } = await import("./ownerAdmission");
  const { handoffOwnerAdmission } = await import("./useOwnerAdmission");
  const admission = new OwnerAdmission();
  admission.accept(admission.begin()!, { attempt_grant: "landing-grant", expires_in: 300 });
  handoffOwnerAdmission("a@example.com", "reauth", admission);
  const { result, rerender } = renderHook(({ open }) => useOwnerAdmission("a@example.com", "reauth", open), { initialProps: { open: false } });
  rerender({ open: true });
  act(() => { expect(result.current.take()?.attempt_grant).toBe("landing-grant"); });
});

it.each(["consumed", "expired"])("accepts a new pasted code after the landing grant is %s", async state => {
  const { OwnerAdmission } = await import("./ownerAdmission");
  const { handoffOwnerAdmission } = await import("./useOwnerAdmission");
  const admission = new OwnerAdmission();
  admission.accept(admission.begin()!, { attempt_grant: "old-landing-grant", expires_in: 300 });
  handoffOwnerAdmission("a@example.com", "primary", admission);
  const { result } = renderHook(() => useOwnerAdmission("a@example.com", "primary"));
  if (state === "consumed") act(() => { result.current.take(); });
  else vi.spyOn(Date, "now").mockReturnValue(Date.now() + 301_000);
  vi.spyOn(api, "exchangeSigninLink").mockResolvedValue({ attempt_grant: "new-code-grant", expires_in: 300 });
  await act(async () => result.current.exchange("00000000000000000000000001"));
  expect(result.current.ready).toBe(true);
  act(() => { expect(result.current.take()?.attempt_grant).toBe("new-code-grant"); });
});

it("drops a landing grant when its last recipient leaves the flow", async () => {
  const { OwnerAdmission } = await import("./ownerAdmission");
  const { handoffOwnerAdmission } = await import("./useOwnerAdmission");
  const admission = new OwnerAdmission();
  admission.accept(admission.begin()!, { attempt_grant: "abandoned-grant", expires_in: 300 });
  handoffOwnerAdmission("a@example.com", "primary", admission);
  const view = renderHook(() => useOwnerAdmission("a@example.com", "primary"));
  view.unmount();
  await act(async () => {});
  const next = renderHook(() => useOwnerAdmission("a@example.com", "primary"));
  expect(next.result.current.ready).toBe(false);
});
