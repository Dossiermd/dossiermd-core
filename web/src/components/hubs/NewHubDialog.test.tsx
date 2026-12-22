import { memberFixture, renderFlagHarness } from "@/test/featureFlagHarness";
import { PersonHubsCard } from "./PersonHubsCard";
import { HubsPage } from "@/pages/HubsPage";
import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, NetworkError } from "@/lib/api";
import { resetOfflineState } from "@/lib/offlineState";
import { demoMe, demoUnit } from "../../../.storybook/withApp";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { NewHubDialog } from "./NewHubDialog";

vi.mock("@/lib/api", async (original) => original<typeof import("@/lib/api")>());
afterEach(() => { cleanup(); vi.restoreAllMocks(); resetOfflineState(); });

function mount(mode: "blank" | "template", seed = true) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], { hub_builder: true });
  if (seed) qc.setQueryData(["hubs", "f1", "templates"], [{ key: "asthma", label: "Asthma", title: "Asthma" }]);
  render(<QueryClientProvider client={qc}><MemoryRouter>
    <AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} }}><UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}><FeatureFlagProvider>
    <NewHubDialog familyId="f1" memberId="m1" mode={mode} trigger={<button>Open create form</button>} />
  </FeatureFlagProvider></UnitContext.Provider></AuthContext.Provider></MemoryRouter></QueryClientProvider>);
}

describe("hub creation retries", () => {
  it.each(["blank", "template"] as const)("keeps one key through a failed %s create, and rotates it on reopen", async (mode) => {
    const send = vi.spyOn(api, "createHub").mockRejectedValue(new NetworkError());
    mount(mode);
    const open = () => fireEvent.click(screen.getByRole("button", { name: "Open create form" }));
    const submit = () => {
      if (mode === "blank") fireEvent.change(screen.getByRole("textbox", { name: "Name" }), { target: { value: "Energy" } });
      fireEvent.click(screen.getByRole("button", { name: mode === "blank" ? "New hub" : "Asthma" }));
    };
    open(); submit();
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("button", { name: mode === "blank" ? "New hub" : "Asthma" }).hasAttribute("disabled")).toBe(true);
    const key = send.mock.calls[0][3]?.idempotencyKey;
    expect(key).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(send).toHaveBeenCalledTimes(2));
    expect(send.mock.calls[1][3]?.idempotencyKey).toBe(key);
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    open();
    expect(send).toHaveBeenCalledTimes(2);
    // A spent receipt requires history review before a new create can get a new key.
    send.mockRejectedValueOnce(new (await import("@/lib/api")).ApiError(409, "Spent", undefined, true));
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    fireEvent.click(await screen.findByRole("button", { name: "Start a new entry" }));
    fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
    expect(send).toHaveBeenCalledTimes(3);
    submit();
    await waitFor(() => expect(send).toHaveBeenCalledTimes(4));
    expect(send.mock.calls[2][3]?.idempotencyKey).toBe(key);
    expect(send.mock.calls[3][3]?.idempotencyKey).not.toBe(key);
  });
});

 it("distinguishes template loading, failure with retry, and a successful empty catalogue", async () => {
   let rejectRead!: (e: Error) => void;
   const read = vi.spyOn(api, "listHubTemplates").mockImplementation(() => new Promise((_resolve, reject) => { rejectRead = reject; }));
   mount("template", false);
   fireEvent.click(screen.getByRole("button", { name: "Open create form" }));
   expect(await screen.findByText("Loading templates…")).toBeTruthy();
   rejectRead(new Error("unavailable"));
   expect(await screen.findByText("Couldn't load the templates.")).toBeTruthy();
   read.mockResolvedValue([]);
   fireEvent.click(screen.getByRole("button", { name: /try again/i }));
   expect(await screen.findByText("No templates are available.")).toBeTruthy();
 });

it.each(["dialog", "person", "index"])("%s keeps a lost hub create through availability failure and retires on confirmed off", async host => {
  const flags = vi.spyOn(api, "featureFlags").mockResolvedValue({hub_builder: true});
  vi.spyOn(api, "listHubTemplates").mockResolvedValue([]);
  vi.spyOn(api, "listMemberHubs").mockResolvedValue([]);
  vi.spyOn(api, "listMembers").mockResolvedValue([memberFixture]);
  const send = vi.spyOn(api, "createHub").mockRejectedValue(new NetworkError());
  const h = renderFlagHarness(host === "person" ? <PersonHubsCard familyId="family-a" member={memberFixture} />
    : host === "index" ? <HubsPage /> : <NewHubDialog familyId="family-a" memberId="member-a" mode="blank" trigger={<button>New hub</button>} />,
    {domains: true, path: "/hubs"});
  fireEvent.click((await screen.findAllByRole("button", {name: "New hub"}))[0]);
  fireEvent.change(await screen.findByLabelText("Name"), {target: {value: "Retained synthetic hub"}});
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", {name: "New hub"}));
  await screen.findByRole("button", {name: "Retry"});
  const original = send.mock.calls[0];
  flags.mockRejectedValue(new Error("Unavailable"));
  await act(async () => { await h.client.invalidateQueries({queryKey: ["feature-flags"]}); });
  expect(screen.getByLabelText("Name")).toHaveProperty("value", "Retained synthetic hub");
  expect(screen.getByLabelText("Name").matches(":disabled")).toBe(true);
  fireEvent.click(screen.getByRole("button", {name: "Retry"}));
  await waitFor(() => expect(send).toHaveBeenCalledTimes(2));
  expect(send.mock.calls[1]).toEqual(original);
  flags.mockResolvedValue({hub_builder: false});
  await act(async () => { await h.client.invalidateQueries({queryKey: ["feature-flags"]}); });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByRole("button", {name: "Retry"})).toBeNull();
  h.unmount(); h.client.clear();
});
