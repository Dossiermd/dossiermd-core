import { FeatureFlagProvider } from "@/lib/featureFlags";
import { RouteFocusProvider, RouteFocusFallback, useRouteFocus } from "@/components/RouteFocus";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, type RouteObject } from "react-router-dom";
import { APP_ROUTES } from "@/App";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, sessionEpoch } from "@/lib/api";
import { clearUserFormatPreferences, setUserFormatPreferences, setUserTempUnit } from "@/lib/utils";
import { todayIso } from "@/lib/cycle";
import { CyclePage } from "./CyclePage";
import { completeHistoryOf, historyPageOf } from "@/lib/historyPage";

const hidden = vi.hoisted(() => ({ keys: ["cycle"] }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1", hidden_features: hidden.keys } }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f1" } }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m1" }) }));
const role = vi.hoisted(() => ({ canEdit: true }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => role }));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api,
    listMembers: vi.fn(), listCycle: vi.fn(), listPregnancies: vi.fn(),
    getCyclePreference: vi.fn(), unitUsage: vi.fn(), featureFlags: vi.fn(),
  } };
});
// The real App.tsx wiring, not a copy: the leaf elements of the two routes, found in APP_ROUTES.
const realRoute = (routes: RouteObject[], path: string): RouteObject | undefined => {
  for (const r of routes) {
    if (r.path === path) return r;
    const hit = r.children && realRoute(r.children, path);
    if (hit) return hit;
  }
};
const intimacyRoutes = (
  <Routes>
    <Route path="/intimacy/:memberId?" element={realRoute(APP_ROUTES, "intimacy/:memberId?")!.element} />
    <Route path="/cycle/:memberId?" element={realRoute(APP_ROUTES, "cycle/:memberId?")!.element} />
    <Route path="/" element={<h1>Home</h1>} />
  </Routes>
);
beforeEach(() => {
  hidden.keys = ["cycle"];
  vi.mocked(api.listMembers).mockResolvedValue([{ id: "m1", user_id: "u1", sex: "male", display_name: "Robert" }] as never);
  vi.mocked(api.listCycle).mockResolvedValue([{ id: "c1", member_id: "m1", logged_on: "2026-10-01", sexual_activity: "protected", symptoms: [] }] as never);
  vi.mocked(api.featureFlags).mockResolvedValue({ cycle: false, intimacy_log: true });
});

it("respects the person's hidden intimacy feature", async () => {
  hidden.keys = ["cycle", "intimacy_log"];
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["feature-flags", "u1", sessionEpoch(), "f1"], { cycle: false, intimacy_log: true });
  render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter initialEntries={["/intimacy/m1"]}>
    {intimacyRoutes}
  </MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
  expect(await screen.findByText("Intimacy quick-log is switched off")).toBeTruthy();
  expect(api.listCycle).not.toHaveBeenCalled();
});

it("redirects when the intimacy feature is disabled", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["feature-flags", "u1", sessionEpoch(), "f1"], { cycle: false, intimacy_log: false });
  render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter initialEntries={["/intimacy/m1"]}>
    {intimacyRoutes}
  </MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
  expect(await screen.findByRole("heading", { name: "Home" })).toBeTruthy();
  expect(api.listCycle).not.toHaveBeenCalled();
});
afterEach(() => { cleanup(); vi.clearAllMocks(); setUserTempUnit(null); });

it("shows intimacy days for a man with no period data while Cycle is disabled and hidden", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter initialEntries={["/intimacy/m1"]}>
    {intimacyRoutes}
  </MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
  expect(await screen.findByText("Protected")).toBeTruthy();
  expect(screen.getByRole("heading", { level: 1, name: "Intimacy" })).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/cycle|period/i);
  expect(screen.queryByText(/Log your most recent period/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Log today" })).toBeNull();
  expect(api.listCycle).toHaveBeenCalledWith("f1", "m1", true);
  expect(api.listPregnancies).not.toHaveBeenCalled();
  expect(api.getCyclePreference).not.toHaveBeenCalled();
});

it("lists a damaged day on the Intimacy page, the only day it can delete", async () => {
  const damaged = { id: "c2", member_id: "m1", logged_on: "2026-10-02", symptoms: [], updated_at: "2026-10-02T08:00:00Z", unreadable: "damaged" };
  vi.mocked(api.listCycle).mockResolvedValue([damaged, { ...damaged, id: "c3", logged_on: "2026-10-01", unreadable: null, sexual_activity: "protected" }] as never);
  const del = vi.spyOn(api, "deleteCycle").mockResolvedValue(undefined as never);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter initialEntries={["/intimacy/m1"]}>
    {intimacyRoutes}
  </MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Delete entry" }));
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete day" }));
  await waitFor(() => expect(del).toHaveBeenCalledWith("f1", { id: "c2", updated_at: damaged.updated_at }));
});

it("sends the old Cycle intimacy bookmark to the Intimacy page, keeping the person", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter initialEntries={["/cycle/m1?view=intimacy"]}>
    {intimacyRoutes}
    <LocationProbe />
  </MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
  expect(await screen.findByRole("heading", { level: 1, name: "Intimacy" })).toBeTruthy();
  expect(screen.getByTestId("loc").textContent).toBe("/intimacy/m1");
});

it("offers Log intimacy on the page itself, opening the existing dialog, with Cycle off", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter initialEntries={["/intimacy/m1"]}>
    {intimacyRoutes}
  </MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /Log intimacy/ }));
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByRole("button", { name: "Protected" })).toBeTruthy();
  expect(within(dialog).getByRole("button", { name: "Unprotected" })).toBeTruthy();
});

it("says plainly, without naming Cycle, where entries are kept when there are none", async () => {
  vi.mocked(api.listCycle).mockResolvedValue([] as never);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter initialEntries={["/intimacy/m1"]}>
    {intimacyRoutes}
  </MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
  expect(await screen.findByText(/Entries are saved here, and never included in reports or shares\./)).toBeTruthy();
});

describe("CyclePage account reminder clocks", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "UTC" }, { locale: "en-US", timezone: "America/New_York" });
  });
  afterEach(() => { clearUserFormatPreferences(); vi.useRealTimers(); });

  it.each([["08:05", "Daily at 08:05 — “Log your cycle”", "Daily at 8:05 AM — “Log your cycle”"], [null, "Daily — “Log your cycle”", "Daily — “Log your cycle”"], ["bad-clock", "Daily at Time unavailable — “Log your cycle”", "Daily at Time unavailable — “Log your cycle”"]])(
    "formats reminders and updates them in place: %s", (clock, gb, us) => {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
      client.setQueryData(["members", "f1"], [{ id: "m1", user_id: "u1", sex: "female", display_name: "Alice" }]);
      client.setQueryData(["cycle", "f1", "m1"], [{ id: "log", member_id: "m1", logged_on: "2026-06-21", flow: "light", symptoms: [] }]);
      client.setQueryData(["pregnancies", "f1", "m1"], completeHistoryOf([]));
      client.setQueryData(["cycle-preference", "f1", "m1"], {});
      client.setQueryData(["usage", "f1"], {});
      client.setQueryData(["events", "f1", "m1", "with-off"], [{ id: "clock-event", member_id: "m1", event_type: "cycle", status: "scheduled", scheduled_for: "2026-06-22", scheduled_time: clock }]);
      render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter><CyclePage /></MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
      expect(screen.getByText(gb!)).toBeTruthy();
      act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }, { locale: "en-GB", timezone: "Asia/Kathmandu" }));
      expect(screen.getByText(us!)).toBeTruthy();
    },
  );
});

// DECIMAL_FORM_CASE D21.bbt
it.each([["c", "36,2", 36.2], ["f", "97,2", (97.2 - 32) * 5 / 9]] as const)("BBT %s commaAndDotReachTheRealSave and malformedNonblankBlocksTheRealSave", async (unit, raw, expected) => {
  setUserTempUnit(unit);
  vi.mocked(api.unitUsage).mockResolvedValue({} as never);
  const save = vi.spyOn(api, "logCycle").mockResolvedValue({} as never);
  const client = new QueryClient({defaultOptions:{queries:{retry:false,staleTime:Infinity}}});
  vi.spyOn(client, "invalidateQueries").mockResolvedValue();
  for (const [key, value] of [["members", [{id:"m1",is_self:true,sex:"female",display_name:"Maya"}]], ["cycle", []], ["pregnancies", []], ["cycle-preference", {}], ["usage", {}], ["events", []]] as const) client.setQueryData(key === "members" || key === "usage" ? [key,"f1"] : [key,"f1","m1"],value);
  render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter><CyclePage /></MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button",{name:"Log today"}));
  fireEvent.click(screen.getByText("Fertility & temperature (optional)"));
  const field = screen.getByLabelText(`Basal temp (${unit === "c" ? "°C" : "°F"})`) as HTMLInputElement;
  fireEvent.change(field,{target:{value:"1e3"}}); fireEvent.click(screen.getByRole("button", {name:"Save entry"}));
  expect(field.value).toBe("1e3"); expect(save).not.toHaveBeenCalled();
  fireEvent.change(field,{target:{value:raw}});
  // Save also waits for the family's privacy default.
  await waitFor(() => expect((screen.getByRole("button", {name:"Save entry"}) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole("button", {name:"Save entry"}));
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(save.mock.calls[0][1].member_id).toBe("m1");
  expect(save.mock.calls[0][1].bbt).toBeCloseTo(expected, 10);
  save.mockRestore();
});


function LocationProbe() {
  return <span data-testid="loc">{useLocation().pathname}</span>;
}
function FocusPageHeading() {
  const { requestHeadingFocus } = useRouteFocus();
  return <button onClick={requestHeadingFocus}>Focus page heading</button>;
}
it.each([false, true])("registers its real h1 for route focus instead of the shell fallback (intimacy=%s)", async intimacy => {
  hidden.keys = [];
  const client = new QueryClient({defaultOptions: {queries: {retry: false, staleTime: Infinity}}});
  client.setQueryData(["feature-flags", "u1", sessionEpoch(), "f1"], { cycle: true, intimacy_log: true });
  for (const [key, value] of [["members", [{id: "m1", is_self: true, sex: "female", display_name: "Maya"}]], ["cycle", []], ["pregnancies", []], ["cycle-preference", {}], ["usage", {}], ["events", []]] as const)
    client.setQueryData(key === "members" || key === "usage" ? [key,"f1"] : [key,"f1","m1"], value);
  render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter initialEntries={[intimacy ? "/intimacy/m1" : "/cycle/m1"]}>
    <RouteFocusProvider><RouteFocusFallback /><FocusPageHeading /><CyclePage intimacy={intimacy} /></RouteFocusProvider>
  </MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
  await waitFor(() => expect(screen.queryByRole("heading", {name: "Health record"})).toBeNull());
  const heading = screen.getByRole("heading", {level: 1, name: intimacy ? "Intimacy" : "Cycle"});
  fireEvent.click(screen.getByRole("button", {name: "Focus page heading"}));
  await waitFor(() => expect(document.activeElement).toBe(heading));
});

// The cycle logger freezes its whole-day body (mood, notes, privacy) once.
// After a committed save whose answer was lost, Retry sends the original key and bytes to
// logCycle even when the committed day lands in a background read.
it("retries a lost whole-day cycle save with its original key and body", async () => {
  vi.mocked(api.unitUsage).mockResolvedValue({ default_private: false } as never);
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const save = vi.spyOn(api, "logCycle")
    .mockRejectedValueOnce(new TypeError("Fictional response lost after commit"))
    .mockResolvedValue({ id: "c-saved", idempotent_replay: true } as never);
  try {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    for (const [key, value] of [["members", [{ id: "m1", is_self: true, sex: "female", display_name: "Maya" }]], ["cycle", []], ["pregnancies", []], ["cycle-preference", {}], ["usage", {}], ["events", []]] as const) client.setQueryData(key === "members" || key === "usage" ? [key, "f1"] : [key, "f1", "m1"], value);
    render(<QueryClientProvider client={client}><MemoryRouter><CyclePage /></MemoryRouter></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
    fireEvent.click(within(screen.getByRole("radiogroup", { name: "Mood" })).getByRole("radio", { name: "calm" }));
    const keepPrivate = screen.getByRole("checkbox", { name: /Keep this day private/ }) as HTMLInputElement;
    await waitFor(() => expect(keepPrivate.disabled).toBe(false));
    fireEvent.click(keepPrivate);
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "Fictional cycle note café 🌱" } });
    fireEvent.click(screen.getByRole("button", { name: "Save entry" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect((await screen.findByRole("alert")).textContent).toContain("We couldn't confirm whether this was saved. Your details are still here.");
    expect(screen.getByLabelText("Notes").matches(":disabled")).toBe(true);
    act(() => client.setQueryData(["cycle", "f1", "m1"], [{ id: "c-saved", member_id: "m1", logged_on: "2026-10-16", flow: null, mood: "calm", notes: "Fictional cycle note café 🌱", symptoms: [], exclude_from_processing: true }]));
    expect((screen.getByLabelText("Notes") as HTMLTextAreaElement).value).toBe("Fictional cycle note café 🌱");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    const [first, second] = save.mock.calls;
    expect(second).toEqual(first);
    expect(first[1]).toMatchObject({ member_id: "m1", logged_on: "2026-10-16", mood: "calm", notes: "Fictional cycle note café 🌱", exclude_from_processing: true });
    expect((first[2] as { idempotencyKey?: string } | undefined)?.idempotencyKey).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  } finally { save.mockRestore(); vi.useRealTimers(); }
});

// A viewer reads any day: only the entries are closed to them, never the date.
it("lets a viewer pick a day in the log without letting them change it", async () => {
  role.canEdit = false;
  try {
    const today = todayIso();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    for (const [key, value] of [["members", [{ id: "m1", is_self: true, sex: "female", display_name: "Maya" }]], ["cycle", [{ id: "c1", member_id: "m1", logged_on: today, flow: "light", notes: "seen", symptoms: [] }]], ["pregnancies", []], ["cycle-preference", {}], ["usage", {}], ["events", []]] as const) client.setQueryData(key === "members" || key === "usage" ? [key, "f1"] : [key, "f1", "m1"], value);
    const { container } = render(<QueryClientProvider client={client}><MemoryRouter><CyclePage /></MemoryRouter></QueryClientProvider>);
    fireEvent.click(container.querySelector(`[data-date="${today}"]`)!);
    const date = await screen.findByLabelText("Date");
    expect(date.matches(":disabled")).toBe(false);
    expect(screen.getByLabelText("Notes").matches(":disabled")).toBe(true);
    expect(screen.queryByRole("button", { name: "Update entry" })).toBeNull();
  } finally { role.canEdit = true; }
});

// A whole-day save names the version of the day its form was filled from, so a stale tab
// can't replace a newer day: the server's 409 `cycle_day_conflict` puts the saved day back on
// screen to review, and the next save names that newer version.
it("sends the revision it read, and reviews a day another device changed", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const { ApiError } = await import("@/lib/api");
  const older = { id: "c1", member_id: "m1", logged_on: "2026-10-16", flow: "light", notes: "older", symptoms: [], exclude_from_processing: false, updated_at: "2026-10-16T08:00:00.000001Z" };
  const newer = { ...older, flow: "heavy", notes: "from the phone", updated_at: "2026-10-16T09:00:00.000002Z" };
  const save = vi.spyOn(api, "logCycle")
    .mockRejectedValueOnce(new ApiError(409, "conflict", { code: "cycle_day_conflict", message: "x" }, true))
    .mockResolvedValue({ ...newer, notes: "mine" } as never);
  try {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    vi.spyOn(client, "invalidateQueries").mockImplementation(async () => { client.setQueryData(["cycle", "f1", "m1"], [newer]); });
    for (const [key, value] of [["members", [{ id: "m1", is_self: true, sex: "female", display_name: "Maya" }]], ["cycle", [older]], ["pregnancies", []], ["cycle-preference", {}], ["usage", {}], ["events", []]] as const) client.setQueryData(key === "members" || key === "usage" ? [key, "f1"] : [key, "f1", "m1"], value);
    render(<QueryClientProvider client={client}><MemoryRouter><CyclePage /></MemoryRouter></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "mine" } });
    // A background read brings the newer day while the edit is open: the edit keeps its base.
    act(() => client.setQueryData(["cycle", "f1", "m1"], [newer]));
    fireEvent.click(screen.getByRole("button", { name: "Update entry" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][1]).toMatchObject({ notes: "mine", expected_updated_at: older.updated_at });
    expect((await screen.findByRole("alert")).textContent).toContain("This day changed on another device. Review it before saving.");
    expect((screen.getByLabelText("Notes") as HTMLTextAreaElement).value).toBe("from the phone");
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "mine" } });
    fireEvent.click(screen.getByRole("button", { name: "Update entry" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save.mock.calls[1][1]).toMatchObject({ notes: "mine", flow: "heavy", expected_updated_at: newer.updated_at });
  } finally { save.mockRestore(); vi.useRealTimers(); }
});

describe("a day that can't be opened", () => {
  const blank = { member_id: "m1", flow: null, notes: null, mood: null, symptoms: [], exclude_from_processing: false };
  const damaged = { ...blank, id: "c1", logged_on: "2026-10-16", unreadable: "damaged", updated_at: "2026-10-16T08:00:00.000001Z" };
  const locked = { ...blank, id: "c2", logged_on: "2026-10-15", unreadable: "locked", updated_at: "2026-10-15T08:00:00.000001Z" };
  const NOTE = "The entry saved for this day is damaged and can't be opened.";
  let client: QueryClient;
  beforeEach(() => {
    vi.mocked(api.unitUsage).mockResolvedValue({ default_private: false } as never);
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
    vi.mocked(api.listCycle).mockResolvedValue([damaged, locked] as never);
    client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    for (const [key, value] of [["members", [{ id: "m1", is_self: true, sex: "female", display_name: "Maya" }]], ["cycle", [damaged, locked]], ["pregnancies", []], ["cycle-preference", {}], ["usage", {}], ["events", []]] as const) client.setQueryData(key === "members" || key === "usage" ? [key, "f1"] : [key, "f1", "m1"], value);
    render(<QueryClientProvider client={client}><MemoryRouter><CyclePage /></MemoryRouter></QueryClientProvider>);
  });
  afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

  it("is listed, and a damaged one is replaced only after a question", async () => {
    const save = vi.spyOn(api, "logCycle").mockResolvedValue({ ...damaged, unreadable: null, flow: "light" } as never);
    expect(screen.getByText(NOTE)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
    expect((await screen.findByRole("alert")).textContent).toBe(NOTE);
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "again" } });
    fireEvent.click(screen.getByRole("button", { name: "Replace entry" }));
    expect(save).not.toHaveBeenCalled();
    const question = (await screen.findByText("Replace the damaged entry?")).closest("[role]") as HTMLElement;
    fireEvent.click(within(question).getByRole("button", { name: "Replace entry" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][1]).toMatchObject({ notes: "again", replace_unreadable: true, expected_updated_at: damaged.updated_at });
  });

  it("never replaces a day that opens after all from a form that showed it as damaged", async () => {
    const { ApiError } = await import("@/lib/api");
    const save = vi.spyOn(api, "logCycle").mockRejectedValue(new ApiError(409, "x", { code: "cycle_day_conflict", message: "x" }, true));
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "again" } });
    const opened = [{ ...damaged, unreadable: null, notes: "there all along" }];
    vi.mocked(api.listCycle).mockResolvedValue(opened as never);
    act(() => client.setQueryData(["cycle", "f1", "m1"], opened));
    fireEvent.click(screen.getByRole("button", { name: "Replace entry" }));
    const question = await screen.findByText("Replace the damaged entry?");
    fireEvent.click(within(question.closest("[role]") as HTMLElement).getByRole("button", { name: "Replace entry" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    // The server refuses the flag on a day that opens, and the form shows that day.
    expect(save.mock.calls[0][1]).toMatchObject({ replace_unreadable: true });
    await waitFor(() => expect((screen.getByLabelText("Notes") as HTMLTextAreaElement).value).toBe("there all along"));
  });

  it("asks before a damaged day is cleared, and offers neither for a locked one", async () => {
    const del = vi.spyOn(api, "deleteCycle").mockResolvedValue(undefined as never);
    expect(screen.getAllByRole("button", { name: "Delete entry" })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "again" } });
    fireEvent.click(await screen.findByRole("button", { name: "Clear this day" }));
    expect(del).not.toHaveBeenCalled();
    expect(await screen.findByText("What it says can't be shown. Deleting it removes it for good.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Delete day" }));
    await waitFor(() => expect(del).toHaveBeenCalledWith("f1", { id: "c1", updated_at: damaged.updated_at }));
    // The form was a replacement for the day that is gone.
    await waitFor(() => expect((screen.getByLabelText("Notes") as HTMLTextAreaElement).value).toBe(""));
  });

  it("shows the saved day when the one being cleared was changed elsewhere", async () => {
    const { ApiError } = await import("@/lib/api");
    vi.spyOn(api, "deleteCycle").mockRejectedValue(new ApiError(409, "x", { code: "cycle_day_conflict", message: "x" }, true));
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "again" } });
    fireEvent.click(await screen.findByRole("button", { name: "Clear this day" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete day" }));
    await waitFor(() => expect((screen.getByLabelText("Notes") as HTMLTextAreaElement).value).toBe(""));
  });

  it("keeps the form for a locked day shut", async () => {
    fireEvent.click(screen.getByText(/locked with a key that isn't available here/));
    expect((await screen.findByLabelText("Notes")).matches(":disabled")).toBe(true);
    expect(screen.getByRole("button", { name: "Update entry" }).matches(":disabled")).toBe(true);
  });
});

it("keeps what was typed when the day holds a private entry this device can't open", async () => {
  vi.mocked(api.unitUsage).mockResolvedValue({ default_private: false } as never);
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const { ApiError } = await import("@/lib/api");
  const save = vi.spyOn(api, "logCycle").mockRejectedValue(new ApiError(409, "x", { code: "cycle_day_private", message: "x" }, true));
  try {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    for (const [key, value] of [["members", [{ id: "m1", is_self: true, sex: "female", display_name: "Maya" }]], ["cycle", []], ["pregnancies", []], ["cycle-preference", {}], ["usage", {}], ["events", []]] as const) client.setQueryData(key === "members" || key === "usage" ? [key, "f1"] : [key, "f1", "m1"], value);
    render(<QueryClientProvider client={client}><MemoryRouter><CyclePage /></MemoryRouter></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
    const keepPrivate = screen.getByRole("checkbox", { name: /Keep this day private/ }) as HTMLInputElement;
    await waitFor(() => expect(keepPrivate.disabled).toBe(false));
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "mine" } });
    fireEvent.click(screen.getByRole("button", { name: "Save entry" }));
    expect((await screen.findByRole("alert")).textContent).toBe("This day already has a private entry, and this device doesn't have the key for it.");
    const notes = screen.getByLabelText("Notes") as HTMLTextAreaElement;
    expect(notes.value).toBe("mine");
    expect(notes.matches(":disabled")).toBe(false);
  } finally { save.mockRestore(); vi.useRealTimers(); }
});


it("edits after a save against the revision that save returned, before any refetch", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const day = { id: "c1", member_id: "m1", logged_on: "2026-10-16", flow: "light", notes: "first", symptoms: [], exclude_from_processing: false, updated_at: "2026-10-16T08:00:00.000001Z" };
  const saved = { ...day, notes: "second", updated_at: "2026-10-16T12:00:00.000003Z" };
  const save = vi.spyOn(api, "logCycle").mockResolvedValue(saved as never);
  try {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    // The refetch never lands: only the save's own answer can move the revision.
    vi.spyOn(client, "invalidateQueries").mockImplementation(async () => {});
    for (const [key, value] of [["members", [{ id: "m1", is_self: true, sex: "female", display_name: "Maya" }]], ["cycle", [day]], ["pregnancies", []], ["cycle-preference", {}], ["usage", {}], ["events", []]] as const) client.setQueryData(key === "members" || key === "usage" ? [key, "f1"] : [key, "f1", "m1"], value);
    render(<QueryClientProvider client={client}><MemoryRouter><CyclePage /></MemoryRouter></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "second" } });
    fireEvent.click(screen.getByRole("button", { name: "Update entry" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][1]).toMatchObject({ expected_updated_at: day.updated_at });
    await waitFor(() => expect(screen.queryByLabelText("Notes")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "third" } });
    fireEvent.click(screen.getByRole("button", { name: "Update entry" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save.mock.calls[1][1]).toMatchObject({ notes: "third", expected_updated_at: saved.updated_at });
  } finally { save.mockRestore(); vi.useRealTimers(); }
});

it("closes the editor when a replayed save answers only its id", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const day = { id: "c1", member_id: "m1", logged_on: "2026-10-16", flow: "light", notes: "first", symptoms: [], exclude_from_processing: false, updated_at: "2026-10-16T08:00:00.000001Z" };
  const save = vi.spyOn(api, "logCycle").mockResolvedValue({ id: "c1", idempotent_replay: true } as never);
  try {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    vi.spyOn(client, "invalidateQueries").mockImplementation(async () => {});
    for (const [key, value] of [["members", [{ id: "m1", is_self: true, sex: "female", display_name: "Maya" }]], ["cycle", [day]], ["pregnancies", []], ["cycle-preference", {}], ["usage", {}], ["events", []]] as const) client.setQueryData(key === "members" || key === "usage" ? [key, "f1"] : [key, "f1", "m1"], value);
    render(<QueryClientProvider client={client}><MemoryRouter><CyclePage /></MemoryRouter></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "second" } });
    fireEvent.click(screen.getByRole("button", { name: "Update entry" }));
    await waitFor(() => expect(screen.queryByLabelText("Notes")).toBeNull());
    expect(client.getQueryData(["cycle", "f1", "m1"])).toEqual([day]);
  } finally { save.mockRestore(); vi.useRealTimers(); }
});

// A new day follows the family's "Private by default", read afresh when the logger opens.
// TWIN: Android CycleDayCaptureTest, iOS CycleDayEditorSeedTests.
describe("Keep this day private while the family's default loads", () => {
  const TODAY = "2026-10-16";
  const toggle = () => screen.getByRole("checkbox", { name: /Keep this day private/ }) as HTMLInputElement;
  const saveButton = () => screen.getByRole("button", { name: /^(Save|Update) entry$/ }) as HTMLButtonElement;
  const type = (value: string) => fireEvent.change(screen.getByLabelText("Notes"), { target: { value } });
  let save: ReturnType<typeof vi.spyOn>;
  /** `cached` is the answer an earlier page left behind. */
  const openToday = (cached: { default_private: boolean } | null, days: object[] = []) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    client.setQueryData(["members", "f1"], [{ id: "m1", is_self: true, sex: "female", display_name: "Maya" }]);
    for (const [key, value] of [["cycle", days], ["pregnancies", []], ["cycle-preference", {}], ["events", []]] as const) client.setQueryData([key, "f1", "m1"], value);
    if (cached) client.setQueryData(["usage", "f1"], cached);
    vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    render(<QueryClientProvider client={client}><MemoryRouter><CyclePage /></MemoryRouter></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
  };
  const sentPrivacy = async () => {
    fireEvent.click(saveButton());
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    return (save.mock.calls[0] as unknown[])[1];
  };
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(`${TODAY}T12:00:00Z`));
    save = vi.spyOn(api, "logCycle").mockResolvedValue({ id: "c1", idempotent_replay: true } as never);
  });
  afterEach(() => { save.mockRestore(); vi.useRealTimers(); });

  it.each([null, { default_private: false }])("holds, private, until a slow default answers, even after an edit (cached: %j)", async (cached) => {
    let answer!: (usage: { default_private: boolean }) => void;
    vi.mocked(api.unitUsage).mockReturnValue(new Promise((ok) => { answer = ok; }) as never);
    openToday(cached);
    type("written while loading");
    expect([toggle().checked, toggle().disabled, saveButton().disabled]).toEqual([true, true, true]);
    await act(async () => answer({ default_private: true }));
    await waitFor(() => expect(saveButton().disabled).toBe(false));
    expect(toggle().checked).toBe(true);
    expect(await sentPrivacy()).toMatchObject({ notes: "written while loading", exclude_from_processing: true });
  });

  it("follows a family default that is off, and leaves that choice to the server", async () => {
    vi.mocked(api.unitUsage).mockResolvedValue({ default_private: false } as never);
    openToday(null);
    type("ordinary day");
    await waitFor(() => expect(saveButton().disabled).toBe(false));
    expect(toggle().checked).toBe(false);
    expect(await sentPrivacy()).toMatchObject({ exclude_from_processing: undefined });
  });

  it("sends an \"off\" the person chose", async () => {
    vi.mocked(api.unitUsage).mockResolvedValue({ default_private: true } as never);
    openToday(null);
    await waitFor(() => expect(toggle().disabled).toBe(false));
    fireEvent.click(toggle());
    expect(await sentPrivacy()).toMatchObject({ exclude_from_processing: false });
  });

  it("stays private when the default can't be read, whatever was cached", async () => {
    vi.mocked(api.unitUsage).mockRejectedValue(new Error("offline"));
    openToday({ default_private: false });
    await waitFor(() => expect(saveButton().disabled).toBe(false));
    expect([toggle().checked, toggle().disabled]).toEqual([true, false]);
    expect(await sentPrivacy()).toMatchObject({ exclude_from_processing: true });
  });

  it("a saved day keeps its own privacy and never waits for the default", async () => {
    vi.mocked(api.unitUsage).mockReturnValue(new Promise(() => {}) as never);
    openToday(null, [{ id: "c1", member_id: "m1", logged_on: TODAY, notes: "saved", symptoms: [], exclude_from_processing: false, updated_at: "2026-10-16T08:00:00.000001Z" }]);
    expect([toggle().checked, toggle().disabled, saveButton().disabled]).toEqual([false, false, false]);
    expect(await sentPrivacy()).toMatchObject({ exclude_from_processing: false });
  });
});

// No phase and no prediction until the pregnancies AND the contraception setting were read.
// TWIN: Android CycleScreen's statsBasis tests, iOS FailedReadEmptyStateTests.
describe("the cycle status waits for what could rule it out", () => {
  const COPY = /Your pregnancies or cycle settings could not be loaded, so the current phase/;
  const period = (start: number) => [0, 1, 2].map((i) => ({
    id: `c${start + i}`, member_id: "m1", logged_on: `2026-06-${String(start + i).padStart(2, "0")}`, flow: "medium", symptoms: [],
  }));
  const failed = () => Promise.reject(new Error("network unavailable"));
  /** Day 12 of the cycle: inside the fertile window unless something rules it out. */
  const show = (flags: Record<string, boolean> = { cycle: true, pregnancy: true }, updatedAt?: number) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["feature-flags", "u1", sessionEpoch(), "f1"], flags, { updatedAt });
    render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter><CyclePage /></MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
  };
  const fertileDays = () => screen.queryAllByRole("button", { name: /fertile/i });
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-12T12:00:00Z"));
    vi.mocked(api.listMembers).mockResolvedValue([{ id: "m1", user_id: "u1", sex: "female", display_name: "Maya" }] as never);
    vi.mocked(api.listCycle).mockResolvedValue(period(1) as never);
    vi.mocked(api.listPregnancies).mockResolvedValue(historyPageOf([] as never));
    vi.mocked(api.getCyclePreference).mockResolvedValue({} as never);
    vi.mocked(api.unitUsage).mockResolvedValue({} as never);
    vi.mocked(api.featureFlags).mockResolvedValue({ cycle: true, pregnancy: true });
    vi.spyOn(api, "listEvents").mockResolvedValue([]);
  });
  afterEach(() => { vi.useRealTimers(); });

  it("marks the fertile window when nothing rules it out", async () => {
    show();
    expect(await screen.findByText("Insights")).toBeTruthy();
    expect(fertileDays().length).toBeGreaterThan(0);
  });

  it("sorts no symptom into the fertile phase over contraception that stops ovulation", async () => {
    vi.mocked(api.listCycle).mockResolvedValue(
      period(1).map((l, i) => (i < 2 ? { ...l, logged_on: `2026-06-1${i}`, flow: null, symptoms: ["headache"] } : l)) as never,
    );
    vi.mocked(api.getCyclePreference).mockResolvedValue({ suppresses_ovulation: true } as never);
    show();
    const card = (await screen.findByText(/mostly in follicular/)).closest<HTMLElement>(".space-y-3")!;
    expect(within(card).getByText("Luteal")).toBeTruthy();
    expect(within(card).queryByText("Fertile window")).toBeNull();
  });

  it("draws none when the contraception setting can't be read, and keeps the logged days", async () => {
    vi.mocked(api.getCyclePreference).mockImplementation(failed);
    show();
    expect(await screen.findByText(COPY)).toBeTruthy();
    expect(screen.getByText(/^Day 12\. Your last logged period started/)).toBeTruthy();
    expect(fertileDays()).toHaveLength(0);
    expect(screen.queryAllByRole("button", { name: /period/i }).length).toBeGreaterThan(0);
    vi.mocked(api.getCyclePreference).mockResolvedValue({ suppresses_ovulation: true } as never);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByText(COPY)).toBeNull());
    expect(fertileDays()).toHaveLength(0);
  });

  it("counts no cycle day either when the pregnancies can't be read", async () => {
    vi.mocked(api.listPregnancies).mockImplementation(failed);
    show();
    expect(await screen.findByText(COPY)).toBeTruthy();
    expect(screen.queryByText(/^Day 12/)).toBeNull();
    expect(fertileDays()).toHaveLength(0);
  });

  it("doesn't offer the first-run preview while a pregnancy could be hidden", async () => {
    vi.mocked(api.listCycle).mockResolvedValue([]);
    vi.mocked(api.listPregnancies).mockImplementation(failed);
    show();
    expect(await screen.findByText(COPY)).toBeTruthy();
    expect(screen.queryByText("Start tracking your cycle")).toBeNull();
  });

  it("reads no pregnancies when the operator switched them off", async () => {
    vi.mocked(api.featureFlags).mockResolvedValue({ cycle: true, pregnancy: false });
    vi.mocked(api.listPregnancies).mockImplementation(failed);
    show({ cycle: true, pregnancy: false });
    expect(await screen.findByText("Insights")).toBeTruthy();
    expect(api.listPregnancies).not.toHaveBeenCalled();
    expect(screen.queryByText(COPY)).toBeNull();
  });

  it("keeps pregnancies switched off when a later check of the switches fails", async () => {
    vi.mocked(api.featureFlags).mockImplementation(failed);
    vi.mocked(api.listPregnancies).mockImplementation(failed);
    show({ cycle: true, pregnancy: false }, 1);
    expect(await screen.findByText(/Couldn't check whether this page is available/)).toBeTruthy();
    expect(await screen.findByText("Insights")).toBeTruthy();
    expect(api.listPregnancies).not.toHaveBeenCalled();
    expect(screen.queryByText(COPY)).toBeNull();
  });
});

// #130: the list holds two years and 2,000 rows. An older day is read by itself when it is
// opened. TWIN: Android CycleOlderDayTest, iOS CycleDayEditorSeedTests.
describe("a day from before the list", () => {
  const OLD = "2023-05-04";
  const old = { id: "c-old", member_id: "m1", logged_on: OLD, flow: "light", notes: "years ago", lh_test: "positive", symptoms: [], exclude_from_processing: true, updated_at: "2023-05-04T08:00:00.000001Z" };
  const listed = { ...old, id: "c-new", logged_on: "2026-10-10", notes: "recent", exclude_from_processing: false };
  const notes = () => screen.getByLabelText("Notes") as HTMLTextAreaElement;
  let save: ReturnType<typeof vi.spyOn>;
  let read: ReturnType<typeof vi.spyOn>;
  let client: QueryClient;
  const open = () => {
    client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    client.setQueryData(["members", "f1"], [{ id: "m1", is_self: true, sex: "female", display_name: "Maya" }]);
    for (const [key, value] of [["cycle", [listed]], ["pregnancies", []], ["cycle-preference", {}], ["events", []]] as const) client.setQueryData([key, "f1", "m1"], value);
    vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    render(<QueryClientProvider client={client}><MemoryRouter><CyclePage /></MemoryRouter></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Log today" }));
    fireEvent.change(document.getElementById("cy-date")!, { target: { value: OLD } });
  };
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
    vi.mocked(api.unitUsage).mockResolvedValue({ default_private: false } as never);
    save = vi.spyOn(api, "logCycle");
    read = vi.spyOn(api, "getCycleDay");
  });
  afterEach(() => { save.mockRestore(); read.mockRestore(); vi.useRealTimers(); });

  it("shows its saved fields, saves under its revision and stays private", async () => {
    const saved = { ...old, notes: "corrected", updated_at: "2026-10-16T12:00:00.000002Z" };
    read.mockResolvedValue(old as never);
    save.mockResolvedValue(saved as never);
    open();
    await waitFor(() => expect(notes().value).toBe("years ago"));
    expect(read).toHaveBeenCalledWith("f1", "m1", OLD);
    // Its fertility values are on screen, not folded away.
    expect(screen.getByRole("radio", { name: /positive/i })).toBeTruthy();
    fireEvent.change(notes(), { target: { value: "corrected" } });
    fireEvent.click(screen.getByRole("button", { name: "Update entry" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect((save.mock.calls[0] as unknown[])[1]).toMatchObject({
      logged_on: OLD, flow: "light", notes: "corrected", exclude_from_processing: true, expected_updated_at: old.updated_at,
    });
    // The list keeps its own reach; the day's own read holds the new revision.
    await waitFor(() => expect(client.getQueryData(["cycle", "f1", "m1", "day", OLD])).toEqual(saved));
    expect(client.getQueryData(["cycle", "f1", "m1"])).toEqual([listed]);
  });

  it("fills in and saves nothing until a failed read is retried", async () => {
    read.mockRejectedValueOnce(new Error("offline")).mockResolvedValue(null as never);
    save.mockResolvedValue({ id: "c1", idempotent_replay: true } as never);
    open();
    expect(notes().matches(":disabled")).toBe(true);
    expect((await screen.findByRole("alert")).textContent).toBe("Couldn't load this day, so it can't be saved yet.");
    expect(screen.getByRole("button", { name: "Save entry" }).matches(":disabled")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Load this day again" }));
    // No day was saved there: it is a new one, sent as create-only.
    await waitFor(() => expect(notes().matches(":disabled")).toBe(false));
    fireEvent.change(notes(), { target: { value: "remembered" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Save entry" }).matches(":disabled")).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Save entry" }));
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect((save.mock.calls[0] as unknown[])[1]).toMatchObject({ logged_on: OLD, notes: "remembered", expected_updated_at: null });
  });
});
