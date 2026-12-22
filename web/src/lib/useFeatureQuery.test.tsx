import { establishSession, testBrowserSession } from "./browserSession.apiTestSupport";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { onlineManager } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { api, sessionEpoch } from "@/lib/api";
import { cleanupFlagHarness, deferred, renderFlagHarness } from "@/test/featureFlagHarness";
import { useFeatureInfiniteQuery, useFeatureQuery } from "./useFeatureQuery";
import { useFeatureReadGate } from "./featureFlags";

function Reader({read, enabled = true}: {read: () => Promise<string>; enabled?: boolean}) {
  const query = useFeatureQuery(["documents"], {queryKey: ["documents", "family-a"], queryFn: read, enabled});
  return <p>{query.isError ? "Read failed" : query.data ?? "Waiting"}</p>;
}
afterEach(() => { cleanupFlagHarness(); onlineManager.setOnline(true); });

it.each(["refetch", "infinite refetch", "next page"])("%s reads during a same-scope flag error while mutations remain refused", async action => {
  const flags = vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
  const read = vi.fn(async () => "Loaded");
  const write = vi.fn(async () => {});
  let retry!: () => Promise<unknown>, mutate!: () => Promise<void>;
  function Probe() {
    const query = useFeatureQuery(["documents"], { queryKey: ["documents", "family-a"], queryFn: read });
    const pages = useFeatureInfiniteQuery(["documents"], { queryKey: ["documents", "family-a", "pages"],
      queryFn: read, initialPageParam: 0, getNextPageParam: (_last, all) => all.length });
    const gate = useFeatureReadGate(["documents"]);
    retry = action === "refetch" ? query.refetch : action === "infinite refetch" ? pages.refetch : pages.fetchNextPage;
    mutate = gate.guard(write);
    return <p>{query.data && pages.data ? "Ready" : "Waiting"}</p>;
  }
  const h = renderFlagHarness(<Probe />);
  await screen.findByText("Ready");
  flags.mockRejectedValue(new Error("unreachable"));
  await act(async () => { await h.client.invalidateQueries({ queryKey: ["feature-flags"] }); });
  await screen.findByText("Couldn't check whether this page is available. Try again.");
  const before = read.mock.calls.length;
  await act(async () => { await expect(retry()).resolves.toMatchObject({ isSuccess: true }); });
  expect(read).toHaveBeenCalledTimes(before + 1);
  await expect(mutate()).rejects.toMatchObject({ name: "AbortError" });
  expect(write).not.toHaveBeenCalled();
});

it("a refused Retry settles as the normal read error without an unhandled rejection", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
  const read = vi.fn(async () => "Loaded");
  function Probe({ enabled }: { enabled: boolean }) {
    const query = useFeatureQuery(["documents"], { queryKey: ["documents", "family-a"], queryFn: read, enabled });
    return <><p>{query.isError ? "Read failed" : query.data ?? "Waiting"}</p>
      <button onClick={() => void query.refetch()}>Retry section</button></>;
  }
  const h = renderFlagHarness(<Probe enabled />);
  await screen.findByText("Loaded");
  h.rerenderChildren(<Probe enabled={false} />);
  fireEvent.click(screen.getByRole("button", { name: "Retry section" }));
  await screen.findByText("Read failed");
  expect(read).toHaveBeenCalledTimes(1);
  expect(screen.queryByText(/Read superseded|Availability check failed/)).toBeNull();
  h.rerenderChildren(<Probe enabled />);
  await waitFor(() => expect(screen.getByText("Loaded")).not.toBeNull());
});

it.each(["refetch", "infinite refetch", "next page"])("retired %s settles without fetching or changing its replacement", async action => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
  const read = vi.fn(async () => "Loaded");
  let retry!: () => Promise<unknown>;
  function Probe() {
    const query = useFeatureQuery(["documents"], { queryKey: ["documents", "family-a"], queryFn: read });
    const pages = useFeatureInfiniteQuery(["documents"], { queryKey: ["documents", "family-a", "pages"],
      queryFn: read, initialPageParam: 0, getNextPageParam: (_last, all) => all.length });
    retry = action === "refetch" ? query.refetch : action === "infinite refetch" ? pages.refetch : pages.fetchNextPage;
    return <p>{query.isError || pages.isError ? "Read failed" : query.data && pages.data ? "Ready" : "Waiting"}</p>;
  }
  const h = renderFlagHarness(<Probe />);
  await screen.findByText("Ready");
  const retired = retry;
  act(() => {
    const key = ["feature-flags", "user-a", sessionEpoch(), "family-a"];
    h.client.setQueryData(key, { documents: false });
    h.client.setQueryData(key, { documents: true });
  });
  await screen.findByText("Ready");
  const before = read.mock.calls.length;
  await act(async () => { await expect(retired()).resolves.toMatchObject({ isError: true, data: undefined }); });
  expect(read).toHaveBeenCalledTimes(before);
  expect(screen.queryByText("Read failed")).toBeNull();
  expect(screen.getByText("Ready")).not.toBeNull();
});

it.each(["reconnect", "invalidation"])("ordinary failures recover on %s", async trigger => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({documents: true});
  const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(new Error("Unavailable")).mockResolvedValue("Recovered");
  const h = renderFlagHarness(<Reader read={read} />);
  await screen.findByText("Read failed");
  if (trigger === "reconnect") { act(() => onlineManager.setOnline(false)); act(() => onlineManager.setOnline(true)); }
  else await act(async () => { await h.client.invalidateQueries({queryKey: ["documents", "family-a"]}); });
  await screen.findByText("Recovered");
  expect(read).toHaveBeenCalledTimes(2);
});

it.each(["reconnect", "invalidation"])("policy re-resolution preserves a failed read but still permits later %s", async trigger => {
  const flags = vi.spyOn(api, "featureFlags").mockResolvedValue({documents: true});
  const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(new Error("Unavailable")).mockResolvedValue("Recovered");
  const h = renderFlagHarness(<Reader read={read} />);
  await screen.findByText("Read failed");
  const refresh = deferred<Record<string, boolean>>(); flags.mockReturnValue(refresh.promise);
  act(() => { void h.client.invalidateQueries({queryKey: ["feature-flags", "user-a", sessionEpoch(), "family-a"]}); });
  await screen.findByText("Read failed");
  await act(async () => refresh.resolve({documents: true}));
  await screen.findByText("Read failed");
  expect(read).toHaveBeenCalledTimes(1);
  if (trigger === "reconnect") { act(() => onlineManager.setOnline(false)); act(() => onlineManager.setOnline(true)); }
  else await act(async () => { await h.client.invalidateQueries({queryKey: ["documents", "family-a"]}); });
  await screen.findByText("Recovered");
  expect(read).toHaveBeenCalledTimes(2);
});


it("reopening a reader retries its error under unchanged resolved policy", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({documents: true});
  const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(new Error("Unavailable")).mockResolvedValue("Recovered");
  const h = renderFlagHarness(<Reader read={read} />);
  await screen.findByText("Read failed");
  h.rerenderChildren(<Reader read={read} enabled={false} />);
  h.rerenderChildren(<Reader read={read} />);
  await screen.findByText("Recovered");
  expect(read).toHaveBeenCalledTimes(2);
  expect(api.featureFlags).toHaveBeenCalledTimes(1);
});

it("retiring one observer cannot abort a shared first load for its sibling", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({documents: true});
  const held = deferred<string>();
  const read = vi.fn(() => held.promise);
  const h = renderFlagHarness(<><Reader key="first" read={read} /><Reader key="second" read={read} /></>);
  await act(async () => {});
  h.rerenderChildren(<><Reader key="second" read={read} /></>);
  await act(async () => held.resolve("Shared result"));
  expect(await screen.findByText("Shared result")).not.toBeNull();
  expect(read).toHaveBeenCalledTimes(1);
});

it("core reads settle when flags fail for the current scope", async () => {
  vi.spyOn(api, "featureFlags").mockRejectedValue(new Error("Unavailable"));
  const read = vi.fn(async () => "Saved core record");
  function Core() {
    const q = useFeatureQuery([], {queryKey: ["records", "family-a"], queryFn: read});
    return <p>{q.data ?? "Waiting"}</p>;
  }
  renderFlagHarness(<Core />);
  expect(await screen.findByText("Saved core record")).not.toBeNull();
  expect(read).toHaveBeenCalledTimes(1);
});

/** A gate on a page that can hide its feature, with one read left running under it. */
async function runningRead() {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ hub_builder: true });
  await establishSession({ access_token: "gate-access" });
  let gate!: ReturnType<typeof useFeatureReadGate>;
  function Probe() { gate = useFeatureReadGate(["hub_builder"]); return <p>{gate.allowed ? "Open" : "Closed"}</p>; }
  const h = renderFlagHarness(<Probe />);
  await screen.findByText("Open");
  const answer = deferred<string>();
  const started = { lifetime: gate.signal, transport: undefined as AbortSignal | undefined };
  const result = gate.readQuery(new AbortController().signal, signal => { started.transport = signal; return answer.promise; });
  result.catch(() => {});
  return { h, started, answer, result };
}
const flagsKey = () => ["feature-flags", "user-a", sessionEpoch(), "family-a"];

it.each<[string, (h: ReturnType<typeof renderFlagHarness>) => void | Promise<unknown>]>([
  ["the session ending", () => testBrowserSession.logout()],
  ["a new sign-in", () => establishSession({ access_token: "next-access" })],
  ["a family switch", h => h.rerenderScope({ familyId: "family-b" })],
  ["another person signing in", h => h.rerenderScope({ userId: "user-b" })],
  ["the person hiding the feature", h => h.rerenderScope({ hidden: ["hub_builder"] })],
  ["the flag turning off", h => { h.client.setQueryData(flagsKey(), { hub_builder: false }); }],
  ["the flags being dropped", h => h.client.removeQueries({ queryKey: ["feature-flags"] })],
])("%s stops a running read at once and refuses its answer", async (_change, change) => {
  const { h, started, answer, result } = await runningRead();
  expect(started.transport?.aborted).toBe(false);
  await act(async () => { await change(h); });
  expect(started.transport?.aborted).toBe(true);
  expect(started.lifetime.aborted).toBe(true);
  answer.resolve("late");
  await expect(result).rejects.toMatchObject({ name: "AbortError" });
});

it("an unrelated read does not run the feature check again", async () => {
  const { h, started, answer, result } = await runningRead();
  const check = vi.spyOn(h.client, "getQueryState");
  act(() => {
    h.client.setQueryData(["measurements", "family-a"], ["reading"]);
    h.client.setQueryData(["feature-flags", "user-a", sessionEpoch(), "family-b"], { hub_builder: false });
    h.client.removeQueries({ queryKey: ["measurements"] });
  });
  expect(check).not.toHaveBeenCalled();
  act(() => { h.client.setQueryData(flagsKey(), { hub_builder: true, labs: true }); });
  expect(check).toHaveBeenCalled();
  expect(started.transport?.aborted).toBe(false);
  answer.resolve("Loaded");
  await expect(result).resolves.toBe("Loaded");
});
