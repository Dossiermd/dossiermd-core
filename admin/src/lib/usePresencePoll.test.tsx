import { act, cleanup, fireEvent, render, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ObservabilityPage } from "@/pages/ObservabilityPage";
import { QUIET_LIMIT_MS, usePresencePoll } from "./usePresencePoll";

// A poll that meets an expired access token refreshes the operator session and renews its idle
// deadline, so no console poll may keep an unattended tab signed in.

const never = () => new Promise<never>(() => {});
const mocks = vi.hoisted(() => ({
  api: {
    observability: vi.fn(),
    observabilityHistory: vi.fn(),
    observabilityGrowth: vi.fn(),
    apiUsage: vi.fn(),
  },
}));
vi.mock("@/lib/api", () => ({ api: mocks.api, ApiError: class extends Error {} }));
vi.mock("@/components/AdminShell", () => ({ PageHeader: () => <h1>Page</h1> }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ admin: { id: "a1", role: "support" } }) }));

const minutes = (count: number) => act(() => vi.advanceTimersByTimeAsync(count * 60_000));
const seconds = (count: number) => act(() => vi.advanceTimersByTimeAsync(count * 1000));
let hidden = false;

beforeEach(() => {
  vi.useFakeTimers();
  hidden = false;
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  for (const fn of Object.values(mocks.api)) fn.mockImplementation(never);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.clearAllMocks();
});

it("polls while someone is there, pauses after the quiet limit and resumes on input", async () => {
  const poll = vi.fn();
  const { result } = renderHook(() => usePresencePoll(poll, 60_000));
  await minutes(4);
  expect(poll).toHaveBeenCalledTimes(4);
  await minutes(1); // the 5th tick meets the quiet limit
  expect(poll).toHaveBeenCalledTimes(4);
  expect(result.current.paused).toBe(true);
  await minutes(60);
  expect(poll).toHaveBeenCalledTimes(4);
  fireEvent.keyDown(window);
  expect(poll).toHaveBeenCalledTimes(5);
  expect(result.current.paused).toBe(false);
  await minutes(1);
  expect(poll).toHaveBeenCalledTimes(6);
  expect(QUIET_LIMIT_MS).toBe(5 * 60_000);
});

it("does not poll a hidden tab, and only catches up on return when asked to", async () => {
  const plain = vi.fn();
  const catchUp = vi.fn();
  renderHook(() => usePresencePoll(plain, 10_000));
  renderHook(() => usePresencePoll(catchUp, 10_000, { resumeOnVisible: true }));
  hidden = true;
  await seconds(30);
  expect(plain).not.toHaveBeenCalled();
  expect(catchUp).not.toHaveBeenCalled();
  hidden = false;
  fireEvent(document, new Event("visibilitychange"));
  expect(plain).not.toHaveBeenCalled();
  expect(catchUp).toHaveBeenCalledTimes(1);
});

it("stops entirely when disabled", async () => {
  const poll = vi.fn();
  renderHook(() => usePresencePoll(poll, 1000, { enabled: false }));
  await seconds(10);
  fireEvent.pointerDown(window);
  expect(poll).not.toHaveBeenCalled();
});

it("Observability stops calling the API after five quiet minutes, and input resumes it", async () => {
  render(<ObservabilityPage />);
  await seconds(0);
  expect(mocks.api.observability).toHaveBeenCalledTimes(1); // the mount read
  await minutes(4);
  const before = mocks.api.observability.mock.calls.length;
  expect(before).toBeGreaterThan(1); // 10 s refresh while someone is there
  await minutes(2);
  const quiet = mocks.api.observability.mock.calls.length;
  await minutes(60);
  expect(mocks.api.observability).toHaveBeenCalledTimes(quiet);
  expect(mocks.api.observabilityHistory).toHaveBeenCalledTimes(quiet);
  fireEvent.pointerMove(window);
  await seconds(0);
  expect(mocks.api.observability).toHaveBeenCalledTimes(quiet + 1);
});
