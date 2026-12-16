import { afterEach, expect, it, vi } from "vitest";
import { withAbortSignals } from "./abortSignals";

afterEach(() => vi.restoreAllMocks());

it.each(["success", "failure", "abort"])("removes both listeners after %s", async outcome => {
  const sources = [new AbortController(), new AbortController()];
  const added = sources.map(source => vi.spyOn(source.signal, "addEventListener"));
  const removed = sources.map(source => vi.spyOn(source.signal, "removeEventListener"));
  let combined!: AbortSignal;
  const failure = new Error("read failed");
  const read = withAbortSignals(sources.map(source => source.signal), async signal => {
    combined = signal;
    if (outcome === "failure") throw failure;
    if (outcome === "abort") sources[1].abort();
    return "loaded";
  });
  if (outcome === "success") await expect(read).resolves.toBe("loaded");
  else if (outcome === "failure") await expect(read).rejects.toBe(failure);
  else await expect(read).rejects.toMatchObject({ name: "AbortError" });
  sources.forEach((_source, index) => {
    expect(added[index]).toHaveBeenCalledTimes(1);
    expect(removed[index]).toHaveBeenCalledExactlyOnceWith("abort", added[index].mock.calls[0][1]);
  });
  if (outcome !== "abort") {
    sources[0].abort();
    expect(combined.aborted).toBe(false);
  }
});

it.each([0, 1])("refuses transport when signal %s is already aborted and preserves its reason", async index => {
  const sources = [new AbortController(), new AbortController()];
  const reason = new DOMException("Caller cancelled", "AbortError");
  sources[index].abort(reason);
  const read = vi.fn();
  await expect(withAbortSignals(sources.map(source => source.signal), read)).rejects.toBe(reason);
  expect(read).not.toHaveBeenCalled();
});
