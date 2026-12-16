import { describe, expect, it, vi } from "vitest";
import { FeatureVisibilityQueue, SettingsSaveState, withFeatureVisibility } from "./settingsSave";

describe("SettingsSaveState (Android/iOS twins)", () => {
  it("rejects an obsolete receipt and keeps the failed attempt for retry", () => {
    const state = new SettingsSaveState("metric");
    const old = state.begin("imperial");
    const latest = state.begin("metric");
    state.succeed(old, "imperial");
    expect(state.phase).toBe("saving");
    state.fail(latest);
    expect(state.confirmed).toBe("imperial");
    expect(state.attempted).toBe("metric");
    expect(state.phase).toBe("failed");
    state.retire();
    state.succeed(latest, "metric");
    expect(state.phase).toBe("idle");
    expect(state.attempted).toBeNull();
    expect(() => state.begin("metric")).toThrow();
  });
  it("never regresses confirmed when receipts arrive in reverse order", () => {
    const state = new SettingsSaveState("auto");
    const first = state.begin("mdy");
    const second = state.begin("ymd");
    state.succeed(second, "ymd");
    state.succeed(first, "mdy");
    state.fail(first);
    expect(state.confirmed).toBe("ymd");
    expect(state.phase).toBe("saved");
  });
  it("keeps the queued second choice when the first fails", () => {
    const state = new SettingsSaveState(false);
    const first = state.begin(true);
    const second = state.begin(false);
    state.fail(first);
    expect(state.phase).toBe("saving");
    state.succeed(second, false);
    expect(state.phase).toBe("saved");
    expect(state.confirmed).toBe(false);
  });
  it("reconciles authority without clearing pending or failed attempts", () => {
    const state = new SettingsSaveState("auto");
    const request = state.begin("mdy");
    state.reconcile("dmy");
    expect(state.attempted).toBe("mdy");
    state.fail(request);
    state.reconcile("ymd");
    expect(state.phase).toBe("failed");
    expect(state.confirmed).toBe("ymd");
    expect(state.attempted).toBe("mdy");
    state.retire();
    state.reconcile("long");
    expect(state.confirmed).toBe("ymd");
  });
});

it("changes only the requested hidden key and preserves unknown keys/order", () => {
  const before = ["cycle", "future_key", "journal"];
  expect(withFeatureVisibility(before, "cycle", true)).toEqual(["future_key", "journal"]);
  expect(withFeatureVisibility(before, "sleep", false)).toEqual([...before, "sleep"]);
  expect(withFeatureVisibility(before, "cycle", false)).toEqual(before);
  expect(before).toEqual(["cycle", "future_key", "journal"]);
});

function fixture() {
  let hidden = ["cycle", "journal", "future_key"];
  const io = {
    current: vi.fn(() => true),
    allowed: vi.fn(() => true),
    read: vi.fn(async () => [...hidden]),
    patch: vi.fn(async (next: string[]) => { hidden = next; return [...hidden]; }),
  };
  return { io, queue: new FeatureVisibilityQueue(io) };
}

it("serializes two different feature intents through confirmed lists", async () => {
  const { io, queue } = fixture();
  let finish!: () => void;
  const gate = new Promise<void>(resolve => { finish = resolve; });
  const patch = io.patch.getMockImplementation()!;
  io.patch.mockImplementationOnce(async next => { await gate; return patch(next); });
  const cycle = queue.set("cycle", true);
  const journal = queue.set("journal", true);
  await vi.waitFor(() => expect(io.patch).toHaveBeenCalledTimes(1));
  expect(io.patch.mock.calls[0][0]).toEqual(["journal", "future_key"]);
  finish();
  await expect(cycle).resolves.toBe(true);
  await expect(journal).resolves.toBe(true);
  expect(io.patch.mock.calls[1][0]).toEqual(["future_key"]);
  expect(io.read).toHaveBeenCalledTimes(2);
});

it("requires a successful fresh read after an uncertain write", async () => {
  const { io, queue } = fixture();
  io.patch.mockRejectedValueOnce(new Error("lost reply"));
  await expect(queue.set("cycle", true)).rejects.toThrow("lost reply");
  io.read.mockRejectedValueOnce(new Error("offline"));
  await expect(queue.set("journal", true)).rejects.toThrow("offline");
  expect(io.patch).toHaveBeenCalledTimes(1);
  await expect(queue.set("journal", true)).resolves.toBe(true);
});

it("retires queued intents and rechecks current authority at dispatch", async () => {
  const { io, queue } = fixture();
  const retired = queue.set("cycle", true);
  queue.retire();
  await expect(retired).rejects.toThrow("retired");
  expect(io.read).not.toHaveBeenCalled();
  const live = fixture();
  const refused = live.queue.set("cycle", true);
  live.io.allowed.mockReturnValue(false);
  await expect(refused).rejects.toThrow("unavailable");
  expect(live.io.patch).not.toHaveBeenCalled();
});

it("rejects an unconfirmed field and does not patch an already confirmed choice", async () => {
  const { io, queue } = fixture();
  io.patch.mockResolvedValueOnce(["cycle", "journal", "future_key"]);
  await expect(queue.set("cycle", true)).rejects.toThrow("not confirmed");
  await expect(queue.set("sleep", true)).resolves.toBe(true);
  expect(io.patch).toHaveBeenCalledTimes(1);
});
