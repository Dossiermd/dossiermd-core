import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { Me } from "@/lib/types";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { RouteFocusFallback, RouteFocusProvider } from "./RouteFocus";
import { useLaunchSetup, WelcomeSetupProvider } from "./WelcomeSetup";
import { clearPrivateOmitted, notePrivateOmitted } from "@/lib/privateOmitted";

// TWIN: the cases mirror Android OnboardingActualShellTest.kt.

const auth = vi.hoisted(() => ({ me: {} as Record<string, unknown>, set: (_me: unknown) => {}, logout: vi.fn(), save: vi.fn() }));
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()),
  useAuth: () => ({ user: auth.me, saveSettingsProfile: auth.save, logout: auth.logout, refreshUser: vi.fn() }),
}));
const caps = vi.hoisted(() => ({ soloMembers: false, soloUsers: false }));
vi.mock("@/lib/capabilities", () => ({ useUnitCapabilities: () => caps }));

const NEW: Partial<Me> = { id: "u1", display_name: "Maya Doe", unit_system: null, goals: [], onboarding: {},
  disclaimer_acknowledged_at: "2026-01-01T00:00:00Z" };
const SELF = { id: "self-1", display_name: "Maya", is_self: true, birth_year: null, sex: null };

beforeEach(() => {
  caps.soloMembers = false;
  auth.me = { ...NEW };
  auth.logout.mockReset();
  // Saves as the account does: the marks merge.
  auth.save.mockReset().mockImplementation(async (patch: Partial<Me>) => {
    auth.set({ ...auth.me, ...patch, onboarding: { ...(auth.me.onboarding as object), ...patch.onboarding } });
  });
  vi.spyOn(api, "listMembers").mockResolvedValue([SELF] as never);
  for (const read of ["listRecords", "listMeasurements", "listSupplements", "listDocuments", "listCollections"] as const) {
    vi.spyOn(api, read).mockResolvedValue([] as never);
  }
  vi.spyOn(api, "updateMember").mockResolvedValue({} as never);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

function Replay() {
  const launch = useLaunchSetup();
  return <button type="button" onClick={launch}>Replay setup</button>;
}
function App({ role, flags }: { role?: "owner" | "viewer"; flags?: Record<string, boolean> }) {
  const [, redraw] = useState(0);
  auth.set = (me) => { auth.me = me as Record<string, unknown>; redraw((n) => n + 1); };
  return (
    <ResolvedFlagFixture familyId="f1" userId="u1" role={role} flags={flags}>
      <RouteFocusProvider><WelcomeSetupProvider><RouteFocusFallback label="Home" /><Replay /></WelcomeSetupProvider></RouteFocusProvider>
    </ResolvedFlagFixture>
  );
}
function show(props: Parameters<typeof App>[0] = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<MemoryRouter><QueryClientProvider client={client}><App {...props} /></QueryClientProvider></MemoryRouter>);
}
const heading = (name: string) => screen.findByRole("heading", { level: 1, name });
const tap = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const answer = (name: RegExp) => fireEvent.click(screen.getByLabelText(name));
const neverOpens = async () => {
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
  expect(screen.queryByRole("main")).toBeNull();
};

describe("first-run setup", () => {
  it("asks three questions, saves each, and opens the app", async () => {
    show();
    const welcome = await heading("Welcome, Maya");
    await waitFor(() => expect(document.activeElement).toBe(welcome));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: "Continue" })).toHaveProperty("disabled", true);
    answer(/^Metric/); tap("Continue");
    const about = await heading("About you");
    await waitFor(() => expect(document.activeElement).toBe(about));
    fireEvent.change(await screen.findByLabelText("Birth year"), { target: { value: "1990" } });
    fireEvent.change(screen.getByLabelText("Sex"), { target: { value: "male" } });
    tap("Continue");
    await heading("What brings you here?");
    answer(/^Store documents/); answer(/^Manage a condition/); tap("Open DossierMD");
    await waitFor(() => expect(screen.queryByRole("main")).toBeNull());
    expect(auth.save.mock.calls).toEqual([
      [{ unit_system: "metric", temperature_unit: "c", onboarding: { first_steps: "done" } }],
      [{ goals: ["condition", "documents"], onboarding: { welcome: "done" } }],
    ]);
    expect(api.updateMember).toHaveBeenCalledExactlyOnceWith("f1", "self-1", { birth_year: 1990, sex: "male" });
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Home" })));
  });

  it("requires only the units, and offers Sign out until they are saved", async () => {
    show();
    await heading("Welcome, Maya");
    expect(screen.queryByRole("button", { name: /back|skip/i })).toBeNull();
    tap("Sign out");
    expect(auth.logout).toHaveBeenCalledTimes(1);
    answer(/^Imperial/); tap("Continue");
    await heading("About you"); tap("Skip");
    await heading("What brings you here?"); tap("Open DossierMD");
    await waitFor(() => expect(screen.queryByRole("main")).toBeNull());
    expect(auth.save.mock.calls[0][0]).toMatchObject({ unit_system: "imperial", temperature_unit: "f" });
    expect(api.updateMember).not.toHaveBeenCalled();
  });

  it("stays on its page with the answers when a save fails", async () => {
    show();
    await heading("Welcome, Maya");
    auth.save.mockRejectedValueOnce(new Error("offline"));
    answer(/^Metric/); tap("Continue");
    expect((await screen.findByRole("alert")).textContent).toBe("Couldn't save your units. Try again.");
    expect(screen.getByLabelText(/^Metric/)).toHaveProperty("checked", true);
    tap("Continue"); await heading("About you");
    vi.mocked(api.updateMember).mockRejectedValueOnce(new Error("offline"));
    fireEvent.change(await screen.findByLabelText("Birth year"), { target: { value: "1985" } });
    tap("Continue");
    expect((await screen.findByRole("alert")).textContent).toBe("Couldn't save. Try again, or skip this for now.");
    expect(screen.getByLabelText("Birth year")).toHaveProperty("value", "1985");
    tap("Skip"); await heading("What brings you here?");
    auth.save.mockRejectedValueOnce(new Error("offline"));
    answer(/^Store documents/); tap("Open DossierMD");
    expect((await screen.findByRole("alert")).textContent).toBe("Couldn't save your choices.");
    expect(screen.getByLabelText(/^Store documents/)).toHaveProperty("checked", true);
    tap("Open without saving");
    await waitFor(() => expect(screen.queryByRole("main")).toBeNull());
  });

  it("explains an impossible birth year and holds Continue", async () => {
    show();
    await heading("Welcome, Maya"); answer(/^Metric/); tap("Continue"); await heading("About you");
    fireEvent.change(await screen.findByLabelText("Birth year"), { target: { value: "1700" } });
    expect(screen.getByText(/^Enter a year from \d{4} on, like 1990\.$/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Continue" })).toHaveProperty("disabled", true);
  });

  it("hides the family goal in a one-person space", async () => {
    caps.soloMembers = true;
    show();
    await heading("Welcome, Maya"); answer(/^Metric/); tap("Continue"); await heading("About you"); tap("Skip");
    await heading("What brings you here?");
    expect(screen.getAllByRole("checkbox")).toHaveLength(3);
    expect(screen.queryByText("Track my family")).toBeNull();
  });

  it("opened again from Settings, shows what is stored and can be left", async () => {
    auth.me = { ...NEW, unit_system: "imperial", goals: ["documents", "unknown"], onboarding: { welcome: "done" } };
    show();
    const replay = screen.getByRole("button", { name: "Replay setup" });
    replay.focus(); fireEvent.click(replay);
    await heading("Welcome, Maya");
    expect(screen.getByLabelText(/^Imperial/)).toHaveProperty("checked", true);
    expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
    tap("Continue"); await heading("About you");
    // The same units again leave a temperature unit chosen in Settings alone.
    expect(auth.save.mock.calls[0][0]).toEqual({ unit_system: "imperial", onboarding: { first_steps: "done" } });
    tap("Skip"); await heading("What brings you here?");
    expect(screen.getByLabelText(/^Store documents/)).toHaveProperty("checked", true);
    tap("Back"); await heading("About you"); tap("Back"); await heading("Welcome, Maya"); tap("Back");
    await waitFor(() => expect(screen.queryByRole("main")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(replay));
    expect(auth.me.onboarding).toEqual({ welcome: "done", first_steps: "done" });
  });
});

describe("when setup opens by itself", () => {
  it.each<[string, Partial<Me>]>([
    ["has its units", { unit_system: "metric" }],
    ["was set up before", { onboarding: { welcome: "skipped" } }],
    ["hasn't accepted the disclaimer", { disclaimer_acknowledged_at: null }],
  ])("not for an account that %s, and reads nothing for it", async (_name, over) => {
    auth.me = { ...NEW, ...over };
    show(); await neverOpens();
    expect(api.listRecords).not.toHaveBeenCalled();
  });

  it("not while a private entry this device can't open was left out", async () => {
    notePrivateOmitted("/families/f1/records?limit=1", true);
    show(); await neverOpens();
    clearPrivateOmitted();
  });

  it("not for a viewer", async () => { show({ role: "viewer" }); await neverOpens(); });

  it.each(["listRecords", "listMeasurements", "listSupplements", "listDocuments", "listCollections"] as const)(
    "not while %s holds something or can't be read", async (read) => {
      vi.mocked(api[read]).mockResolvedValue([{ id: "x" }] as never);
      show({ flags: { medications: true, documents: true } }); await neverOpens(); cleanup();
      vi.mocked(api[read]).mockRejectedValue(new Error("offline"));
      show({ flags: { medications: true, documents: true } }); await neverOpens();
    });

  it("with Documents and Medications switched off, without reading them", async () => {
    show({ flags: { documents: false, medications: false } });
    await heading("Welcome, Maya");
    expect(api.listDocuments).not.toHaveBeenCalled();
    expect(api.listSupplements).not.toHaveBeenCalled();
  });
});
