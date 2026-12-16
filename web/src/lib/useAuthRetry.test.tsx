import { act, render, renderHook, screen } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { useAuthRetry } from "./useAuthRetry";
import { clearTokens } from "./api";
import { establishSession as saveTokens } from "./browserSession.apiTestSupport";

afterEach(() => { vi.useRealTimers(); clearTokens(); });

const limited = () => ({ status: 429, retryAfterSeconds: 120, retryDeadlineEpochSeconds: Date.now() / 1000 + 120 });

it("keeps each action's deadline until explicit retry without submitting anything", () => {
  vi.useFakeTimers();
  vi.setSystemTime("2026-01-01T00:00:00Z");
  const { result, rerender } = renderHook(() => useAuthRetry());
  act(() => { result.current.record("password", limited()); });
  expect(result.current.message("password")).toBe("Too many attempts. Try again in 2 minutes.");
  expect(result.current.canRetry("password")).toBe(false);
  expect(result.current.canRetry("passkey")).toBe(true);
  rerender();
  expect(result.current.canRetry("password")).toBe(false);
  act(() => vi.advanceTimersByTime(119_001));
  expect(result.current.canRetry("password")).toBe(false);
  expect(result.current.message("password")).toBe("Too many attempts. Try again in 1 second.");
  act(() => vi.advanceTimersByTime(999));
  expect(result.current.canRetry("password")).toBe(true);
  expect(result.current.label("password", "Sign in")).toBe("Retry");
  act(() => result.current.clear("password"));
  expect(result.current.label("password", "Sign in")).toBe("Sign in");
});

it("resets waits on owner changes and ignores late prior-owner failures", () => {
  const { result, rerender } = renderHook(({ owner }) => useAuthRetry(owner), { initialProps: { owner: "first" } });
  const priorRecord = result.current.record;
  act(() => { result.current.record("confirm", limited()); });
  rerender({ owner: "second" });
  expect(result.current.canRetry("confirm")).toBe(true);
  act(() => { priorRecord("confirm", limited()); });
  expect(result.current.canRetry("confirm")).toBe(true);
});

it("clears an explicit flow's waits when its session owner changes", async () => {
  const { result, rerender } = renderHook(() => useAuthRetry("same-flow"));
  const record = result.current.record;
  act(() => { result.current.record("confirm", limited()); });
  await act(async () => { await saveTokens({ access_token: "next-access", refresh_token: "next-refresh", token_type: "bearer" }); });
  rerender();
  expect(result.current.canRetry("confirm")).toBe(true);
  act(() => { record("confirm", limited()); });
  expect(result.current.canRetry("confirm")).toBe(true);
});

it.each(["owner", "session"])("an old clear cannot remove a new %s's wait", async (change) => {
  const { result, rerender } = renderHook(({ owner }) => useAuthRetry(owner), { initialProps: { owner: "first" } });
  const clear = result.current.clear;
  if (change === "session") {
    await act(async () => { await saveTokens({ access_token: "new-access", refresh_token: "new-refresh", token_type: "bearer" }); });
    rerender({ owner: "first" });
  } else rerender({ owner: "second" });
  act(() => { result.current.record("confirm", limited()); });
  act(() => clear("confirm"));
  expect(result.current.canRetry("confirm")).toBe(false);
  expect(result.current.message("confirm")).toBe("Too many attempts. Try again in 2 minutes.");
});

it("does not shorten the ordinary wait when an owner attempt has a shorter refusal", () => {
  vi.useFakeTimers();
  const { result } = renderHook(() => useAuthRetry());
  act(() => result.current.record("password", limited()));
  act(() => result.current.record("password", { status: 429, retryAfterSeconds: 5 }));
  act(() => vi.advanceTimersByTime(5_000));
  expect(result.current.canRetry("password")).toBe(false);
  expect(result.current.message("password")).toBe("Too many attempts. Try again in 2 minutes.");
});

// The daily person limit keeps its own sentence, with the receipt-anchored wait.
it("shows the person-creation limit before its wait, never 'Too many attempts'", () => {
  vi.useFakeTimers();
  vi.setSystemTime("2026-01-01T00:00:00Z");
  const { result } = renderHook(() => useAuthRetry());
  act(() => { result.current.record("confirm", { ...limited(), detail: { code: "person_creation_limit", message: "x" } }); });
  expect(result.current.message("confirm")).toBe("You have reached today's limit of 20 new people. Try again in 2 minutes.");
  act(() => { result.current.record("confirm", limited()); });
  expect(result.current.message("confirm")).toBe("Too many attempts. Try again in 2 minutes.");
});

it("redraws when the deadline passes between a render and its timer effect", async () => {
  // A loaded runner can let a deadline pass after the render (still waiting) but before the timer
  // effect, which then saw nothing pending and the button stayed disabled for good.
  let clock = Date.parse("2026-01-01T00:00:00Z");
  const now = vi.spyOn(Date, "now").mockImplementation(() => clock);
  let jump = false;
  let record: ReturnType<typeof useAuthRetry>["record"] | undefined;
  function Probe() {
    const retry = useAuthRetry("probe");
    record = retry.record;
    useLayoutEffect(() => { if (jump) { jump = false; clock += 2_000; } });
    return <span>{retry.label("send", "Send")}</span>;
  }
  try {
    render(<Probe />);
    jump = true;
    act(() => { record!("send", { status: 429, retryAfterSeconds: 1, retryDeadlineEpochSeconds: clock / 1000 + 1 }); });
    expect(await screen.findByText("Retry")).toBeTruthy();
  } finally {
    now.mockRestore();
  }
});
