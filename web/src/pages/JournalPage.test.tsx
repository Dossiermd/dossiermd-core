import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { JournalEntry, Member } from "@/lib/types";
import { draftKey, JOURNAL_CONFLICT_COPY, JOURNAL_UNREADABLE_COPY } from "@/lib/journal";
import { clearUserFormatPreferences, formatDate, localDaysAgo, setUserFormatPreferences, today } from "@/lib/utils";
import { b64uDecode, decryptJournalProse } from "@/lib/tnoCrypto";
import { clearVaultCustody, markOpaqueSession, serverPinStorageKey, storeJournalKey } from "@/lib/vaultCustody";
import { JournalPage } from "./JournalPage";

// The journal save is a PUT upsert — "one entry per person per day, saving
// again replaces it". The editor only knows whether the day already HAS an entry from a read, so
// a Save made before that read has landed (entries still loading, or a day older than the loaded
// window) sent a blank-slate PUT that silently replaced the stored entry.

const state = vi.hoisted(() => ({
  listJournalEntries: vi.fn(),
  putJournalEntry: vi.fn(),
  listMembers: vi.fn(),
  listSleep: vi.fn(async () => [] as unknown[]),
  createEvent: vi.fn(),
  listEvents: vi.fn(),
  activeMember: "person-1",
}));

vi.mock("@/lib/api", async original => ({
  ...await original<typeof import("@/lib/api")>(),
  ApiError: class ApiError extends Error {},
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
  api: {
    listMembers: state.listMembers,
    listRecords: vi.fn(async () => []),
    listSleep: state.listSleep,
    listEvents: state.listEvents,
    listJournalEntries: state.listJournalEntries,
    putJournalEntry: state.putJournalEntry,
    deleteJournalEntry: vi.fn(),
    createEvent: state.createEvent,
    deleteEvent: vi.fn(),
  },
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/providers/UnitProvider", async original => ({
  ...await original<typeof import("@/providers/UnitProvider")>(),
  useUnit: () => ({ activeUnit: { id: "family-1", name: "Doe family", role: "owner" } }),
}));
vi.mock("@/providers/AuthProvider", async original => ({
  ...await original<typeof import("@/providers/AuthProvider")>(), useAuth: () => ({ user: { id: "user-1" } }) }));
vi.mock("@/lib/memberRoute", () => ({
  useMemberRoute: () => ({ activeMember: state.activeMember, setMember: vi.fn() }),
}));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("@/components/JournalVisibilityCard", () => ({ JournalVisibilityCard: () => null }));

const members = [
  { id: "person-1", display_name: "Alice", is_self: true, user_id: "user-1" },
] as Member[];

const entry = (date: string, text: string): JournalEntry =>
  ({
    id: `entry-${date}`,
    member_id: "person-1",
    entry_date: date,
    text,
    mood: 3,
    tags: [],
    record_ids: [],
  }) as JournalEntry;

function renderPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={queryClient}><ResolvedFlagFixture familyId="family-1" userId="user-1">
      <MemoryRouter>
        <JournalPage />
      </MemoryRouter>
    </ResolvedFlagFixture></QueryClientProvider>,
  );
  return { ...view, queryClient };
}

const saveButton = () => screen.getByRole("button", { name: /save entry|update entry/i });

beforeEach(() => {
  localStorage.clear();
  setUserFormatPreferences({ country: "GB", timezone: "UTC" });
  state.listSleep.mockResolvedValue([]);
  state.activeMember = "person-1";
  state.listMembers.mockImplementation(async () => members);
  state.listEvents.mockImplementation(async () => []);
  state.putJournalEntry.mockResolvedValue(entry(today(), "saved"));
});
afterEach(() => {
  cleanup();
  clearUserFormatPreferences();
  vi.clearAllMocks();
});

describe("JournalPage never saves over a day it has not read", () => {
  it("withEntriesPendingSaveDoesNotCallPutJournalEntry", async () => {
    // Today's entry exists on the server, but the read never lands.
    state.listJournalEntries.mockReturnValue(new Promise(() => {}));
    renderPage();

    fireEvent.change(await screen.findByLabelText("Journal entry"), {
      target: { value: "A fresh line" },
    });
    // Both ways in: the button, and a form submit (Enter) that bypasses the button.
    fireEvent.click(saveButton());
    fireEvent.submit(screen.getByLabelText("Journal entry").closest("form")!);

    await new Promise((r) => setTimeout(r, 20));
    expect(state.putJournalEntry).not.toHaveBeenCalled();
    expect((saveButton() as HTMLButtonElement).disabled).toBe(true);
  });

  it("aDayOlderThanTheLoadedWindowIsReadBeforeItCanBeSaved", async () => {
    const oldDay = localDaysAgo(200); // outside the default 90-day window
    state.listJournalEntries.mockImplementation(
      async (_fam: string, _mem: string, opts?: { start?: string; end?: string }) =>
        opts?.end === oldDay ? [entry(oldDay, "What I wrote that day")] : [],
    );
    renderPage();
    await screen.findByText(/Nothing yet/);

    fireEvent.change(screen.getByLabelText("Entry date"), { target: { value: oldDay } });

    // The editor loads what is stored for that day, so a save is an explicit "replace".
    await waitFor(() =>
      expect((screen.getByLabelText("Journal entry") as HTMLTextAreaElement).value).toBe(
        "What I wrote that day",
      ),
    );
    expect(screen.getByText(`Editing ${formatDate(oldDay)}`)).toBeTruthy();
    expect(state.listJournalEntries).toHaveBeenCalledWith(
      "family-1",
      "person-1",
      expect.objectContaining({ start: oldDay, end: oldDay }),
    );

    fireEvent.change(screen.getByLabelText("Journal entry"), { target: { value: "Rewritten" } });
    fireEvent.click(saveButton());
    expect(await screen.findByText(`Replace the entry for ${formatDate(oldDay)}?`)).toBeTruthy();
    expect(state.putJournalEntry).not.toHaveBeenCalled();
  });

  it("aFailedReadOfAnOlderDayKeepsSaveOffAndOffersRetry", async () => {
    const oldDay = localDaysAgo(200);
    let dayReads = 0;
    state.listJournalEntries.mockImplementation(
      async (_fam: string, _mem: string, opts?: { start?: string; end?: string }) => {
        if (opts?.end !== oldDay) return [];
        dayReads += 1;
        if (dayReads === 1) throw new Error("offline");
        return [];
      },
    );
    renderPage();
    await screen.findByText(/Nothing yet/);

    fireEvent.change(screen.getByLabelText("Entry date"), { target: { value: oldDay } });
    fireEvent.change(screen.getByLabelText("Journal entry"), { target: { value: "Late note" } });

    const retry = await screen.findByRole("button", { name: /try again/i });
    fireEvent.click(saveButton());
    await new Promise((r) => setTimeout(r, 20));
    expect(state.putJournalEntry).not.toHaveBeenCalled();

    // The retry confirms the day is empty, so the save is an ordinary first write.
    fireEvent.click(retry);
    await waitFor(() => expect((saveButton() as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(saveButton());
    await waitFor(() =>
      expect(state.putJournalEntry).toHaveBeenCalledWith(
        "family-1",
        expect.objectContaining({ entry_date: oldDay, text: "Late note" }),
        { idempotencyKey: expect.stringMatching(/^[A-Za-z0-9_-]{8,64}$/) },
      ),
    );
  });

  it("aSecondSaveOnTheJustSavedDayAsksBeforeReplacing", async () => {
    // After a save the editor clears to a blank box. Writing again that day and pressing Save
    // replaces the entry just written, so it has to ask first — the blank box is a UI choice,
    // not a sign the day is empty.
    let stored: JournalEntry | null = null;
    state.listJournalEntries.mockImplementation(async () => (stored ? [stored] : []));
    state.putJournalEntry.mockImplementation(async (_fam: string, body: { text: string }) => {
      stored = entry(today(), body.text);
      return stored;
    });
    renderPage();
    await screen.findByText(/Nothing yet/);

    fireEvent.change(screen.getByLabelText("Journal entry"), {
      target: { value: "Morning: slept badly" },
    });
    fireEvent.click(saveButton());
    await waitFor(() => expect(state.putJournalEntry).toHaveBeenCalledTimes(1));
    await screen.findByText("Morning: slept badly"); // the refreshed list shows it
    expect((screen.getByLabelText("Journal entry") as HTMLTextAreaElement).value).toBe("");

    fireEvent.change(screen.getByLabelText("Journal entry"), {
      target: { value: "Evening: better" },
    });
    await waitFor(() => expect((saveButton() as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(saveButton());
    expect(await screen.findByText(`Replace the entry for ${formatDate(today())}?`)).toBeTruthy();
    expect(state.putJournalEntry).toHaveBeenCalledTimes(1);
  });

  it("returningToADayBeforeItsRefreshLandsDoesNotSaveBlind", async () => {
    // The save's refresh is still in flight, so the loaded pages do not show the entry yet.
    // Leaving the day and coming back must not treat those stale pages as "nothing saved".
    let reads = 0;
    state.listJournalEntries.mockImplementation(() => {
      reads += 1;
      return reads === 1 ? Promise.resolve([]) : new Promise(() => {});
    });
    renderPage();
    await screen.findByText(/Nothing yet/);

    fireEvent.change(screen.getByLabelText("Journal entry"), { target: { value: "First" } });
    fireEvent.click(saveButton());
    await waitFor(() => expect(state.putJournalEntry).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByLabelText("Entry date"), { target: { value: localDaysAgo(1) } });
    fireEvent.change(screen.getByLabelText("Entry date"), { target: { value: today() } });
    fireEvent.change(screen.getByLabelText("Journal entry"), { target: { value: "Second" } });
    fireEvent.click(saveButton());
    fireEvent.submit(screen.getByLabelText("Journal entry").closest("form")!);

    await new Promise((r) => setTimeout(r, 20));
    expect(state.putJournalEntry).toHaveBeenCalledTimes(1);
    expect((saveButton() as HTMLButtonElement).disabled).toBe(true);
  });

  it("discardingARestoredDraftDoesNotAskToReplace", async () => {
    state.listJournalEntries.mockResolvedValue([entry(today(), "What is stored")]);
    localStorage.setItem(
      draftKey("user-1", "person-1", today()),
      JSON.stringify({ text: "Words never saved", mood: 3, tags: [], conditions: [] }),
    );
    renderPage();
    await waitFor(() => expect(screen.getByText(`Editing ${formatDate(today())}`)).toBeTruthy());
    await screen.findByText("Restored what you were writing.");

    fireEvent.click(screen.getByRole("button", { name: "Discard draft" }));

    await waitFor(() =>
      expect((screen.getByLabelText("Journal entry") as HTMLTextAreaElement).value).toBe(
        "What is stored",
      ),
    );
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText(`Replace the entry for ${formatDate(today())}?`)).toBeNull();
    expect(state.putJournalEntry).not.toHaveBeenCalled();
  });
});

describe("JournalPage failed reads", () => {
  it("aFailedPeopleReadSaysSoInsteadOfCheckingForever", async () => {
    // No person from the URL or the header, and the people list failed: nothing names whose
    // journal this is, so every read is off. That is a failure to say, not a check in progress.
    state.activeMember = "";
    state.listMembers.mockRejectedValue(new Error("offline"));
    state.listJournalEntries.mockResolvedValue([]);
    renderPage();

    expect((await screen.findByRole("alert")).textContent).toMatch(/couldn.t load/i);
    expect(screen.queryByText(/Checking what.s saved/)).toBeNull();
    expect(screen.queryByText(/Nothing yet/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    await waitFor(() => expect(state.listMembers).toHaveBeenCalledTimes(2));
  });
});

describe("JournalPage daily reminder", () => {
  it("aDailyReminderRetryReusesTheKey", async () => {
    state.listJournalEntries.mockResolvedValue([]);
    state.createEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "ev-1" });
    renderPage();

    const remind = await screen.findByRole("button", { name: /remind me daily/i });
    fireEvent.click(remind);
    await waitFor(() => expect(state.createEvent).toHaveBeenCalledTimes(1));
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.createEvent).toHaveBeenCalledTimes(2));

    const key = (i: number) =>
      (state.createEvent.mock.calls[i] as [string, unknown, { idempotencyKey?: string }])[2]
        ?.idempotencyKey;
    expect(key(0)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(key(1)).toBe(key(0));
  });

  // An empty reminder list is a claim ("you have no daily reminder"). Made over a read that
  // failed or has not answered, it offered "Remind me daily" and set up a second reminder.
  it("aFailedRemindersReadOffersNoRemindMeDaily", async () => {
    state.listJournalEntries.mockResolvedValue([]);
    state.listEvents.mockRejectedValue(new Error("offline"));
    renderPage();

    expect(await screen.findByText(/your journal reminder/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /remind me daily/i })).toBeNull();
    // Fixed-copy table: "Action / in-flight label | Retry / Checking…".
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.listEvents).toHaveBeenCalledTimes(2));
  });

  it("aPendingRemindersReadOffersNoRemindMeDaily", async () => {
    state.listJournalEntries.mockResolvedValue([]);
    state.listEvents.mockReturnValue(new Promise(() => {}));
    renderPage();

    await screen.findByText(/Nothing yet/);
    expect(screen.getByText("Checking…")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /remind me daily/i })).toBeNull();
  });

  // Straight after the user's OWN create, the cached [] was still "known" — while
  // the invalidated re-read was in flight, and after it failed. The card offered "Remind me
  // daily" again under the "Daily reminder set" toast, with a fresh key: a second daily reminder.
  const created = {
    id: "ev-1",
    member_id: "person-1",
    event_type: "journal",
    status: "scheduled",
    title: "Write your journal",
    scheduled_for: today(),
    scheduled_time: "21:00",
  };

  it("aFailedReReadAfterTheCreateOffersNoSecondRemindMeDaily", async () => {
    state.listJournalEntries.mockResolvedValue([]);
    state.createEvent.mockResolvedValue(created);
    state.listEvents.mockResolvedValueOnce([]).mockRejectedValue(new Error("offline"));
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: /remind me daily/i }));
    await waitFor(() => expect(state.listEvents).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/your journal reminder/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /remind me daily/i })).toBeNull();
  });

  it("aSlowReReadAfterTheCreateShowsTheNewReminder", async () => {
    state.listJournalEntries.mockResolvedValue([]);
    state.createEvent.mockResolvedValue(created);
    state.listEvents.mockResolvedValueOnce([]).mockReturnValue(new Promise(() => {}));
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: /remind me daily/i }));
    await waitFor(() => expect(state.listEvents).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/Every day at 21:00/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /remind me daily/i })).toBeNull();
  });

  it("retains a confirmed reminder through failed refresh and Retry without authorizing another write", async () => {
    state.listJournalEntries.mockResolvedValue([]);
    state.createEvent.mockResolvedValue(created);
    let resolve!: (rows: typeof created[]) => void;
    state.listEvents.mockResolvedValueOnce([]).mockRejectedValueOnce(new Error("offline"))
      .mockReturnValueOnce(new Promise<typeof created[]>((done) => { resolve = done; }));
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: /remind me daily/i }));
    await screen.findByText("Couldn't refresh your journal reminder. Showing the last information that loaded.");
    expect(screen.getByText(/Every day at 21:00/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /remind me daily/i })).toBeNull();
    expect((screen.getByRole("button", { name: "Clear" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    const checking = await screen.findByRole("button", { name: "Checking…" });
    expect((checking as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/Every day at 21:00/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Clear" }) as HTMLButtonElement).disabled).toBe(true);
    expect(state.createEvent).toHaveBeenCalledTimes(1);

    await act(async () => { resolve([created]); });
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(screen.getByText(/Every day at 21:00/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Clear" }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.queryByRole("button", { name: /remind me daily/i })).toBeNull();
  });
});


describe("JournalPage account reminder clocks", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "UTC" }, { locale: "en-US", timezone: "America/New_York" });
    state.listJournalEntries.mockResolvedValue([]);
  });
  afterEach(() => { vi.useRealTimers(); });

  it.each([["08:05", "Every day at 08:05", "Every day at 8:05 AM"], [null, "Every day", "Every day"], ["bad-clock", "Every day at Time unavailable", "Every day at Time unavailable"]])(
    "formats reminders and updates them in place: %s", async (clock, gb, us) => {
      state.listEvents.mockResolvedValue([{ id: "clock-event", member_id: "person-1", event_type: "journal", status: "scheduled", scheduled_for: "2026-06-22", scheduled_time: clock }]);
      renderPage();
      expect(await screen.findByText(gb!)).toBeTruthy();
      act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }, { locale: "en-GB", timezone: "Asia/Kathmandu" }));
      expect(screen.getByText(us!)).toBeTruthy();
    },
  );
});


it("starts a reviewed new journal reminder without sending until the next save", async () => {
  state.listJournalEntries.mockResolvedValue([]);
  state.createEvent.mockRejectedValueOnce({ status: 409, isApiResponse: true }).mockResolvedValue({ id: "reviewed-event" });
  renderPage();
  fireEvent.click(await screen.findByRole("button", { name: /remind me daily/i }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
  fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
  expect(state.createEvent).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: /remind me daily/i }));
  await waitFor(() => expect(state.createEvent).toHaveBeenCalledTimes(2));
  expect(state.createEvent.mock.calls[1][2].idempotencyKey).not.toBe(state.createEvent.mock.calls[0][2].idempotencyKey);
});

it("an unknown short span never becomes a short-sleep mood factor",async()=>{
 const days=Array.from({length:28},(_,i)=>localDaysAgo(i));
 state.listJournalEntries.mockResolvedValue(days.map((d,i)=>({...entry(d,""),mood:i<7?1:5})));
 const eligible=days.slice(7).map(d=>({id:d,member_id:"person-1",night_of:d,duration_min:420,duration_basis:"reported"}));
 const unknown=days.slice(0,7).map(d=>({id:d,member_id:"person-1",night_of:d,duration_min:120,duration_basis:"unknown"}));
 state.listSleep.mockResolvedValue([...eligible,...unknown]);renderPage();
 await screen.findByText(/avg over 28 rated days/);
 expect(screen.queryByText("A short night's sleep")).toBeNull();
});

describe("JournalPage of someone who shares their journal", () => {
  it("shows the words without any way to write, because the server refuses it", async () => {
    state.listJournalEntries.mockResolvedValue([{ ...entry(today(), "A good day"), author_user_id: null }]);
    state.listMembers.mockResolvedValue([
      { id: "person-1", display_name: "Robin", is_self: false, user_id: "user-2", journal_visibility: "family" },
    ]);
    renderPage();
    expect(await screen.findByText("A good day")).toBeTruthy();
    await waitFor(() => expect(screen.queryByLabelText("Journal entry")).toBeNull());
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Delete entry/ })).toBeNull();
    expect(screen.queryByText(/tap a day/)).toBeNull();
  });
});

describe("JournalPage unconditional 0x04 sealing", () => {
  afterEach(async () => {
    await clearVaultCustody();
    localStorage.clear();
  });

  it("seals an edited entry for its author and day, so it opens under any family and entry id", async () => {
    const vkJournal = new Uint8Array(32).fill(0x6b);
    await storeJournalKey("user-1", vkJournal, { persistReload: false });
    const existingEntry = entry(today(), "Previous prose");
    state.listJournalEntries.mockResolvedValue([existingEntry]);
    state.listMembers.mockResolvedValue([
      { id: "person-1", display_name: "Alice", is_self: true, user_id: "user-1", journal_visibility: "family" },
    ]);

    renderPage();
    const textarea = await screen.findByDisplayValue("Previous prose");
    fireEvent.change(textarea, { target: { value: "Updated confidential prose" } });
    const updateBtn = screen.getByRole("button", { name: /update entry/i });
    await waitFor(() => expect((updateBtn as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(updateBtn);
    fireEvent.click(await screen.findByRole("button", { name: /replace entry/i }));

    await waitFor(() => expect(state.putJournalEntry).toHaveBeenCalledTimes(1));
    const [, sentBody] = state.putJournalEntry.mock.calls[0] as [
      string,
      { text: string; encrypted_text?: string },
    ];
    expect(sentBody.text).toBe("");
    expect(sentBody.encrypted_text).toBeTruthy();
    expect(b64uDecode(sentBody.encrypted_text!)[0]).toBe(0x04);
    const open = (entryDateIso: string) =>
      decryptJournalProse({ vkJournal, encryptedTextB64: sentBody.encrypted_text!, authorUserId: "user-1", entryDateIso });
    expect(await open(today())).toEqual({ text: "Updated confidential prose", familyId: "family-1", memberId: "person-1" });
    await expect(open("2020-01-01")).rejects.toThrow();
  });

  it("sends words from another journal back as they were sealed until the author changes them", async () => {
    await storeJournalKey("user-1", new Uint8Array(32).fill(0x6b), { persistReload: false });
    const row = { ...entry(today(), "From elsewhere"), author_user_id: "user-1", encrypted_text: "its-old-seal", sealed_elsewhere: true };
    state.listJournalEntries.mockResolvedValue([row]);
    state.listMembers.mockResolvedValue([
      { id: "person-1", display_name: "Alice", is_self: true, user_id: "user-1", journal_visibility: "family" },
    ]);
    const saveWith = async (change: () => void) => {
      renderPage();
      await screen.findByDisplayValue("From elsewhere");
      change();
      const update = screen.getByRole("button", { name: /update entry/i });
      await waitFor(() => expect((update as HTMLButtonElement).disabled).toBe(false));
      fireEvent.click(update);
      fireEvent.click(await screen.findByRole("button", { name: /replace entry/i }));
      await waitFor(() => expect(state.putJournalEntry).toHaveBeenCalled());
      const body = state.putJournalEntry.mock.calls[0][1] as { text: string; encrypted_text?: string };
      cleanup();
      localStorage.clear();
      state.putJournalEntry.mockClear();
      return body;
    };
    // Only the mood: sealing the words again would make them look written here.
    const moodOnly = await saveWith(() => fireEvent.click(screen.getByRole("radio", { name: "Good" })));
    expect([moodOnly.text, moodOnly.encrypted_text]).toEqual(["", "its-old-seal"]);
    const rewritten = await saveWith(() => fireEvent.change(screen.getByLabelText("Journal entry"), { target: { value: "Mine now" } }));
    expect(rewritten.encrypted_text).toBeTruthy();
    expect(rewritten.encrypted_text).not.toBe("its-old-seal");
  });

  it("refuses plaintext fallback when vault is locked in TNO mode", async () => {
    // Simulate TNO mode with server pin present, but VK_Journal absent (locked):
    localStorage.setItem(
      serverPinStorageKey(),
      JSON.stringify({ issuer_pk: "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", recovery_sha256: null }),
    );
    state.listJournalEntries.mockResolvedValue([]);
    const lockedEvents: Event[] = [];
    const onLocked = (ev: Event) => lockedEvents.push(ev);
    window.addEventListener("dm-vault-locked", onLocked);

    try {
      renderPage();
      const textarea = await screen.findByLabelText("Journal entry");
      fireEvent.change(textarea, { target: { value: "Never send in clear" } });
      const saveBtn = screen.getByRole("button", { name: /save entry/i });
      await waitFor(() => expect((saveBtn as HTMLButtonElement).disabled).toBe(false));
      fireEvent.click(saveBtn);

      await waitFor(() => expect(lockedEvents.length).toBe(1));
      expect(state.putJournalEntry).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener("dm-vault-locked", onLocked);
    }
  });

  it("always seals the author's own journal for a session the OPAQUE flow opened: with no key, the save is refused", async () => {
    // No server pin, no epoch, no journal key in this browser (a second tab, storage cleared):
    // the old rule saw no sign of custody and sent the prose as plain text.
    markOpaqueSession("user-1");
    state.listJournalEntries.mockResolvedValue([]);
    state.listMembers.mockResolvedValue([
      { id: "person-1", display_name: "Alice", is_self: true, user_id: "user-1", journal_visibility: "private" },
    ]);
    const lockedEvents: Event[] = [];
    const onLocked = (ev: Event) => lockedEvents.push(ev);
    window.addEventListener("dm-vault-locked", onLocked);
    try {
      renderPage();
      const textarea = await screen.findByLabelText("Journal entry");
      fireEvent.change(textarea, { target: { value: "Never send in clear" } });
      const saveBtn = screen.getByRole("button", { name: /save entry/i });
      await waitFor(() => expect((saveBtn as HTMLButtonElement).disabled).toBe(false));
      fireEvent.click(saveBtn);

      await waitFor(() => expect(lockedEvents.length).toBe(1));
      expect(await screen.findByText("Unlock your vault before saving private diary notes.")).toBeTruthy();
      expect(state.putJournalEntry).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener("dm-vault-locked", onLocked);
    }
  });
});

describe("JournalPage keeps typed words when the day holds another entry", () => {
  const saved = (text: string, revision: string, more: Partial<JournalEntry> = {}): JournalEntry => ({
    ...entry(today(), text),
    updated_at: revision,
    ...more,
  });
  const conflict = () =>
    Object.assign(new Error("conflict"), {
      status: 409,
      isApiResponse: true,
      detail: { code: "journal_entry_conflict", message: "x" },
    });
  const field = () => screen.getByLabelText("Journal entry") as HTMLTextAreaElement;
  const type = (value: string) => fireEvent.change(field(), { target: { value } });
  const button = (name: string) => screen.findByRole("button", { name });
  const sentBody = (call: number) => state.putJournalEntry.mock.calls[call]![1];
  const key = () => draftKey("user-1", "person-1", today());

  it("a late read keeps the text and offers both entries", async () => {
    let land!: (rows: JournalEntry[]) => void;
    state.listJournalEntries.mockReturnValue(new Promise((resolve) => { land = resolve; }));
    renderPage();
    await screen.findByLabelText("Journal entry");
    type("Typed before the read");
    await act(async () => land([saved("Stored earlier", "r1")]));

    expect(await screen.findByText(JOURNAL_CONFLICT_COPY.changed)).toBeTruthy();
    expect(field().value).toBe("Typed before the read");
    expect(within(screen.getByRole("alert")).getByText("Stored earlier")).toBeTruthy();
    expect((saveButton() as HTMLButtonElement).disabled).toBe(true);

    fireEvent.click(await button(JOURNAL_CONFLICT_COPY.useSaved));
    expect(field().value).toBe("Stored earlier");
    expect(screen.queryByText(JOURNAL_CONFLICT_COPY.changed)).toBeNull();
    expect(state.putJournalEntry).not.toHaveBeenCalled();
  });

  it("a refused save keeps the text, and Keep mine sends it over the version shown", async () => {
    state.listJournalEntries.mockResolvedValue([saved("First", "r1")]);
    renderPage();
    await screen.findByDisplayValue("First");
    type("Mine");
    state.putJournalEntry.mockRejectedValueOnce(conflict());
    state.listJournalEntries.mockResolvedValue([saved("Theirs", "r2")]);
    fireEvent.click(saveButton());
    fireEvent.click(await button("Replace entry"));

    expect(await screen.findByText(JOURNAL_CONFLICT_COPY.refused)).toBeTruthy();
    expect(field().value).toBe("Mine");
    expect(sentBody(0)).toMatchObject({ text: "Mine", expected_updated_at: "r1" });

    fireEvent.click(await button(JOURNAL_CONFLICT_COPY.keepMine));
    await waitFor(() => expect(state.putJournalEntry).toHaveBeenCalledTimes(2));
    expect(sentBody(1)).toMatchObject({ text: "Mine", expected_updated_at: "r2" });
    const keys = state.putJournalEntry.mock.calls.map((c) => c[2].idempotencyKey);
    expect(keys[0]).not.toBe(keys[1]);
  });

  it("a refused save whose entry was deleted offers to keep or discard the text", async () => {
    state.listJournalEntries.mockResolvedValue([saved("First", "r1")]);
    renderPage();
    await screen.findByDisplayValue("First");
    type("Mine");
    state.putJournalEntry.mockRejectedValueOnce(conflict());
    state.listJournalEntries.mockResolvedValue([]);
    fireEvent.click(saveButton());
    fireEvent.click(await button("Replace entry"));

    expect(await screen.findByText(JOURNAL_CONFLICT_COPY.deleted)).toBeTruthy();
    expect(field().value).toBe("Mine");
    fireEvent.click(await button(JOURNAL_CONFLICT_COPY.keepMine));
    await waitFor(() => expect(state.putJournalEntry).toHaveBeenCalledTimes(2));
    expect(sentBody(1).expected_updated_at).toBeNull();
  });

  it("a refused save says so when the day reads the same as before", async () => {
    state.listJournalEntries.mockResolvedValue([]);
    renderPage();
    await waitFor(() => expect(state.listJournalEntries).toHaveBeenCalled());
    type("Mine");
    state.putJournalEntry.mockRejectedValueOnce(conflict());
    await waitFor(() => expect((saveButton() as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(saveButton());
    expect(await screen.findByText(JOURNAL_CONFLICT_COPY.refused)).toBeTruthy();
    expect(field().value).toBe("Mine");
  });

  it("when the day cannot be read again after a refusal, the text stays and Save stays off", async () => {
    state.listJournalEntries.mockResolvedValue([saved("First", "r1")]);
    renderPage();
    await screen.findByDisplayValue("First");
    type("Mine");
    state.putJournalEntry.mockRejectedValueOnce(conflict());
    state.listJournalEntries.mockRejectedValue(new Error("offline"));
    fireEvent.click(saveButton());
    fireEvent.click(await button("Replace entry"));

    await waitFor(() => expect(state.listJournalEntries.mock.calls.length).toBeGreaterThan(1));
    await waitFor(() => expect((saveButton() as HTMLButtonElement).disabled).toBe(true));
    expect(field().value).toBe("Mine");
    expect(state.putJournalEntry).toHaveBeenCalledTimes(1);

    state.listJournalEntries.mockResolvedValue([saved("Theirs", "r2")]);
    fireEvent.click((await screen.findAllByRole("button", { name: "Try again" }))[0]!);
    expect(await screen.findByText(JOURNAL_CONFLICT_COPY.refused)).toBeTruthy();
    expect(field().value).toBe("Mine");
  });

  it("a damaged day says so and is replaced only after its own question", async () => {
    state.listJournalEntries.mockResolvedValue([saved("", "r1", { mood: null, unreadable: "damaged" })]);
    renderPage();
    expect((await screen.findAllByText(JOURNAL_UNREADABLE_COPY.damaged)).length).toBe(2); // editor and list
    type("Written again");
    await waitFor(() => expect((saveButton() as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(saveButton());
    expect(await screen.findByText(JOURNAL_UNREADABLE_COPY.replaceBody)).toBeTruthy();
    expect(state.putJournalEntry).not.toHaveBeenCalled();
    fireEvent.click(await button("Replace entry"));
    await waitFor(() => expect(state.putJournalEntry).toHaveBeenCalledTimes(1));
    expect(sentBody(0)).toMatchObject({ text: "Written again", expected_updated_at: "r1", replace_unreadable: true });
  });

  it("a damaged day that opens again under the same revision is shown before typed words replace it", async () => {
    state.listJournalEntries.mockResolvedValue([saved("", "r1", { mood: null, unreadable: "damaged" })]);
    const view = renderPage();
    await screen.findAllByText(JOURNAL_UNREADABLE_COPY.damaged);
    type("Written again");
    view.unmount();
    state.listJournalEntries.mockResolvedValue([saved("Readable after all", "r1")]);
    renderPage();
    fireEvent.click(await button(JOURNAL_CONFLICT_COPY.keepMine));
    fireEvent.click(saveButton());
    fireEvent.click(await button("Replace entry"));
    await waitFor(() => expect(state.putJournalEntry).toHaveBeenCalledTimes(1));
    expect(sentBody(0)).toMatchObject({ text: "Written again", expected_updated_at: "r1" });
    expect(sentBody(0).replace_unreadable).toBeUndefined();
  });

  it("the replace question goes away when the damaged day opens after all", async () => {
    state.listJournalEntries.mockResolvedValue([saved("", "r1", { mood: null, unreadable: "damaged" })]);
    const { queryClient } = renderPage();
    await screen.findAllByText(JOURNAL_UNREADABLE_COPY.damaged);
    type("Written again");
    fireEvent.click(saveButton());
    await screen.findByText(JOURNAL_UNREADABLE_COPY.replaceBody);
    state.listJournalEntries.mockResolvedValue([saved("Readable after all", "r1")]);
    await act(() => queryClient.invalidateQueries({ queryKey: ["journal"] }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Replace entry" })).toBeNull());
    expect(await button(JOURNAL_CONFLICT_COPY.keepMine)).toBeTruthy();
    expect(state.putJournalEntry).not.toHaveBeenCalled();
  });

  it("Keep mine over a day that turned out damaged still asks", async () => {
    state.listJournalEntries.mockResolvedValue([saved("First", "r1")]);
    renderPage();
    await screen.findByDisplayValue("First");
    type("Mine");
    state.putJournalEntry.mockRejectedValueOnce(conflict());
    state.listJournalEntries.mockResolvedValue([saved("", "r2", { mood: null, unreadable: "damaged" })]);
    fireEvent.click(saveButton());
    fireEvent.click(await button("Replace entry"));
    expect(await screen.findByRole("button", { name: JOURNAL_CONFLICT_COPY.discardMine })).toBeTruthy();
    fireEvent.click(await button(JOURNAL_CONFLICT_COPY.keepMine));
    expect(await screen.findByText(JOURNAL_UNREADABLE_COPY.replaceBody)).toBeTruthy();
    expect(state.putJournalEntry).toHaveBeenCalledTimes(1);
    fireEvent.click(await button("Replace entry"));
    await waitFor(() => expect(state.putJournalEntry).toHaveBeenCalledTimes(2));
    expect(sentBody(1)).toMatchObject({ text: "Mine", expected_updated_at: "r2", replace_unreadable: true });
  });

  it("a locked day can be neither replaced nor deleted, and keeps what was typed", async () => {
    state.listJournalEntries.mockResolvedValue([saved("", "r1", { mood: null, unreadable: "locked" })]);
    renderPage();
    expect((await screen.findAllByText(JOURNAL_UNREADABLE_COPY.locked)).length).toBe(2);
    type("Mine");
    expect((saveButton() as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("button", { name: /^Delete entry for/ })).toBeNull();
    expect(field().value).toBe("Mine");
  });

  it("a draft from an older version asks instead of saving over the newer one", async () => {
    localStorage.setItem(
      key(),
      JSON.stringify({ text: "Written yesterday", mood: null, tags: [], conditions: [], base: "r1" }),
    );
    state.listJournalEntries.mockResolvedValue([saved("Newer", "r2")]);
    renderPage();
    expect(await screen.findByText(JOURNAL_CONFLICT_COPY.changed)).toBeTruthy();
    expect(field().value).toBe("Written yesterday");
  });

  it("a draft from the version still saved is restored without a question", async () => {
    localStorage.setItem(
      key(),
      JSON.stringify({ text: "More words", mood: 3, tags: [], conditions: [], base: "r1" }),
    );
    state.listJournalEntries.mockResolvedValue([saved("First", "r1")]);
    renderPage();
    expect(await screen.findByText(JOURNAL_CONFLICT_COPY.restored)).toBeTruthy();
    await waitFor(() => expect((saveButton() as HTMLButtonElement).disabled).toBe(false));
    expect(field().value).toBe("More words");
    expect(screen.queryByText(JOURNAL_CONFLICT_COPY.changed)).toBeNull();
  });

  it("leaving straight after typing keeps the draft and the version it started from", async () => {
    state.listJournalEntries.mockResolvedValue([saved("First", "r1")]);
    const view = renderPage();
    await screen.findByDisplayValue("First");
    type("Half a thought");
    view.unmount();
    expect(JSON.parse(localStorage.getItem(key())!)).toMatchObject({ text: "Half a thought", base: "r1" });
  });
});
