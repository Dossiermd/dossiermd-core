import { establishSession } from "./browserSession.apiTestSupport";
import "@testing-library/jest-dom/vitest";
import { useEffect } from "react";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api, sessionEpoch } from "./api";
import { operatorFlagValue, RequireFlag, useFeatureFlagResolution, useFeatureFlagState, useFeatureFlags, useOperatorFlag } from "./featureFlags";
import { cleanupFlagHarness, deferred, renderFlagHarness } from "@/test/featureFlagHarness";

afterEach(cleanupFlagHarness);
const key = () => ["feature-flags", "user-a", sessionEpoch(), "family-a"];
const page = <RequireFlag flag="email_in"><p>Inbox body</p></RequireFlag>;

it("retains Inbox and mounts once after enabled resolution", async () => {
  const flags = deferred<Record<string, boolean>>();
  const request = vi.spyOn(api, "featureFlags").mockReturnValue(flags.promise);
  const patch = vi.spyOn(api, "updateProfile");
  const mount = vi.fn();
  function Child() { useEffect(() => { mount(); }, []); return <p>Inbox body</p>; }
  const h = renderFlagHarness(<RequireFlag flag="email_in"><Child /></RequireFlag>, { path: "/inbox?source=test#ready" });
  expect(h.location()).toBe("/inbox?source=test#ready");
  expect(screen.getByRole("status")).toHaveTextContent("Checking page availability");
  expect(mount).not.toHaveBeenCalled();
  await act(async () => flags.resolve({ email_in: true }));
  expect(await screen.findByText("Inbox body")).toBeVisible();
  expect(mount).toHaveBeenCalledTimes(1);
  expect(request).toHaveBeenCalledWith("family-a", expect.any(AbortSignal));
  expect(patch).not.toHaveBeenCalled();
  expect(h.location()).toBe("/inbox?source=test#ready");
});

it("error retains path and retries instead of treating failure as denial", async () => {
  const request = vi.spyOn(api, "featureFlags").mockRejectedValue(new Error("unreachable"));
  const h = renderFlagHarness(page);
  expect(await screen.findByText("Couldn't check whether this page is available. Try again.")).toBeVisible();
  expect(h.location()).toBe("/inbox");
  expect(screen.queryByText("Inbox body")).not.toBeInTheDocument();
  request.mockResolvedValue({ email_in: true });
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Inbox body")).toBeVisible();
  expect(request).toHaveBeenCalledTimes(2);
});

it.each([false, undefined])("redirects only after resolved denial (%s)", async value => {
  const flags = deferred<Record<string, boolean>>();
  vi.spyOn(api, "featureFlags").mockReturnValue(flags.promise);
  const h = renderFlagHarness(page);
  expect(h.location()).toBe("/inbox");
  await act(async () => flags.resolve(value === undefined ? {} : { email_in: value }));
  await waitFor(() => expect(h.location()).toBe("/"));
  expect(screen.queryByText("Inbox body")).not.toBeInTheDocument();
  expect(screen.queryByText(/is switched off/)).not.toBeInTheDocument();
});

it("hidden uses the canonical restore writer; operator off wins", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
  const patch = vi.spyOn(api, "updateProfile");
  const h = renderFlagHarness(<RequireFlag flag="genetics"><p>Genetics body</p></RequireFlag>, { hidden: ["genetics"] });
  expect(await screen.findByText("Genetics is switched off")).toBeVisible();
  expect(screen.getByText(/nothing has been deleted/i)).toBeVisible();
  expect(screen.getByRole("button", { name: "Manage features" })).toBeVisible();
  expect(screen.queryByText("Genetics body")).not.toBeInTheDocument();
  expect(h.location()).toBe("/inbox");
  fireEvent.click(await screen.findByRole("button", { name: "Turn Genetics on" }));
  expect(h.setFeatureVisibility).toHaveBeenCalledWith("genetics", true);
  expect(patch).not.toHaveBeenCalled();
  act(() => h.client.setQueryData(key(), { genetics: false }));
  await waitFor(() => expect(h.location()).toBe("/"));
  expect(screen.queryByText("Genetics is switched off")).not.toBeInTheDocument();
});

it("redirects a resolved self-hidden feature on a chrome-free route", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ reports: true });
  const h = renderFlagHarness(<RequireFlag flag="reports" redirect><p>Report body</p></RequireFlag>, {
    hidden: ["reports"], path: "/reports/print",
  });
  await waitFor(() => expect(h.location()).toBe("/"));
  expect(screen.queryByText("Report body")).not.toBeInTheDocument();
  expect(screen.queryByText(/is switched off/)).not.toBeInTheDocument();
});

it.each([true, false])("demo follows its resolved policy (%s)", async email_in => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ email_in });
  const h = renderFlagHarness(page, { demo: true });
  await waitFor(() => expect(h.location()).toBe(email_in ? "/inbox" : "/"));
  if (email_in) expect(await screen.findByText("Inbox body")).toBeVisible();
});

it("pending and error precede the chrome-free hidden redirect", async () => {
  const flags = deferred<Record<string, boolean>>();
  vi.spyOn(api, "featureFlags").mockReturnValue(flags.promise);
  const h = renderFlagHarness(<RequireFlag flag="email_in" redirect><p>Inbox body</p></RequireFlag>, { hidden: ["email_in"] });
  expect(h.location()).toBe("/inbox");
  await act(async () => flags.reject(new Error("unreachable")));
  await screen.findByRole("button", { name: "Try again" });
  expect(h.location()).toBe("/inbox");
});

it("stale same-scope success stays mounted through a failed revalidation", async () => {
  const flags = deferred<Record<string, boolean>>();
  vi.spyOn(api, "featureFlags").mockReturnValue(flags.promise);
  const h = renderFlagHarness(page, { seed: client => client.setQueryData(key(), { email_in: true }, { updatedAt: Date.now() - 300001 }) });
  expect(screen.getByText("Inbox body")).toBeVisible();
  await act(async () => flags.reject(new Error("unreachable")));
  await screen.findByRole("button", { name: "Try again" });
  expect(h.location()).toBe("/inbox");
  expect(screen.getByText("Inbox body")).toBeVisible();
});

it("family switch drops late A and removes only old-family clinical caches", async () => {
  const flags = deferred<Record<string, boolean>>();
  vi.spyOn(api, "featureFlags").mockImplementation(family => family === "family-a" ? flags.promise : Promise.resolve({ email_in: true }));
  const h = renderFlagHarness(page);
  h.client.setQueryData(["genetics", "family-a", "member-a"], ["old variant"]);
  h.client.setQueryData(["genetics", "family-b", "member-b"], ["B variant"]);
  h.rerenderScope({ familyId: "family-b" });
  expect(await screen.findByText("Inbox body")).toBeVisible();
  await act(async () => flags.resolve({ email_in: false }));
  expect(h.location()).toBe("/inbox");
  expect(h.client.getQueryData(["genetics", "family-a", "member-a"])).toBeUndefined();
  expect(h.client.getQueryData(["genetics", "family-b", "member-b"])).toEqual(["B variant"]);
  expect(h.client.getQueryData(key())).toBeUndefined();
});

it("logout drops late flags", async () => {
  const flags = deferred<Record<string, boolean>>();
  vi.spyOn(api, "featureFlags").mockReturnValue(flags.promise);
  const h = renderFlagHarness(page);
  h.rerenderScope({ userId: null });
  await act(async () => flags.resolve({ email_in: true }));
  expect(screen.queryByText("Inbox body")).not.toBeInTheDocument();
  expect(h.client.getQueryData(key())).toBeUndefined();
});

it("family switch removes only the departing family's composite condition-catalog keys", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ email_in: true });
  const h = renderFlagHarness(page);
  await screen.findByText("Inbox body");
  const departing = [
    ["condition-catalog", "family-a|member-a|condition|icd10", "asthma", "Condition"],
    ["condition-catalog", "family-a|member-c|allergy|snomed", "peanut", "Allergy"],
  ];
  const retained = [
    ["condition-catalog", "family-b|member-b|condition|icd10", "migraine", "Condition"],
    ["condition-catalog", "family-a-other|member-d|condition|icd10", "eczema", "Condition"],
  ];
  for (const queryKey of [...departing, ...retained]) {
    h.client.setQueryData(queryKey, { concepts: [], total: 0 });
  }
  h.rerenderScope({ familyId: "family-b" });
  await screen.findByText("Inbox body");
  for (const queryKey of departing) expect(h.client.getQueryState(queryKey)).toBeUndefined();
  for (const queryKey of retained) expect(h.client.getQueryData(queryKey)).toEqual({ concepts: [], total: 0 });
});

it("family switch cancels a departing condition search before removing its key and late result", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ email_in: true });
  const h = renderFlagHarness(page);
  await screen.findByText("Inbox body");
  const queryKey = ["condition-catalog", "family-a|member-a|condition|icd10", "asthma", "Condition"];
  const result = deferred<string[]>();
  let signal!: AbortSignal;
  const search = h.client.fetchQuery({ queryKey, queryFn: context => {
    signal = context.signal;
    return result.promise;
  } }).catch(() => undefined);
  expect(signal.aborted).toBe(false);
  h.rerenderScope({ familyId: "family-b" });
  await screen.findByText("Inbox body");
  expect(signal.aborted).toBe(true);
  expect(h.client.getQueryState(queryKey)).toBeUndefined();
  await act(async () => result.resolve(["late catalogue sentinel"]));
  await search;
  expect(h.client.getQueryState(queryKey)).toBeUndefined();
});

it("boolean wrappers share resolved raw and personal visibility", async () => {
  function Probe() {
    const state = useFeatureFlagState(), flag = useFeatureFlags(), operator = useOperatorFlag();
    return <p>{state.status}:{String(operator("genetics"))}:{String(flag("genetics"))}</p>;
  }
  vi.spyOn(api, "featureFlags").mockResolvedValue({ genetics: true });
  renderFlagHarness(<Probe />, { hidden: ["genetics"] });
  expect(await screen.findByText("resolved:true:false")).toBeVisible();
  expect(operatorFlagValue(undefined, "labs")).toBe(false);
  expect(operatorFlagValue({}, "labs")).toBe(false);
});

it("denies absent ordinary flags after resolution and requires explicit true", async () => {
  const flags = deferred<Record<string, boolean>>();
  const request = vi.spyOn(api, "featureFlags").mockReturnValue(flags.promise);
  function Probe() {
    const state = useFeatureFlagState();
    return <p>{state.status}:{String(state.flag("labs"))}:{String(state.flag("integration_file_import"))}</p>;
  }
  const h = renderFlagHarness(<Probe />);
  expect(screen.getByText("pending:false:false")).toBeVisible();
  await act(async () => flags.reject(new Error("unreachable")));
  expect(await screen.findByText("error:false:false")).toBeVisible();
  request.mockResolvedValue({});
  await act(async () => { await h.client.refetchQueries({ queryKey: key() }); });
  expect(await screen.findByText("resolved:false:false")).toBeVisible();
  act(() => h.client.setQueryData(key(), { labs: true, integration_file_import: true }));
  expect(await screen.findByText("resolved:true:true")).toBeVisible();
  h.rerenderScope({ hidden: ["labs", "integration_file_import"] });
  expect(await screen.findByText("resolved:false:false")).toBeVisible();
  h.rerenderScope({ hidden: [] });
  act(() => h.client.setQueryData(key(), { labs: false, integration_file_import: false }));
  expect(await screen.findByText("resolved:false:false")).toBeVisible();
});

it.each(["measurements", "sleep", "journal", "condition_hubs", "documents", "labs", "lab_extraction", "integration_file_import", "integration_polar", "integration_withings", "record_explanations", "hub_builder", "genetics", "email_in", "public_api", "unknown", "constructor", "toString", "__proto__"])(
  "keeps %s closed without an affirmative flag", key => {
    expect(operatorFlagValue(undefined, key)).toBe(false);
    expect(operatorFlagValue({}, key)).toBe(false);
    expect(operatorFlagValue(Object.create({ [key]: true }), key)).toBe(false);
    expect(operatorFlagValue({ [key]: false }, key)).toBe(false);
    expect(operatorFlagValue({ [key]: true }, key)).toBe(true);
  },
);

it("rechecks an expired mounted map instead of leaving the page pending indefinitely", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-20T12:00:00Z"));
  const flags = deferred<Record<string, boolean>>();
  const request = vi.spyOn(api, "featureFlags").mockResolvedValueOnce({ email_in: true }).mockReturnValue(flags.promise);
  const h = renderFlagHarness(page);
  await screen.findByText("Inbox body");
  vi.setSystemTime(new Date("2026-10-20T12:05:01Z"));
  h.rerenderScope({});
  expect(screen.getByText("Inbox body")).toBeVisible();
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  await act(async () => flags.resolve({ email_in: true }));
  expect(await screen.findByText("Inbox body")).toBeVisible();
});


it("the same user in a new session cannot reuse old flags or retry callbacks", async () => {
  const request = vi.spyOn(api, "featureFlags").mockResolvedValue({ email_in: true });
  let retry!: () => Promise<void>;
  function Capture() { retry = useFeatureFlagState().retry; return page; }
  const h = renderFlagHarness(<Capture />);
  await screen.findByText("Inbox body");
  const retired = retry;
  const oldKey = key();
  const flags = deferred<Record<string, boolean>>();
  request.mockReturnValue(flags.promise);
  await establishSession({access_token: "next-access", refresh_token: "next-refresh", token_type: "bearer"});
  h.rerenderScope({});
  expect(screen.getByRole("status")).toHaveTextContent("Checking page availability");
  expect(screen.queryByText("Inbox body")).not.toBeInTheDocument();
  const count = request.mock.calls.length;
  await retired();
  expect(request).toHaveBeenCalledTimes(count);
  expect(h.client.getQueryData(oldKey)).toBeUndefined();
  await act(async () => flags.resolve({email_in: true}));
  expect(await screen.findByText("Inbox body")).toBeVisible();
});

// Existing restore mechanism keeps the mounted route/item; search must reach this guard.
it.each(["medications", "supplements"])("restores %s without replacing the selected person/item", async flag => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ [flag]: true });
  const target = `/${flag}/person-2?item=item-2`;
  const h = renderFlagHarness(<RequireFlag flag={flag}><span data-testid="target">{target}</span></RequireFlag>, {
    hidden: [flag], path: target,
  });
  h.setFeatureVisibility.mockImplementation(async () => {
    h.rerenderScope({ hidden: [] });
    return true;
  });
  const restore = await screen.findByRole("button", {name: `Turn ${flag === "medications" ? "Medications" : "Supplements"} on`});
  expect(h.location()).toBe(target);
  expect(screen.queryByTestId("target")).not.toBeInTheDocument();
  fireEvent.click(restore);
  await waitFor(() => expect(screen.getByTestId("target").textContent).toBe(target));
  expect(h.setFeatureVisibility).toHaveBeenCalledExactlyOnceWith(flag, true);
  expect(h.location()).toBe(target);
  expect(screen.queryByText("Home")).not.toBeInTheDocument();
});

it("resolution and operator wrappers share the confirmed map through refetch and error", async () => {
  const first = deferred<Record<string, boolean>>();
  const recheck = deferred<Record<string, boolean>>();
  const request = vi.spyOn(api, "featureFlags").mockReturnValueOnce(first.promise).mockReturnValueOnce(recheck.promise);
  function Probe() {
    const state = useFeatureFlagState(), { readiness } = useFeatureFlagResolution(), operator = useOperatorFlag();
    return <p>{state.status}:{readiness}:{String(operator("medications"))}:{String(state.raw?.medications)}</p>;
  }
  const h = renderFlagHarness(<Probe />);
  expect(screen.getByText("pending:pending:false:undefined")).toBeVisible();
  await act(async () => first.resolve({ medications: true }));
  expect(await screen.findByText("resolved:resolved:true:true")).toBeVisible();
  let refetch!: Promise<void>;
  act(() => { refetch = h.client.invalidateQueries({ queryKey: key() }); });
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  expect(screen.getByText("resolved:resolved:true:true")).toBeVisible();
  await act(async () => { recheck.reject(new Error("unreachable")); await refetch; });
  expect(await screen.findByText("error:error:true:true")).toBeVisible();
  act(() => h.client.setQueryData(key(), { medications: false }));
  expect(await screen.findByText("resolved:resolved:false:false")).toBeVisible();
});
