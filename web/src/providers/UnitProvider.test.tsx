import { useEffect } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { api, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider, useOperatorFlag } from "@/lib/featureFlags";
import { UnitProvider, useUnit } from "./UnitProvider";

const account = vi.hoisted(() => ({
  signedIn: true,
  work: vi.fn(),
  user: { id: "login", country: "GB", units: [
    { id: "A", is_personal: true, role: "owner" }, { id: "B", role: "member" },
  ] },
}));
vi.mock("./AuthProvider", () => ({ useAuth: () => ({ user: account.signedIn ? account.user : null }) }));

afterEach(() => { cleanup(); localStorage.clear(); vi.restoreAllMocks();
  account.signedIn = true; account.user.id = "login"; account.user.country = "GB"; account.work.mockClear();
});

function Probe() {
  const { activeUnit, setActiveUnitId } = useUnit();
  const flag = useOperatorFlag();
  const available = flag("public_api");
  useEffect(() => { if (available) account.work(activeUnit?.id); }, [available, activeUnit?.id]);
  return <>
    <button onClick={() => setActiveUnitId("B")}>Select B</button>
    <output>{activeUnit?.id}:{String(flag("public_api"))}</output>
  </>;
}

it("a late A map cannot enable B or trigger work for B", async () => {
  let releaseA!: (flags: Record<string, boolean>) => void;
  const request = vi.spyOn(api, "featureFlags").mockImplementation((familyId?: string) =>
    familyId === "A" ? new Promise(resolve => { releaseA = resolve; })
      : Promise.resolve({ public_api: false }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><UnitProvider><FeatureFlagProvider><Probe /></FeatureFlagProvider></UnitProvider></QueryClientProvider>);
  await waitFor(() => expect(request).toHaveBeenCalledWith("A", expect.any(AbortSignal)));
  expect(screen.getByRole("status").textContent).toBe("A:false");
  fireEvent.click(screen.getByText("Select B"));
  await waitFor(() => expect(request).toHaveBeenCalledWith("B", expect.any(AbortSignal)));
  await act(async () => releaseA({ public_api: true }));
  expect(screen.getByRole("status").textContent).toBe("B:false");
  expect(client.getQueryData(["feature-flags", "login", sessionEpoch(), "B"])).toEqual({ public_api: false });
  expect(account.work).not.toHaveBeenCalled();
});


it("invalidates on country and membership changes and isolates the login", async () => {
  const request = vi.spyOn(api, "featureFlags").mockResolvedValue({ public_api: true });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = () => <QueryClientProvider client={client}><UnitProvider><FeatureFlagProvider><Probe /></FeatureFlagProvider></UnitProvider></QueryClientProvider>;
  const view = render(tree());
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe("A:true"));
  request.mockResolvedValue({ public_api: false });
  account.user = { ...account.user, country: "DE" };
  view.rerender(tree());
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe("A:false"));
  const before = request.mock.calls.length;
  account.user = { ...account.user, units: account.user.units.map(unit => ({ ...unit, role: "viewer" })) };
  view.rerender(tree());
  await waitFor(() => expect(request.mock.calls.length).toBeGreaterThan(before));
  account.signedIn = false;
  view.rerender(tree());
  expect(screen.getByRole("status").textContent).toBe(":false");
  account.user = { ...account.user, id: "new-login" };
  account.signedIn = true;
  view.rerender(tree());
  await waitFor(() => expect(client.getQueryData(["feature-flags", "new-login", sessionEpoch(), "A"])).toEqual({ public_api: false }));
});

it("revisiting a cached family requires a fresh map before work", async () => {
  let denied = false;
  let release!: (flags: Record<string, boolean>) => void;
  const request = vi.spyOn(api, "featureFlags").mockImplementation((familyId?: string) =>
    familyId === "B" && denied ? new Promise(resolve => { release = resolve; })
      : Promise.resolve({ public_api: familyId === "B" }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  function Switches() {
    const { setActiveUnitId } = useUnit();
    return <><button onClick={() => setActiveUnitId("A")}>Select A</button><Probe /></>;
  }
  render(<QueryClientProvider client={client}><UnitProvider><FeatureFlagProvider><Switches /></FeatureFlagProvider></UnitProvider></QueryClientProvider>);
  await waitFor(() => expect(request).toHaveBeenCalledWith("A", expect.any(AbortSignal)));
  fireEvent.click(screen.getByText("Select B"));
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe("B:true"));
  fireEvent.click(screen.getByText("Select A"));
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe("A:false"));
  account.work.mockClear();
  denied = true;
  fireEvent.click(screen.getByText("Select B"));
  expect(screen.getByRole("status").textContent).toBe("B:false");
  await waitFor(() => expect(release).toBeDefined());
  expect(account.work).not.toHaveBeenCalled();
  await act(async () => release({ public_api: false }));
  expect(screen.getByRole("status").textContent).toBe("B:false");
});

it("family cleanup preserves B's explanation cache while retiring A", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ public_api: true });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><UnitProvider><FeatureFlagProvider><Probe /></FeatureFlagProvider></UnitProvider></QueryClientProvider>);
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe("A:true"));
  client.setQueryData(["record-explanations", "A", "saved"], "A explanation");
  client.setQueryData(["record-explanations", "B", "saved"], "B explanation");
  client.setQueryData(["supplements", "B", "member-b", "explanation-picker"], "B picker");
  fireEvent.click(screen.getByText("Select B"));
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe("B:true"));
  expect(client.getQueryData(["record-explanations", "A", "saved"])).toBeUndefined();
  expect(client.getQueryData(["record-explanations", "B", "saved"])).toBe("B explanation");
  expect(client.getQueryData(["supplements", "B", "member-b", "explanation-picker"])).toBe("B picker");
});

it("a session boundary forgets the chosen family and stores nothing back", async () => {
  vi.spyOn(api, "featureFlags").mockResolvedValue({ public_api: false });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><UnitProvider><FeatureFlagProvider><Probe /></FeatureFlagProvider></UnitProvider></QueryClientProvider>);
  fireEvent.click(screen.getByText("Select B"));
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe("B:false"));
  expect(localStorage.getItem("mm-active-unit")).toBe("B");
  localStorage.removeItem("mm-active-unit");
  act(() => { window.dispatchEvent(new Event(LOCAL_PHI_CLEARED_EVENT)); });
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe("A:false"));
  expect(localStorage.getItem("mm-active-unit")).toBeNull();
});
