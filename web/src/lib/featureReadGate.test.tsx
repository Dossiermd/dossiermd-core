import { establishSession } from "./browserSession.apiTestSupport";
import "@testing-library/jest-dom/vitest";
import { useLayoutEffect } from "react";
import { act, screen, waitFor } from "@testing-library/react";
import { skipToken, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { api, sessionEpoch } from "./api";
import { RequireFlag, useFeatureReadGate } from "./featureFlags";
import { cleanupFlagHarness, deferred, renderFlagHarness } from "@/test/featureFlagHarness";

afterEach(cleanupFlagHarness);
const key = () => ["feature-flags", "user-a", sessionEpoch(), "family-a"];

it.each(["settle", "caller", "policy"])("feature reads without AbortSignal.any support %s", async outcome => {
  const any = AbortSignal.any;
  AbortSignal.any = undefined as never;
  try {
    vi.spyOn(api, "featureFlags").mockResolvedValue({ documents: true });
    let gate!: ReturnType<typeof useFeatureReadGate>;
    function Probe() {
      gate = useFeatureReadGate(["documents"]);
      return <p>{gate.allowed ? "Ready" : "Waiting"}</p>;
    }
    const h = renderFlagHarness(<Probe />);
    await screen.findByText("Ready");
    const caller = new AbortController();
    const read = vi.fn((signal: AbortSignal) => outcome === "settle" ? Promise.resolve("loaded")
      : new Promise<string>((_resolve, reject) => signal.addEventListener("abort", () => reject(signal.reason), { once: true })));
    const result = gate.readQuery(caller.signal, read);
    // Install the rejection handler before triggering either cancellation source.
    const expected = outcome === "settle" ? expect(result).resolves.toBe("loaded")
      : expect(result).rejects.toMatchObject({ name: "AbortError" });
    if (outcome === "caller") caller.abort();
    if (outcome === "policy") act(() => h.client.setQueryData(key(), { documents: false }));
    await expected;
    expect(read).toHaveBeenCalledTimes(1);
    expect(read.mock.calls[0][0].aborted).toBe(outcome !== "settle");
  } finally { AbortSignal.any = any; }
});

function probeHarness(required = ["genetics"]) {
  const transport = vi.fn<() => Promise<string[]>>().mockResolvedValue(["clinical sentinel"]);
  const publish = vi.fn();
  const cleanup = vi.fn();
  let allowed = false;
  let captured!: () => Promise<void>;
  let refetch!: UseQueryResult<string[]>["refetch"];
  function Probe() {
    const gate = useFeatureReadGate(required);
    const query = useQuery({
      queryKey: ["genetics", gate.scopeKey[3], "probe"],
      queryFn: gate.allowed ? async () => {
        gate.assertCurrent();
        const result = await transport();
        gate.assertCurrent();
        return result;
      } : skipToken,
      enabled: gate.allowed,
    });
    useLayoutEffect(() => {
      allowed = gate.allowed;
      captured = async () => {
        gate.assertCurrent();
        const result = await transport();
        gate.assertCurrent();
        publish(result);
      };
      refetch = gate.guardRead(query.refetch);
      return cleanup;
    }, [gate.assertCurrent, gate.guardRead, query.refetch]);
    return <p>Probe:{query.data?.join(",")}</p>;
  }
  return { Probe, transport, publish, cleanup, allowed: () => allowed, read: () => captured, refetch: () => refetch };
}

it.each(["pending", "error", "off", "hidden"])("%s starts no automatic or manual reads", async status => {
  const flags = deferred<Record<string, boolean>>();
  vi.spyOn(api, "featureFlags").mockReturnValue(flags.promise);
  const p = probeHarness();
  renderFlagHarness(<p.Probe />, { hidden: status === "hidden" ? ["genetics"] : [] });
  if (status === "error") await act(async () => flags.reject(new Error("unreachable")));
  else if (status !== "pending") await act(async () => flags.resolve({ genetics: status !== "off" }));
  await act(async () => {
    await expect(p.refetch()()).rejects.toMatchObject({ name: "AbortError" });
  });
  await expect(p.read()()).rejects.toMatchObject({ name: "AbortError" });
  expect(p.transport).not.toHaveBeenCalled();
  expect(p.publish).not.toHaveBeenCalled();
});

it("resolved true starts one normal query; core reads require readiness but no optional key", async () => {
  const flags = deferred<Record<string, boolean>>();
  vi.spyOn(api, "featureFlags").mockReturnValue(flags.promise);
  const p = probeHarness([]);
  renderFlagHarness(<p.Probe />);
  expect(p.transport).not.toHaveBeenCalled();
  await act(async () => flags.resolve({ genetics: false }));
  expect(await screen.findByText("Probe:clinical sentinel")).toBeVisible();
  expect(p.transport).toHaveBeenCalledTimes(1);
});

it("a revalidation answering false refuses callbacks synchronously and late answers cannot publish", async () => {
  const flags = deferred<Record<string, boolean>>();
  const request = vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
  const p = probeHarness();
  const clinical = deferred<string[]>();
  p.transport.mockReturnValue(clinical.promise);
  const h = renderFlagHarness(<p.Probe />);
  await waitFor(() => expect(p.transport).toHaveBeenCalledTimes(1));
  const retained = p.read();
  request.mockReturnValue(flags.promise);
  await act(async () => {
    void h.client.invalidateQueries({ queryKey: key(), exact: true });
  });
  await act(async () => flags.resolve({ genetics: false }));
  await expect(retained()).rejects.toMatchObject({ name: "AbortError" });
  await act(async () => clinical.resolve(["late clinical sentinel"]));
  expect(p.transport).toHaveBeenCalledTimes(1);
  expect(h.client.getQueryData(["genetics", "family-a", "probe"])).toBeUndefined();
  expect(screen.queryByText(/late clinical sentinel/)).not.toBeInTheDocument();
});

it("retires captured reads when RequireFlag unmounts its child, even after re-enablement", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
  const p = probeHarness();
  const h = renderFlagHarness(<RequireFlag flag="genetics"><p.Probe /></RequireFlag>);
  await screen.findByText("Probe:clinical sentinel");
  const retired = p.read(), refetch = p.refetch();
  await act(async () => {
    h.client.setQueryData(key(), { genetics: false });
    await expect(retired()).rejects.toMatchObject({ name: "AbortError" });
  });
  await waitFor(() => expect(screen.queryByText(/Probe:/)).not.toBeInTheDocument());
  expect(p.cleanup).toHaveBeenCalled();
  await expect(retired()).rejects.toMatchObject({ name: "AbortError" });
  act(() => h.client.setQueryData(key(), { genetics: true }));
  await expect(retired()).rejects.toMatchObject({ name: "AbortError" });
  const before = p.transport.mock.calls.length;
  h.client.removeQueries({ queryKey: ["genetics"] });
  await act(async () => {
    await expect(refetch()).rejects.toMatchObject({ name: "AbortError" });
  });
  expect(p.transport).toHaveBeenCalledTimes(before);
  expect(p.publish).not.toHaveBeenCalled();
  expect(h.client.getQueryData(["genetics", "family-a", "probe"])).toBeUndefined();
});

it.each(["scope", "off", "hidden", "independent"])("%s child unmount rejects late publication", async reason => {
  const request = vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
  const p = probeHarness();
  const h = renderFlagHarness(<RequireFlag flag="genetics"><p.Probe /></RequireFlag>);
  await screen.findByText("Probe:clinical sentinel");
  const clinical = deferred<string[]>();
  p.transport.mockReturnValue(clinical.promise);
  const retired = p.read();
  const read = retired();
  const refusal = expect(read).rejects.toMatchObject({ name: "AbortError" });
  const count = p.transport.mock.calls.length;
  if (reason === "scope") {
    request.mockReturnValue(deferred<Record<string, boolean>>().promise);
    h.rerenderScope({ familyId: "family-b" });
  } else if (reason === "off") act(() => h.client.setQueryData(key(), { genetics: false }));
  else if (reason === "hidden") h.rerenderScope({ hidden: ["genetics"] });
  else h.rerenderChildren(<p>Elsewhere</p>);
  await waitFor(() => expect(screen.queryByText(/Probe:/)).not.toBeInTheDocument());
  await act(async () => clinical.resolve(["retired result"]));
  await refusal;
  await expect(retired()).rejects.toMatchObject({ name: "AbortError" });
  expect(p.publish).not.toHaveBeenCalled();
  expect(p.transport).toHaveBeenCalledTimes(count);
});

it.each(["family", "login", "provider"])("%s retirement prevents retained reads", async boundary => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
  const p = probeHarness();
  const h = renderFlagHarness(<p.Probe />);
  await screen.findByText("Probe:clinical sentinel");
  const retired = p.read();
  if (boundary === "family") h.rerenderScope({ familyId: "family-b" });
  else if (boundary === "login") {
    await establishSession({ access_token: "new-access", refresh_token: "new-refresh", token_type: "bearer" });
    await expect(retired()).rejects.toMatchObject({ name: "AbortError" });
    h.rerenderScope({});
  } else h.unmount();
  await expect(retired()).rejects.toMatchObject({ name: "AbortError" });
});

it.each(["family switch", "off then on"])("%s permanently retires refetch in a still-mounted consumer", async transition => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
  const p = probeHarness();
  const h = renderFlagHarness(<p.Probe />);
  await screen.findByText("Probe:clinical sentinel");
  expect(p.transport).toHaveBeenCalledTimes(1);
  const retired = p.refetch();
  if (transition === "family switch") h.rerenderScope({ familyId: "family-b" });
  else {
    act(() => h.client.setQueryData(key(), { genetics: false }));
    await waitFor(() => expect(p.allowed()).toBe(false));
    act(() => h.client.setQueryData(key(), { genetics: true }));
  }
  await waitFor(() => expect(p.allowed()).toBe(true));
  await waitFor(() => expect(p.transport).toHaveBeenCalledTimes(2));
  await act(async () => {
    await expect(retired()).rejects.toMatchObject({ name: "AbortError" });
  });
  expect(p.transport).toHaveBeenCalledTimes(2);
  // A fresh callback still performs the requested read and returns its result.
  p.transport.mockResolvedValue(["current sentinel"]);
  await act(async () => {
    await expect(p.refetch()()).resolves.toMatchObject({ data: ["current sentinel"] });
  });
  expect(p.transport).toHaveBeenCalledTimes(3);
});

it("current refetch forwards error options and rejects a result retired while awaiting it", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
  const p = probeHarness();
  const h = renderFlagHarness(<p.Probe />);
  await screen.findByText("Probe:clinical sentinel");
  const failure = new Error("read failed");
  p.transport.mockRejectedValueOnce(failure);
  await act(async () => {
    await expect(p.refetch()({ throwOnError: true })).rejects.toBe(failure);
  });
  const clinical = deferred<string[]>();
  p.transport.mockReturnValue(clinical.promise);
  const outcome = p.refetch()().then(value => ({ value }), error => ({ error }));
  act(() => h.client.setQueryData(key(), { genetics: false }));
  await waitFor(() => expect(p.allowed()).toBe(false));
  await act(async () => clinical.resolve(["retired sentinel"]));
  await expect(outcome).resolves.toMatchObject({ error: { name: "AbortError" } });
  expect(p.transport).toHaveBeenCalledTimes(3);
  expect(h.client.getQueryData(["genetics", "family-a", "probe"])).not.toEqual(["retired sentinel"]);
  expect(screen.queryByText(/retired sentinel/)).not.toBeInTheDocument();
});


it.each(["scope", "off", "hidden", "rapid"])("%s permanently retires reads in a still-mounted consumer", async reason => {
  const request = vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
  const p = probeHarness();
  const h = renderFlagHarness(<p.Probe />);
  await screen.findByText("Probe:clinical sentinel");
  const clinical = deferred<string[]>();
  p.transport.mockReturnValue(clinical.promise);
  const retired = p.read();
  const result = retired();
  const refusal = expect(result).rejects.toMatchObject({ name: "AbortError" });
  if (reason === "hidden") {
    h.rerenderScope({ hidden: ["genetics"] });
    h.rerenderScope({ hidden: [] });
  } else if (reason === "rapid") {
    act(() => {
      h.client.setQueryData(key(), { genetics: false });
      h.client.setQueryData(key(), { genetics: true });
    });
  } else if (reason === "scope") {
    const flags = deferred<Record<string, boolean>>();
    request.mockReturnValue(flags.promise);
    h.rerenderScope({ familyId: "family-b" });
    await waitFor(() => expect(p.allowed()).toBe(false));
    await act(async () => flags.resolve({ genetics: true }));
  } else {
    act(() => h.client.setQueryData(key(), { genetics: false }));
    await waitFor(() => expect(p.read()).not.toBe(retired));
    act(() => h.client.setQueryData(key(), { genetics: true }));
  }
  await waitFor(() => expect(p.allowed()).toBe(true));
  const before = p.transport.mock.calls.length;
  await act(async () => clinical.resolve(["retired sentinel"]));
  await refusal;
  await expect(retired()).rejects.toMatchObject({ name: "AbortError" });
  expect(p.transport).toHaveBeenCalledTimes(before);
  expect(p.publish).not.toHaveBeenCalled();
  await waitFor(() => expect(p.read()).not.toBe(retired));
  p.transport.mockResolvedValue(["current sentinel"]);
  await p.read()();
  expect(p.publish).toHaveBeenCalledWith(["current sentinel"]);
});

it("an unrelated flag answer keeps the required feature's lifetime and callback", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({genetics: true, labs: true});
  const p = probeHarness();
  const h = renderFlagHarness(<p.Probe />);
  await screen.findByText("Probe:clinical sentinel");
  const retained = p.read();
  act(() => h.client.setQueryData(key(), {genetics: true, labs: false}));
  expect(p.read()).toBe(retained);
  await retained();
  expect(p.publish).toHaveBeenCalledWith(["clinical sentinel"]);
});
