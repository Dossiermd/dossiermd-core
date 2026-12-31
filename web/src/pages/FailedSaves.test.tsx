// A dialog closed itself, or said nothing out loud, when the save or delete it sent had failed, so
// the person believed the change was made (or lost what they typed). Every case here fails the
// request and asserts the dialog is still open, keeps its input, and announces the failure.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AddFoodDialog } from "@/components/AddFoodDialog";
import { EditRangeDialog } from "@/components/EditRangeDialog";
import { EventDetailBody } from "@/components/EventDetail";
import { ExerciseGoalDialog } from "@/components/ExerciseGoalDialog";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { api, ApiError, NetworkError } from "@/lib/api";
import { completeHistoryOf, historyPageOf } from "@/lib/historyPage";
import { emptyNutrients } from "@/lib/nutrition";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import type { CalendarEvent, Member } from "@/lib/types";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { CyclePage } from "./CyclePage";
import { EpisodesPage } from "./EpisodesPage";
import { ExercisePage } from "./ExercisePage";
import { JournalPage } from "./JournalPage";
import { NewbornPage } from "./NewbornPage";
import { MealsDialog, WaterCard } from "./NutritionPage";
import { PregnancyPage } from "./PregnancyPage";

vi.mock("@/providers/AuthProvider", async () => {
  const { createContext } = await import("react");
  const auth = { user: { id: "u", is_demo: false, hidden_features: [] } };
  return { useAuth: () => auth, AuthContext: createContext(auth) };
});
vi.mock("@/providers/UnitProvider", async () => {
  const { createContext } = await import("react");
  const unit = { activeUnit: { id: "f", name: "Fictional family", role: "owner" }, units: [] };
  return { useUnit: () => unit, UnitContext: createContext(unit) };
});
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m", setMember: () => {} }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true, canManage: true }) }));
vi.mock("@/lib/featureFlags", async (original) => ({
  ...await original<typeof import("@/lib/featureFlags")>(),
  useFeatureFlags: () => () => true,
  useOperatorFlag: () => () => true,
}));

const member = { id: "m", user_id: "u", display_name: "Maya", is_self: true, sex: "female", birth_year: 1990 } as Member;
const DAY = "2026-10-19";
const lost = () => new NetworkError();
const refused = () => new ApiError(422, "not accepted", undefined, true);
/** A refusal that is not DossierMD's own (an appliance's page), so the site's copy is shown. */
const blocked = () => new ApiError(403, "<html>");

function mount(node: ReactNode, data: [unknown[], unknown][] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
  qc.setQueryData(["members", "f"], [member]);
  for (const [key, value] of data) qc.setQueryData(key, value);
  vi.spyOn(qc, "invalidateQueries").mockResolvedValue();
  render(<QueryClientProvider client={qc}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>);
  return qc;
}
const dialog = () => within(screen.getByRole("dialog"));

/** Confirm, fail once (dialog stays, failure announced), confirm again, succeed (dialog closes). */
async function expectConfirmSurvivesFailure(send: { mock: { calls: unknown[][] } }, confirm: string, message: RegExp) {
  fireEvent.click(dialog().getByRole("button", { name: confirm }));
  expect((await dialog().findByRole("alert")).textContent).toMatch(message);
  fireEvent.click(dialog().getByRole("button", { name: confirm }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(send.mock.calls).toHaveLength(2);
  expect(send.mock.calls[1]).toEqual(send.mock.calls[0]);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(`${DAY}T08:05:00Z`));
  setUserFormatPreferences({ country: "GB", timezone: "UTC" }, { locale: "en-GB", timezone: "UTC" });
  // Reads a page starts beyond its seeded ones stay unanswered: never the network.
  vi.stubGlobal("fetch", () => new Promise(() => {}));
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  clearUserFormatPreferences();
  localStorage.clear();
});

describe("ConfirmDialog", () => {
  it("cannot be dismissed while its action runs, so a failure has somewhere to land", () => {
    const close = vi.fn();
    const ui = (loading: boolean) => (
      <ConfirmDialog open onOpenChange={close} title="Delete this?" onConfirm={() => {}} loading={loading} />
    );
    const { rerender } = render(ui(true));
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(close).not.toHaveBeenCalled();
    rerender(ui(false));
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(close).toHaveBeenCalledExactlyOnceWith(false);
  });
});

describe("Newborn bottle dialog", () => {
  const open = () => {
    mount(<NewbornPage />, [[["newborn", "f", "m"], []]]);
    fireEvent.click(screen.getByRole("button", { name: "Bottle / pump" }));
    fireEvent.change(dialog().getByLabelText("Volume (ml)"), { target: { value: "90" } });
  };
  const volume = () => (dialog().getByLabelText("Volume (ml)") as HTMLInputElement).value;

  it("keeps the volume when the answer is lost, and Retry sends the first attempt's time", async () => {
    const save = vi.spyOn(api, "createNewbornLog").mockRejectedValueOnce(lost()).mockResolvedValue({} as never);
    open();
    fireEvent.click(dialog().getByRole("button", { name: "Log" }));
    expect((await dialog().findByRole("alert")).textContent).toContain("We couldn't confirm whether this was saved");
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(volume()).toBe("90");
    vi.setSystemTime(new Date(`${DAY}T08:25:00Z`));
    fireEvent.click(dialog().getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(save.mock.calls[1]).toEqual(save.mock.calls[0]);
    expect(save.mock.calls[0][1]).toMatchObject({ volume_ml: 90, started_at: `${DAY}T08:05:00.000Z`, ended_at: `${DAY}T08:05:00.000Z` });
    // The next bottle starts blank.
    fireEvent.click(screen.getByRole("button", { name: "Bottle / pump" }));
    expect(volume()).toBe("");
  });

  it("a corrected second try keeps the time; closing first makes it a new feed", async () => {
    const save = vi.spyOn(api, "createNewbornLog").mockRejectedValue(refused());
    open();
    fireEvent.click(dialog().getByRole("button", { name: "Log" }));
    await dialog().findByRole("alert");
    vi.setSystemTime(new Date(`${DAY}T08:25:00Z`));
    fireEvent.change(dialog().getByLabelText("Volume (ml)"), { target: { value: "95" } });
    fireEvent.click(dialog().getByRole("button", { name: "Log" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save.mock.calls[1][1]).toMatchObject({ volume_ml: 95, started_at: `${DAY}T08:05:00.000Z` });
    await dialog().findByRole("alert");
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    vi.setSystemTime(new Date(`${DAY}T11:00:00Z`));
    fireEvent.click(screen.getByRole("button", { name: "Bottle / pump" }));
    fireEvent.click(dialog().getByRole("button", { name: "Log" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(3));
    expect(save.mock.calls[2][1]).toMatchObject({ started_at: `${DAY}T11:00:00.000Z` });
  });
});

it("the bottle dialog never shows, or retries, another quick entry's failure", async () => {
  const save = vi.spyOn(api, "createNewbornLog").mockRejectedValueOnce(new ApiError(428, "locked", undefined, true)).mockResolvedValue({} as never);
  mount(<NewbornPage />, [[["newborn", "f", "m"], []]]);
  fireEvent.click(screen.getByRole("button", { name: /Nurse · left/ }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Bottle / pump" }));
  expect(dialog().queryByRole("alert")).toBeNull();
  expect(dialog().queryByRole("button", { name: "Retry" })).toBeNull();
  fireEvent.change(dialog().getByLabelText("Volume (ml)"), { target: { value: "90" } });
  fireEvent.click(dialog().getByRole("button", { name: "Log" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(save.mock.calls[1][1]).toMatchObject({ kind: "bottle", volume_ml: 90 });
});

describe("water Undo", () => {
  const drink = (id: string, time: string, value: number) => ({ id, member_id: "m", metric_type: "other", custom_metric: "hydration", unit: "ml", value,
    canonical_value: null, canonical_unit: null, canonical_status: "custom", canonical_version: 1, measured_at: `${DAY}T${time}:00Z`, source: "manual" });

  it.each([
    ["a lost answer", lost],
    ["a proxy's 404 page", () => new ApiError(404, "<html>")],
    ["a proxy's 408 page", () => new ApiError(408, "<html>")],
  ])("after %s, trying again never removes a second drink", async (_name, unanswered) => {
    let stored = [drink("keep", "07:00", 250), drink("undo", "08:00", 500)];
    vi.spyOn(api, "listMeasurements").mockImplementation(async () => stored as never);
    const del = vi.spyOn(api, "deleteMeasurement").mockImplementationOnce(async () => {
      stored = stored.filter((d) => d.id !== "undo"); // The server removed it; only the answer is lost.
      throw unanswered();
    }).mockRejectedValueOnce(new ApiError(428, "Vault unlock required.", undefined, true))
      .mockRejectedValue(new ApiError(404, "not found", undefined, true));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(<QueryClientProvider client={qc}><MemoryRouter>
      <WaterCard familyId="f" memberId="m" day={DAY} units="metric" targetMl={2000} />
    </MemoryRouter></QueryClientProvider>);
    await screen.findByText(/^750/);
    fireEvent.click(screen.getByRole("button", { name: "Undo last drink" }));
    await screen.findByText(/^250/);
    const again = screen.getByRole("button", { name: "Undo last drink" }) as HTMLButtonElement;
    await waitFor(() => expect(again.disabled).toBe(false));
    fireEvent.click(again);
    await waitFor(() => expect(del).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(again.disabled).toBe(false));
    fireEvent.click(again); // The refused second try did not forget which drink this is about.
    await waitFor(() => expect(del).toHaveBeenCalledTimes(3));
    expect(del.mock.calls.map((c) => c[1])).toEqual(["undo", "undo", "undo"]);
  });

  it("an Undo on another day does not forget the unanswered one", async () => {
    const OTHER = "2026-10-18";
    let stored = [drink("keep", "07:00", 250), drink("lost", "08:00", 500), { ...drink("other", "08:00", 300), measured_at: `${OTHER}T08:00:00Z` }];
    vi.spyOn(api, "listMeasurements").mockImplementation(async () => stored as never);
    const del = vi.spyOn(api, "deleteMeasurement").mockImplementation(async (_family, id) => {
      stored = stored.filter((d) => d.id !== id);
      if (id === "lost") throw lost();
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const ui = (day: string) => <QueryClientProvider client={qc}><MemoryRouter>
      <WaterCard familyId="f" memberId="m" day={day} units="metric" targetMl={2000} />
    </MemoryRouter></QueryClientProvider>;
    const undo = () => screen.getByRole("button", { name: "Undo last drink" }) as HTMLButtonElement;
    const { rerender } = render(ui(DAY));
    await screen.findByText(/^750/);
    fireEvent.click(undo());
    await screen.findByText(/^250/);
    rerender(ui(OTHER));
    await screen.findByText(/^300/);
    await waitFor(() => expect(undo().disabled).toBe(false));
    fireEvent.click(undo());
    await waitFor(() => expect(del).toHaveBeenCalledTimes(2));
    rerender(ui(DAY));
    await screen.findByText(/^250/);
    await waitFor(() => expect(undo().disabled).toBe(false));
    fireEvent.click(undo());
    await waitFor(() => expect(del).toHaveBeenCalledTimes(3));
    expect(del.mock.calls.map((c) => c[1])).toEqual(["lost", "other", "lost"]);
  });

  it("a drink logged after an unanswered Undo is the one the next Undo removes", async () => {
    let stored = [drink("old", "07:00", 250)];
    vi.spyOn(api, "listMeasurements").mockImplementation(async () => stored as never);
    vi.spyOn(api, "createMeasurement").mockImplementation(async () => {
      const made = drink("new", "08:04", 500);
      stored = [...stored, made];
      return made as never;
    });
    const del = vi.spyOn(api, "deleteMeasurement").mockRejectedValueOnce(lost()).mockResolvedValue(undefined as never);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(<QueryClientProvider client={qc}><MemoryRouter>
      <WaterCard familyId="f" memberId="m" day={DAY} units="metric" targetMl={2000} />
    </MemoryRouter></QueryClientProvider>);
    await screen.findByText(/^250/);
    const undo = () => screen.getByRole("button", { name: "Undo last drink" }) as HTMLButtonElement;
    fireEvent.click(undo());
    await waitFor(() => expect(del).toHaveBeenCalledOnce());
    await waitFor(() => expect(undo().disabled).toBe(false));
    fireEvent.change(screen.getByLabelText("Custom amount in ml"), { target: { value: "500" } });
    fireEvent.click(screen.getByRole("button", { name: "Add custom amount" }));
    await screen.findByText(/^750/);
    fireEvent.click(undo());
    await waitFor(() => expect(del).toHaveBeenCalledTimes(2));
    expect(del.mock.calls.map((c) => c[1])).toEqual(["old", "new"]);
  });
});

describe("delete confirmations", () => {
  it("a journal entry that changed since is shown before it can be deleted", async () => {
    const row = (text: string, updated_at: string) =>
      ({ id: "j1", member_id: "m", entry_date: "2026-10-18", text, mood: 3, tags: [], record_ids: [], updated_at });
    const list = vi.spyOn(api, "listJournalEntries").mockResolvedValue([row("What I saw", "r1")] as never);
    const changed = () => new ApiError(409, "This entry changed since you opened it. Nothing was deleted.", { code: "journal_entry_conflict" }, true);
    const del = vi.spyOn(api, "deleteJournalEntry").mockRejectedValueOnce(changed()).mockRejectedValueOnce(changed()).mockResolvedValue(undefined as never);
    mount(<ResolvedFlagFixture familyId="f" userId="u"><JournalPage /></ResolvedFlagFixture>);
    fireEvent.click(await screen.findByRole("button", { name: /^Delete entry for/ }));
    const dialog = await screen.findByRole("dialog");
    const confirm = () => fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));

    // The day can't be read again: the question keeps the version already refused.
    list.mockRejectedValueOnce(new Error("offline"));
    confirm();
    expect(await within(dialog).findByText(/Nothing was deleted/)).toBeTruthy();
    expect(within(dialog).queryByText("Written on the laptop")).toBeNull();

    list.mockResolvedValue([row("Written on the laptop", "r2")] as never);
    confirm();
    expect(await within(dialog).findByText("Written on the laptop")).toBeTruthy();
    expect(del.mock.calls.map((c) => c[1].updated_at)).toEqual(["r1", "r1"]);

    confirm();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(del.mock.calls[2]![1].updated_at).toBe("r2");
  });

  it("a newer journal entry sealed elsewhere is named before it can be deleted", async () => {
    const row = (over: object) =>
      ({ id: "j1", member_id: "m", entry_date: "2026-10-18", text: "", mood: 3, tags: [], record_ids: [], ...over });
    const list = vi.spyOn(api, "listJournalEntries").mockResolvedValue([row({ text: "What I saw", updated_at: "r1" })] as never);
    vi.spyOn(api, "deleteJournalEntry").mockRejectedValue(new ApiError(409, "x", { code: "journal_entry_conflict" }, true));
    mount(<ResolvedFlagFixture familyId="f" userId="u"><JournalPage /></ResolvedFlagFixture>);
    fireEvent.click(await screen.findByRole("button", { name: /^Delete entry for/ }));
    const dialog = await screen.findByRole("dialog");
    list.mockResolvedValue([row({ encrypted_text: "sealed", updated_at: "r2" })] as never);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    expect(await within(dialog).findByText(/sealed with the author's journal key/)).toBeTruthy();
  });

  it("keeping the newer journal entry after a refused delete reads the page again", async () => {
    const row = (text: string, updated_at: string) => ({ id: "j1", member_id: "m", entry_date: DAY, text, mood: null, tags: [], record_ids: [], updated_at });
    const list = vi.spyOn(api, "listJournalEntries").mockResolvedValue([row("What I saw", "r1")] as never);
    vi.spyOn(api, "deleteJournalEntry").mockRejectedValue(new ApiError(409, "x", { code: "journal_entry_conflict" }, true));
    const qc = mount(<ResolvedFlagFixture familyId="f" userId="u"><JournalPage /></ResolvedFlagFixture>);
    fireEvent.click(await screen.findByRole("button", { name: /^Delete/ }));
    list.mockResolvedValue([row("Written on the laptop", "r2")] as never);
    fireEvent.click(dialog().getByRole("button", { name: /^Delete/ }));
    await waitFor(() => expect(dialog().getByText(/Written on the laptop/)).toBeTruthy());
    fireEvent.click(dialog().getByRole("button", { name: "Cancel" }));
    expect(qc.invalidateQueries).toHaveBeenCalledWith({ queryKey: ["journal", "f", "m"] });
  });

  it("a journal entry that is already gone says so", async () => {
    const list = vi.spyOn(api, "listJournalEntries").mockResolvedValue([
      { id: "j1", member_id: "m", entry_date: "2026-10-18", text: "Old", mood: 3, tags: [], record_ids: [], updated_at: "r1" },
    ] as never);
    vi.spyOn(api, "deleteJournalEntry").mockRejectedValue(new ApiError(409, "x", { code: "journal_entry_conflict" }, true));
    mount(<ResolvedFlagFixture familyId="f" userId="u"><JournalPage /></ResolvedFlagFixture>);
    fireEvent.click(await screen.findByRole("button", { name: /^Delete entry for/ }));
    list.mockResolvedValue([]);
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete" }));
    expect(await screen.findByText(/no longer here/)).toBeTruthy();
  });

  it("journal entry", async () => {
    vi.spyOn(api, "listJournalEntries").mockResolvedValue([
      { id: "j1", member_id: "m", entry_date: "2026-10-18", text: "Fictional entry", mood: 3, tags: [], record_ids: [] },
    ] as never);
    const del = vi.spyOn(api, "deleteJournalEntry").mockRejectedValueOnce(blocked()).mockResolvedValue(undefined as never);
    mount(<ResolvedFlagFixture familyId="f" userId="u"><JournalPage /></ResolvedFlagFixture>);
    fireEvent.click(await screen.findByRole("button", { name: /^Delete entry for/ }));
    await expectConfirmSurvivesFailure(del, "Delete", /Could not delete the entry/);
  });

  it("episode: a lost answer is not called a failure", async () => {
    const del = vi.spyOn(api, "deleteEpisode").mockRejectedValueOnce(lost()).mockResolvedValue(undefined as never);
    mount(<EpisodesPage />, [
      [["episodes", "f", "m"], completeHistoryOf([{ id: "e1", member_id: "m", kind: "migraine", started_at: `${DAY}T06:00:00Z`, ended_at: `${DAY}T07:00:00Z`, severity: 5, fields: {}, notes: "Fictional note" }])],
      [["sleep", "f", "m"], []],
      [["measurements", "f", "m"], []],
    ]);
    fireEvent.click(await screen.findByRole("button", { name: /^Migraine · 5\/10/ }));
    fireEvent.click(screen.getByRole("button", { name: "Delete episode" }));
    await expectConfirmSurvivesFailure(del, "Delete", /can't tell whether this was deleted/);
  });

  it("cycle day, from the list", async () => {
    const del = vi.spyOn(api, "deleteCycle").mockRejectedValueOnce(blocked()).mockResolvedValue(undefined as never);
    mountCycle();
    fireEvent.click(screen.getByRole("button", { name: "Delete entry" }));
    await expectConfirmSurvivesFailure(del, "Delete day", /Could not delete this day/);
  });

  it("pregnancy log", async () => {
    const del = vi.spyOn(api, "deletePregnancyLog").mockRejectedValueOnce(blocked()).mockResolvedValue(undefined as never);
    mountPregnancy();
    fireEvent.click(await screen.findByRole("button", { name: "Delete log" }));
    await expectConfirmSurvivesFailure(del, "Delete", /Could not delete the log/);
  });

  it.each([
    ["deleteRoutine", "Delete routine", /Could not delete the routine/],
    ["deletePlan", "Delete plan", /Could not delete the plan/],
  ] as const)("exercise %s", async (method, name, message) => {
    const del = vi.spyOn(api, method).mockRejectedValueOnce(blocked()).mockResolvedValue(undefined as never);
    mountExercise();
    fireEvent.click(await screen.findByRole("button", { name }));
    await expectConfirmSurvivesFailure(del, "Delete", message);
  });

  it("exercise workout", async () => {
    const del = vi.spyOn(api, "deleteWorkout").mockRejectedValueOnce(blocked()).mockResolvedValue(undefined as never);
    mountExercise();
    fireEvent.click((await screen.findAllByRole("button", { name: "Delete workout" }))[0]);
    await expectConfirmSurvivesFailure(del, "Delete", /Could not delete the workout/);
  });

  it("calendar event, and a whole series", async () => {
    const del = vi.spyOn(api, "deleteEvent").mockRejectedValueOnce(blocked()).mockResolvedValue(undefined as never);
    const event = { id: "ev", member_id: "m", event_type: "appointment", title: "Fictional check-up", scheduled_for: "2026-10-20",
      scheduled_time: null, status: "scheduled", reminder_days_before: 0, recurrence_interval: 1, recurrence_unit: "week" } as CalendarEvent;
    const done = vi.fn();
    mount(<EventDetailBody familyId="f" event={event} memberName="Maya" onDone={done} />);
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(dialog().getByRole("button", { name: "Delete" }));
    expect((await dialog().findByRole("alert")).textContent).toMatch(/Could not delete the event/);
    expect(done).not.toHaveBeenCalled();
    fireEvent.click(dialog().getByRole("button", { name: "Cancel" }));

    del.mockRejectedValueOnce(blocked());
    fireEvent.click(screen.getByRole("button", { name: /^Cancel/ }));
    fireEvent.click(dialog().getByRole("button", { name: /This and all future/ }));
    expect((await dialog().findByRole("alert")).textContent).toMatch(/Could not cancel the series/);
    expect(done).not.toHaveBeenCalled();
    fireEvent.click(dialog().getByRole("button", { name: /This and all future/ }));
    await waitFor(() => expect(done).toHaveBeenCalledOnce());
  });

  it("shows DossierMD's own reason when trying again would not help", async () => {
    vi.spyOn(api, "deleteCycle").mockRejectedValue(new ApiError(428, "Vault unlock required.", undefined, true));
    mountCycle();
    fireEvent.click(screen.getByRole("button", { name: "Delete entry" }));
    fireEvent.click(dialog().getByRole("button", { name: "Delete day" }));
    expect((await dialog().findByRole("alert")).textContent).toContain("Vault unlock required.");
  });

  // With the connection down a refresh fails too, and the page's error state replaced the dialog.
  it.each([
    ["cycle day", () => { vi.spyOn(api, "deleteCycle").mockRejectedValue(lost()); return mountCycle(); }, "Delete entry", "Delete day"],
    ["pregnancy log", () => { vi.spyOn(api, "deletePregnancyLog").mockRejectedValue(lost()); return mountPregnancy(); }, "Delete log", "Delete"],
  ] as const)("%s: a delete that fails offline does not refresh the page away", async (_name, open, trash, confirm) => {
    const refresh = vi.mocked(open().invalidateQueries);
    fireEvent.click(await screen.findByRole("button", { name: trash }));
    refresh.mockClear();
    fireEvent.click(dialog().getByRole("button", { name: confirm }));
    await dialog().findByRole("alert");
    expect(refresh).not.toHaveBeenCalled();
  });

  it("a failure does not follow the person to the next item", async () => {
    vi.spyOn(api, "deleteCycle").mockRejectedValue(blocked());
    mountCycle();
    fireEvent.click(screen.getByRole("button", { name: "Delete entry" }));
    fireEvent.click(dialog().getByRole("button", { name: "Delete day" }));
    await dialog().findByRole("alert");
    fireEvent.click(dialog().getByRole("button", { name: "Cancel" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete entry" }));
    expect(dialog().queryByRole("alert")).toBeNull();
  });

  it("a failed Clear this day does not show on another day's confirmation", async () => {
    vi.spyOn(api, "deleteCycle").mockRejectedValue(blocked());
    mountCycle();
    fireEvent.click(screen.getByRole("button", { name: /Light/ }));
    fireEvent.click(await screen.findByRole("button", { name: /Clear this day/ }));
    await screen.findByText(/Could not delete this day/);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    fireEvent.click(await screen.findByRole("button", { name: "Delete entry" }));
    expect(dialog().queryByRole("alert")).toBeNull();
  });
});

it("clearing a cycle day that changed deletes nothing until the newer day was shown", async () => {
  const day = (flow: string, updated_at: string) => ({ id: "c1", member_id: "m", logged_on: "2026-10-18", flow, symptoms: [], updated_at });
  const conflict = new ApiError(409, "This day changed on another device. Review it before deleting.", { code: "cycle_day_conflict" }, true);
  const del = vi.spyOn(api, "deleteCycle").mockRejectedValueOnce(conflict).mockResolvedValue(undefined as never);
  const qc = mountCycle();
  fireEvent.click(screen.getByRole("button", { name: /Light/ }));
  fireEvent.click(await screen.findByRole("button", { name: /^cramps$/i }));
  // Another device changes the day while this form holds an edit.
  act(() => { qc.setQueryData(["cycle", "f", "m"], [day("heavy", "r2")]); });
  fireEvent.click(await screen.findByRole("button", { name: /Clear this day/ }));
  await screen.findByText(/Review it before deleting/);
  fireEvent.click(await screen.findByRole("button", { name: /Clear this day/ }));
  await waitFor(() => expect(del).toHaveBeenCalledTimes(2));
  expect(del.mock.calls.map((c) => c[1].updated_at)).toEqual(["r1", "r2"]);
});

it("clearing a day that was saved elsewhere after the form was started says to review it", async () => {
  const del = vi.spyOn(api, "deleteCycle").mockResolvedValue(undefined as never);
  const qc = mountCycle();
  fireEvent.click(screen.getByRole("button", { name: /Light/ }));
  act(() => { qc.setQueryData(["cycle", "f", "m"], []); });
  fireEvent.click(await screen.findByRole("button", { name: /^cramps$/i }));
  const saved = { id: "c2", member_id: "m", logged_on: "2026-10-18", flow: "heavy", symptoms: [], updated_at: "r2" };
  act(() => { qc.setQueryData(["cycle", "f", "m"], [saved]); });
  fireEvent.click(await screen.findByRole("button", { name: /Clear this day/ }));
  await screen.findByText(/Review it before deleting/);
  expect(del).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: /Clear this day/ }));
  await waitFor(() => expect(del.mock.calls.map((c) => c[1].updated_at)).toEqual(["r2"]));
});

it("deleting a listed cycle day that changed closes the question and asks again about the newer day", async () => {
  const conflict = new ApiError(409, "This day changed on another device. Review it before deleting.", { code: "cycle_day_conflict" }, true);
  const del = vi.spyOn(api, "deleteCycle").mockRejectedValueOnce(conflict).mockResolvedValue(undefined as never);
  const qc = mountCycle();
  fireEvent.click(screen.getByRole("button", { name: "Delete entry" }));
  fireEvent.click(dialog().getByRole("button", { name: "Delete day" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  act(() => { qc.setQueryData(["cycle", "f", "m"], [{ id: "c1", member_id: "m", logged_on: "2026-10-18", flow: "heavy", symptoms: [], updated_at: "r2" }]); });
  await waitFor(() => expect(screen.getAllByText("Heavy").length).toBeGreaterThan(0));
  fireEvent.click(screen.getByRole("button", { name: "Delete entry" }));
  fireEvent.click(dialog().getByRole("button", { name: "Delete day" }));
  await waitFor(() => expect(del.mock.calls.map((c) => c[1].updated_at)).toEqual(["r1", "r2"]));
});

it("nothing can be typed into a day while it is being cleared", async () => {
  let refuse!: (e: Error) => void;
  vi.spyOn(api, "deleteCycle").mockReturnValue(new Promise((_, reject) => { refuse = reject; }) as never);
  mountCycle();
  fireEvent.click(screen.getByRole("button", { name: /Light/ }));
  const cramps = await screen.findByRole("button", { name: /^cramps$/i });
  fireEvent.click(screen.getByRole("button", { name: /Clear this day/ }));
  await waitFor(() => expect(cramps.matches(":disabled")).toBe(true));
  await act(async () => { refuse(new ApiError(409, "x", { code: "cycle_day_conflict" }, true)); });
  await waitFor(() => expect(screen.getByRole("button", { name: /^cramps$/i }).matches(":disabled")).toBe(false));
});

it("a refused clear leaves the form of another day alone", async () => {
  let refuse!: (e: Error) => void;
  vi.spyOn(api, "deleteCycle").mockReturnValue(new Promise((_, reject) => { refuse = reject; }) as never);
  const qc = mountCycle();
  fireEvent.click(screen.getByRole("button", { name: /Light/ }));
  fireEvent.click(await screen.findByRole("button", { name: /Clear this day/ }));
  await waitFor(() => expect(api.deleteCycle).toHaveBeenCalled());
  // The form shows a different saved day, half edited, when the answer lands.
  act(() => { qc.setQueryData(["cycle", "f", "m"], [{ id: "c9", member_id: "m", logged_on: "2026-10-18", flow: "light", symptoms: [], updated_at: "r1" }]); });
  fireEvent.click(await screen.findByRole("button", { name: /^cramps$/i }));
  await act(async () => { refuse(new ApiError(409, "x", { code: "cycle_day_conflict" }, true)); });
  expect(screen.getByRole("button", { name: /^cramps$/i }).getAttribute("aria-pressed")).toBe("true");
});

function mountCycle(events: unknown[] = []) {
  return mount(<CyclePage />, [
    [["cycle", "f", "m"], [{ id: "c1", member_id: "m", logged_on: "2026-10-18", flow: "light", symptoms: [], updated_at: "r1" }]],
    [["pregnancies", "f", "m"], completeHistoryOf([])],
    [["cycle-preference", "f", "m"], {}],
    [["usage", "f"], {}],
    [["events", "f", "m", "with-off"], events],
  ]);
}

it("cycle reminder: a failed Clear is announced and can be tried again", async () => {
  const del = vi.spyOn(api, "deleteEvent").mockRejectedValueOnce(blocked()).mockResolvedValue(undefined as never);
  mountCycle([{ id: "r1", member_id: "m", event_type: "cycle", status: "scheduled", scheduled_for: DAY, scheduled_time: "08:05" }]);
  fireEvent.click(screen.getByRole("button", { name: "Clear" }));
  expect((await screen.findByRole("alert")).textContent).toMatch(/Could not clear the reminder/);
  fireEvent.click(screen.getByRole("button", { name: "Clear" }));
  await waitFor(() => expect(del).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
});

it("cycle reminder: a lost Clear never shows beside another reminder", async () => {
  const reminder = (id: string) => ({ id, member_id: "m", event_type: "cycle", status: "scheduled", scheduled_for: DAY, scheduled_time: "08:05" });
  vi.spyOn(api, "deleteEvent").mockRejectedValue(lost());
  const qc = mountCycle([reminder("r1")]);
  fireEvent.click(screen.getByRole("button", { name: "Clear" }));
  await screen.findByRole("alert");
  act(() => { qc.setQueryData(["events", "f", "m", "with-off"], [reminder("r2")]); });
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  expect(screen.getByRole("button", { name: "Clear" })).toBeTruthy();
});

function mountPregnancy() {
  const p = { id: "p1", member_id: "m", active: true, started_on: "2026-06-20", last_period_date: "2026-06-20", due_date: "2027-03-27", ended_on: null, notes: null };
  vi.spyOn(api, "listPregnancies").mockResolvedValue(historyPageOf([p] as never));
  vi.spyOn(api, "listPregnancyLogs").mockResolvedValue(historyPageOf([
    { id: "k1", pregnancy_id: "p1", kind: "kick_session", started_at: `${DAY}T06:00:00Z`, ended_at: `${DAY}T06:20:00Z`, count: 10 },
  ] as never));
  vi.spyOn(api, "listMeasurements").mockResolvedValue([] as never);
  vi.spyOn(api, "listEvents").mockResolvedValue([] as never);
  vi.spyOn(api, "listCycle").mockResolvedValue([] as never);
  return mount(<PregnancyPage />);
}

it("ending a pregnancy keeps the chosen date and the dialog until it is saved", async () => {
  const update = vi.spyOn(api, "updatePregnancy").mockRejectedValueOnce(refused()).mockResolvedValue({} as never);
  mountPregnancy();
  fireEvent.click(await screen.findByRole("button", { name: "Mark pregnancy ended" }));
  const date = () => screen.getByRole("dialog").querySelector<HTMLInputElement>('input[type="date"]')!;
  fireEvent.change(date(), { target: { value: "2026-10-12" } });
  fireEvent.click(dialog().getByRole("button", { name: "Mark ended" }));
  expect((await dialog().findByRole("alert")).textContent).toBe("not accepted");
  expect(date().value).toBe("2026-10-12");
  fireEvent.click(dialog().getByRole("button", { name: "Mark ended" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(update.mock.calls.map((c) => c[2])).toEqual([{ active: false, ended_on: "2026-10-12" }, { active: false, ended_on: "2026-10-12" }]);
});

function mountExercise() {
  const workout = { id: "w1", member_id: "m", activity_type: "strength_training", title: "Fictional lift", performed_on: DAY,
    started_at: null, ended_at: null, duration_min: 30, source: "manual", exercises: [], sets: [] };
  vi.spyOn(api, "listWorkouts").mockResolvedValue(completeHistoryOf([workout]) as never);
  mount(<ExercisePage view="strength" />, [
    [["exercise-catalog", "f", "all"], []],
    [["workout-goal", "f", "m"], {}],
    [["routines", "f"], [{ id: "r1", name: "Fictional routine", activity_type: "strength_training", exercises: [], shared: false }]],
    [["connections", "f"], []],
    [["plans", "f"], [{ id: "pl1", member_id: "m", name: "Fictional plan", days: [], active: true, start_date: DAY, weeks: 4 }]],
  ]);
}

it("weekly goal keeps the edited targets", async () => {
  const save = vi.spyOn(api, "setWorkoutGoal").mockRejectedValueOnce(lost()).mockResolvedValue({} as never);
  mount(<ExerciseGoalDialog familyId="f" memberId="m" goal={{ weekly_sessions_target: 3, weekly_active_minutes_target: 150 } as never} />);
  fireEvent.click(screen.getByRole("button", { name: "Goal" }));
  fireEvent.change(dialog().getByLabelText("Workouts per week"), { target: { value: "5" } });
  fireEvent.click(dialog().getByRole("button", { name: /^Save/ }));
  expect((await dialog().findByRole("alert")).textContent).toMatch(/Could not save the goal/);
  expect((dialog().getByLabelText("Workouts per week") as HTMLInputElement).value).toBe("5");
  fireEvent.click(dialog().getByRole("button", { name: /^Save/ }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(save).toHaveBeenCalledTimes(2);
});

it("meal slots keep the renamed meal", async () => {
  const save = vi.spyOn(api, "setNutritionGoal").mockRejectedValueOnce(lost()).mockResolvedValue({} as never);
  const saved = { calorie_target: 1700, protein_g: 90, carbs_g: 180, fat_g: 55, water_target_ml: 2600, dri_preset: "eu", nutrient_targets: { iron_mg: 18 } };
  mount(<MealsDialog familyId="f" memberId="m" goal={{ member_id: "m", meals: null, ...saved }} />);
  fireEvent.click(screen.getByRole("button", { name: "Meals" }));
  fireEvent.change(dialog().getByLabelText("Meal 1 name"), { target: { value: "Early feed" } });
  fireEvent.click(dialog().getByRole("button", { name: "Save meals" }));
  await dialog().findByRole("alert");
  expect((dialog().getByLabelText("Meal 1 name") as HTMLInputElement).value).toBe("Early feed");
  fireEvent.click(dialog().getByRole("button", { name: "Save meals" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  // The save replaces the whole record: every saved target goes back, the water one included.
  expect(save).toHaveBeenLastCalledWith("f", "m", { ...saved, meals: ["Early feed", "lunch", "dinner", "snack"] });
});

it("a saved meal that could not be deleted says so inside the dialog", async () => {
  vi.spyOn(api, "listMealPresets").mockResolvedValue([{ id: "mp1", name: "Fictional lunch", items: null, meal: "Lunch", nutrients: emptyNutrients() }] as never);
  vi.spyOn(api, "deleteMealPreset").mockRejectedValue(blocked());
  mount(<AddFoodDialog familyId="f" memberId="m" loggedOn={DAY} />);
  fireEvent.click(screen.getByRole("button", { name: "Add food" }));
  fireEvent.mouseDown(screen.getByRole("tab", { name: "Saved" }), { button: 0 });
  fireEvent.click(await screen.findByRole("button", { name: "Delete Fictional lunch" }));
  expect((await dialog().findByRole("alert")).textContent).toMatch(/Could not delete the saved meal/);
  expect(screen.getByText("Fictional lunch")).toBeTruthy();
});

it("a rejected range save keeps the typed range and never reads as saved", async () => {
  vi.spyOn(api, "setMetricRange").mockRejectedValue(lost());
  mount(<EditRangeDialog familyId="f" member={member} metric="weight" unit="kg" />);
  fireEvent.click(screen.getByRole("button", { name: /Edit range/ }));
  fireEvent.change(screen.getByLabelText(/Low/), { target: { value: "60" } });
  fireEvent.change(screen.getByLabelText(/High/), { target: { value: "90" } });
  fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
  expect((await dialog().findByRole("alert")).textContent).toBeTruthy();
  expect((screen.getByLabelText(/High/) as HTMLInputElement).value).toBe("90");
});
