import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoSupplements, demoUnit } from "../../.storybook/withApp";
import { EmergencyCard } from "@/components/EmergencyCard";
import { ReportView } from "@/components/ReportView";
import { SupplementReminderDialog } from "@/components/SupplementReminderDialog";
import { SupplementsCard } from "@/components/SupplementsCard";
import { ApiError, api } from "@/lib/api";
import { toast } from "sonner";
import { describeSchedule, type DoseSchedule } from "@/lib/doseSchedule";
import * as doseSchedule from "@/lib/doseSchedule";
import { ADHERENCE_BUILDING, TREATMENT_CYCLES_POINTER } from "@/lib/supplements";
import type { Me, Report, Role, Supplement, SupplementIntake } from "@/lib/types";
import { addDaysIso, clearUserFormatPreferences, formatClock, formatDate, formatTime, setUserFormatPreferences, today } from "@/lib/utils";
import { ActiveMemberProvider, useActiveMember } from "@/providers/ActiveMemberProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { HubRichTile } from "@/components/hubs/HubRichTile";
import { SupplementsPage } from "./SupplementsPage";

// "Skip for now" dismisses. The first-run setup layer shows once; after a skip (or
// for a read-only viewer) an empty page is the compact canonical EmptyState — never a second
// blurred overlay repeating the same copy with another Add button. jest-dom is not registered
// here, so assertions are plain.

function renderWithApp(
  ui: ReactNode,
  {
    onboarding = {},
    role = "owner",
    seed,
    route,
  }: {
    onboarding?: Me["onboarding"];
    role?: Role;
    seed?: (qc: QueryClient) => void;
    route?: string;
  } = {},
) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], {});
  seed?.(qc);
  // Every read not seeded or mocked stays pending — nothing here may reach the network.
  vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise<Response>(() => {}));
  const unit = { ...demoUnit, role };
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={route ? [route] : undefined}>
        <AuthContext.Provider
          value={{
            user: { ...demoMe, onboarding: { ...demoMe.onboarding, ...onboarding } },
            loading: false,
            sessionUnverified: false,
            login: async () => null,
            completeTwofa: async () => {},
            loginWithPasskey: async () => {},
            logout: () => {},
            refreshUser: async () => {},
          }}
        >
          <UnitContext.Provider value={{ units: [unit], activeUnit: unit, setActiveUnitId: () => {} }}><FeatureFlagProvider>
            {ui}
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function renderPage({
  kind = "medication",
  onboarding = {},
  role = "owner",
  supplements = [],
  intakes = [],
  route,
  flags = {},
  onClient,
}: {
  kind?: "supplement" | "medication";
  onboarding?: Me["onboarding"];
  role?: Role;
  supplements?: Supplement[];
  intakes?: SupplementIntake[];
  route?: string;
  flags?: Record<string, boolean>;
  onClient?: (qc: QueryClient) => void;
} = {}) {
  vi.spyOn(api, "listSupplements").mockResolvedValue(supplements);
  vi.spyOn(api, "listSupplementIntakes").mockResolvedValue(intakes);
  return renderWithApp(
    <ActiveMemberProvider>
      <SupplementsPage kind={kind} />
    </ActiveMemberProvider>,
    {
      onboarding,
      role,
      route,
      seed: (qc) => { qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], flags); onClient?.(qc); },
    },
  );
}

describe("Treatment cycles pointer", () => {
  const pointer = () => screen.queryByRole("link", { name: TREATMENT_CYCLES_POINTER });

  it("sends the person on Medications to their own Treatment cycles", async () => {
    renderPage({ flags: { medications: true, treatments: true } });
    await waitFor(() =>
      expect(pointer()?.getAttribute("href")).toBe(`/treatments/${demoMembers[0].id}`),
    );
  });

  it("stays away while treatments is off, because the page would refuse them", async () => {
    renderPage({ flags: { medications: true } });
    expect(await screen.findByRole("heading", { name: "Medications" })).toBeTruthy();
    expect(pointer()).toBeNull();
  });

  it("is not offered on Supplements", async () => {
    renderPage({ kind: "supplement", flags: { supplements: true, treatments: true } });
    expect(await screen.findByRole("heading", { name: "Supplements" })).toBeTruthy();
    expect(pointer()).toBeNull();
  });
});

const PREVIEW_COPY = /like the preview behind this/;

describe("Earlier dose account formatting", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }, { locale: "en-GB", timezone: "UTC" });
  });
  afterEach(() => {
    cleanup();
    clearUserFormatPreferences();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it.each([["2026-06-22", "06/22/2026"], ["bad", "Date unavailable"]])(
    "formats a date-only legacy intake tooltip from %s", async (day, label) => {
      // Supply the fetched day explicitly so schedule-day filtering does not hide the
      // malformed-date display case. The tooltip must still refuse to show the raw value.
      vi.spyOn(doseSchedule, "todayIn").mockReturnValue(day);
      const supplement = { ...demoSupplements[0], schedule: {
        ...doseSchedule.scheduleOf(demoSupplements[0], "2026-06-22"), tz: "UTC",
      } };
      renderPage({ supplements: [supplement], intakes: [{
        id: "legacy-dose", supplement_id: demoSupplements[0].id, member_id: "mem_self",
        taken_on: day, taken_at: null, source: "manual", dose: null,
      }] });
      expect(await screen.findByTitle(`Logged on ${label}`)).toBeTruthy();
    },
  );

  it.each([["2026-06-21", "06/21/2026"], ["bad", "Date unavailable"]])(
    "formats a stopped regimen's supplied end date %s", async (day, label) => {
      renderPage({ supplements: [{ ...demoSupplements[0], active: false, ended_on: day }] });
      fireEvent.click(await screen.findByRole("button", { name: /Stopped medications/ }));
      expect(screen.getByText(text => text.endsWith(`Stopped taking ${label}`))).toBeTruthy();
      if (day === "2026-06-21") {
        act(() => setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }));
        expect(screen.getByText(text => text.endsWith("Stopped taking 21/06/2026"))).toBeTruthy();
      }
    },
  );

  it("uses shared date and time fields and saves the selected account day and instant once", async () => {
    vi.setSystemTime(new Date("2026-06-22T23:30:00Z"));
    const log = vi.spyOn(api, "logSupplement").mockResolvedValue({} as Awaited<ReturnType<typeof api.logSupplement>>);
    renderPage({ supplements: [{ ...demoSupplements[0], started_on: "2026-01-01" }] });
    fireEvent.click(await screen.findByRole("button", { name: "Earlier…" }));
    const day = screen.getByLabelText("Date the dose was taken") as HTMLInputElement;
    const clock = screen.getByLabelText("Time the dose was taken") as HTMLInputElement;
    expect(day.type).toBe("date");
    expect(clock.type).toBe("time");
    expect(day.value).toBe("2026-06-23");
    expect(clock.value).toBe("05:15");
    expect(day.getAttribute("max")).toBe("2026-06-23");
    expect(clock.getAttribute("max")).toBe("05:15");
    expect(day.getAttribute("aria-description")).toBe("06/23/2026");
    expect(clock.getAttribute("aria-description")).toBe("5:15 AM");
    fireEvent.change(day, { target: { value: "2026-06-22" } });
    fireEvent.change(clock, { target: { value: "08:05" } });
    expect(clock.getAttribute("max")).toBeNull();
    expect(clock.getAttribute("aria-description")).toBe("8:05 AM");
    fireEvent.click(screen.getByRole("button", { name: "Log" }));
    await waitFor(() => expect(log).toHaveBeenCalledWith("fam_demo", demoSupplements[0].id,
      { taken_on: "2026-06-22", taken_at: "2026-06-22T02:20:00.000Z" }, expect.any(Object)));
  });

  it("files an earlier dose on its schedule's own day", async () => {
    vi.setSystemTime(new Date("2026-06-22T23:30:00Z"));
    const log = vi.spyOn(api, "logSupplement").mockResolvedValue({} as Awaited<ReturnType<typeof api.logSupplement>>);
    renderPage({ supplements: [{ ...demoSupplements[0], started_on: "2026-01-01",
      schedule: doseSchedule.defaultSchedule("Pacific/Auckland") }] });
    fireEvent.click(await screen.findByRole("button", { name: "Earlier…" }));
    fireEvent.change(screen.getByLabelText("Date the dose was taken"), { target: { value: "2026-06-21" } });
    fireEvent.change(screen.getByLabelText("Time the dose was taken"), { target: { value: "22:00" } });
    fireEvent.click(screen.getByRole("button", { name: "Log" }));
    // 22:00 in Kathmandu on the 21st is 04:15 on the 22nd in Auckland.
    await waitFor(() => expect(log).toHaveBeenCalledWith("fam_demo", demoSupplements[0].id,
      { taken_on: "2026-06-22", taken_at: "2026-06-21T16:15:00.000Z" }, expect.any(Object)));
  });

  it("reads the dose history up to the schedule's own day", async () => {
    vi.setSystemTime(new Date("2026-06-22T14:00:00Z"));
    // Still the 22nd in Kathmandu, already the 23rd in Auckland.
    renderPage({ supplements: [{ ...demoSupplements[0], started_on: "2026-01-01",
      schedule: doseSchedule.defaultSchedule("Pacific/Auckland") }] });
    await screen.findByRole("button", { name: "Earlier…" });
    await waitFor(() => expect(api.listSupplementIntakes).toHaveBeenCalledWith("fam_demo",
      expect.objectContaining({ supplement_id: demoSupplements[0].id, end: "2026-06-23" })));
  });

  it("sends a refused one-tap dose again at the time it was tapped", async () => {
    vi.setSystemTime(new Date("2026-06-22T08:00:00Z"));
    const log = vi.spyOn(api, "logSupplement").mockRejectedValue(new ApiError(422, "Check the fictional dose", undefined, true));
    renderPage({ supplements: [{ ...demoSupplements[0], started_on: "2026-01-01" }] });
    fireEvent.click(await screen.findByRole("button", { name: /^Log (a )?dose/ }));
    await screen.findByText("Check the highlighted details and try again.");
    vi.setSystemTime(new Date("2026-06-22T08:40:00Z"));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(log).toHaveBeenCalledTimes(2));
    expect(log.mock.calls[1]).toEqual(log.mock.calls[0]);
    expect(log.mock.calls[0][2]).toEqual({ taken_at: "2026-06-22T08:00:00.000Z" });
  });

  it("keeps an empty or future selection from saving", async () => {
    renderPage({ supplements: [demoSupplements[0]] });
    fireEvent.click(await screen.findByRole("button", { name: "Earlier…" }));
    fireEvent.change(screen.getByLabelText("Time the dose was taken"), { target: { value: "18:00" } });
    expect(screen.getByRole("button", { name: "Log" })).toHaveProperty("disabled", true);
    fireEvent.change(screen.getByLabelText("Date the dose was taken"), { target: { value: "" } });
    expect(screen.getByRole("button", { name: "Log" })).toHaveProperty("disabled", true);
  });
});

describe("stopped regimen reactivation", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear(); });
  it.each([
    [new ApiError(409, "Synthetic reactivation refusal"), "Synthetic reactivation refusal"],
    [new Error("Raw transport detail"), "Could not reactivate."],
  ])("shows the appropriate failure reason for %s", async (failure, message) => {
    const errorToast = vi.spyOn(toast, "error");
    const update = vi.spyOn(api, "updateSupplement").mockRejectedValue(failure);
    renderPage({ onboarding: { medications: "done" }, supplements: [{ ...demoSupplements[0],
      id: "stopped-fixture", name: "Synthetic stopped medication", active: false, kind: "medication" }] });
    fireEvent.click(await screen.findByRole("button", { name: /Stopped medications/ }));
    fireEvent.click(screen.getByRole("button", { name: "Start taking again" }));
    await waitFor(() => expect(errorToast).toHaveBeenCalledWith(message));
    expect(update).toHaveBeenCalledWith("fam_demo", "stopped-fixture", { active: true });
    expect(screen.getByText("Synthetic stopped medication")).toBeTruthy();
  });
});

describe("SupplementsPage empty state", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("first run shows the setup layer with Skip for now", async () => {
    renderPage();
    expect(await screen.findByRole("heading", { name: "Add your current medications" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Skip for now" })).toBeTruthy();
  });

  it("after a skip shows the compact empty state, not a second blurred overlay", async () => {
    renderPage({ onboarding: { medications: "skipped" } });
    expect(await screen.findByRole("heading", { name: "No medications yet" })).toBeTruthy();
    expect(
      screen.getByText("Medications you add appear here with their schedule, doses and reminders."),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Skip for now" })).toBeNull();
    expect(screen.queryByText(PREVIEW_COPY)).toBeNull();
    // The header's Add button is the only one — the empty state carries no action of its own.
    expect(screen.getAllByRole("button", { name: /^add medication$/i })).toHaveLength(1);
  });

  it("the supplements page says the same in its own words after a skip", async () => {
    renderPage({ kind: "supplement", onboarding: { supplements: "skipped" } });
    expect(await screen.findByRole("heading", { name: "No supplements yet" })).toBeTruthy();
    expect(
      screen.getByText("Supplements you add appear here with their schedule and adherence."),
    ).toBeTruthy();
    expect(screen.queryByText(PREVIEW_COPY)).toBeNull();
  });

  it("a read-only viewer sees the compact empty state and no add button", async () => {
    renderPage({ role: "viewer" });
    expect(await screen.findByRole("heading", { name: "No medications yet" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /add medication/i })).toBeNull();
    expect(screen.queryByRole("button", { name: "Skip for now" })).toBeNull();
    expect(screen.queryByText(PREVIEW_COPY)).toBeNull();
  });
});

const weekdaysOnly: DoseSchedule = {
  pattern: "weekdays",
  every: 1,
  weekdays: [0, 1, 2, 3, 4],
  month_day: null,
  cycle_on: null,
  cycle_off: null,
  anchor_date: "2026-09-07",
  slots: [{ time: "08:00", label: null }],
  remind: true,
  tz: "Europe/London",
};

// Whether an item is due is read from its schedule on the schedule's own day,
// never from the row's `due_today` — so a test about due/not due pins the clock. `Date` only:
// react-query and user-event keep real timers.
const SATURDAY = new Date("2026-09-26T12:00:00Z"); // Saturday in Europe/London
const WEDNESDAY = new Date("2026-09-23T12:00:00Z");
function pinClock(at: Date) {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(at);
  });
  afterEach(() => vi.useRealTimers());
}

// A weekdays-only item on a weekend: nothing is due today. No dose/timing/food, so a meta
// line is exactly the schedule's description.
const notDue: Supplement = {
  ...demoSupplements[0],
  id: "supp_weekdays",
  name: "Metformin",
  dose: null,
  dose_unit: null,
  timing: null,
  intake_timing: null,
  frequency: "custom",
  schedule: weekdaysOnly,
  due_today: false,
  target_per_day: 1,
  doses_today: 0,
  taken_today: false,
};

describe("SupplementsPage stack card", () => {
  pinClock(SATURDAY);
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("a scheduled item on a non-dose day says Not due today and shows its schedule", async () => {
    renderPage({ kind: "supplement", supplements: [notDue] });
    expect(await screen.findByText("Not due today")).toBeTruthy();
    expect(screen.getByText(describeSchedule(weekdaysOnly, formatClock))).toBeTruthy();
    expect(screen.queryByText("0/1 today")).toBeNull();
  });

  // The server's `due_today` was its own (UTC) date; the chip follows the schedule's day.
  it("reads due today from the schedule, not the row's stale due_today", async () => {
    renderPage({ kind: "supplement", supplements: [{ ...notDue, due_today: true }] });
    expect(await screen.findByText("Not due today")).toBeTruthy();
    expect(screen.queryByText("0/1 today")).toBeNull();
  });

  // "As needed" means pattern `as_needed`, nothing else. A scheduled item has no
  // 30-day adherence while nothing was expected yet (created on a non-dose day, most of a
  // 12-weekly cycle) or while it is too new to score — it says "Not enough
  // history", never "As needed".
  it("a scheduled item with no adherence yet says Not enough history; only as-needed says As needed", async () => {
    const waiting = { status: "waiting" as const, minimum_days: 15, available_on: "2026-09-21" };
    renderPage({ kind: "supplement", supplements: [{ ...notDue, adherence_30d: null, adherence_availability: waiting }] });
    expect(await screen.findByText("Metformin")).toBeTruthy();
    expect(screen.queryByText(/As needed/)).toBeNull();
    // The pill says "Building history" and is described by its one sentence below.
    const pill = screen.getByText(ADHERENCE_BUILDING);
    const note = screen.getByText("Not enough history yet — adherence appears after 15 days");
    expect(pill.getAttribute("aria-describedby")).toBe(note.id);
    expect(screen.queryByRole("img", { name: /30-day adherence/ })).toBeNull();
    cleanup();

    const prn: Supplement = {
      ...notDue,
      id: "supp_prn",
      name: "Ibuprofen",
      dose: 200,
      dose_unit: "mg",
      frequency: "as_needed",
      schedule: { ...weekdaysOnly, pattern: "as_needed", weekdays: [], slots: [], remind: false },
      target_per_day: null,
      adherence_30d: null,
    };
    renderPage({ kind: "supplement", supplements: [prn] });
    // The pill; the meta line reads "200 mg · As needed".
    expect(await screen.findByText("As needed")).toBeTruthy();
  });

  // TWIN: Android RegimenInspectionTest / iOS DateGridTests — neutral includes today in progress.
  // One explanation region for the list — each distinct sentence once, each pill
  // described by its own; a response cached before the field existed is worked out locally.
  it("lists each distinct history sentence once and points every pill at its own", async () => {
    const waiting = { status: "waiting" as const, minimum_days: 15, available_on: "2026-09-21" };
    const rows: Supplement[] = [
      { ...notDue, id: "a", name: "Alpha", adherence_30d: null, adherence_availability: waiting },
      { ...notDue, id: "b", name: "Beta", adherence_30d: null, adherence_availability: waiting },
      { ...notDue, id: "c", name: "Gamma", adherence_30d: null, adherence_availability: { status: "start_unknown" } },
    ];
    renderPage({ kind: "supplement", supplements: rows });
    expect((await screen.findAllByText("Alpha")).length).toBeGreaterThan(0);
    const region = screen.getByRole("list", { name: "Why some adherence figures are not shown yet" });
    const items = within(region).getAllByRole("listitem").map((li) => li.textContent);
    expect(items).toEqual([
      "Not enough history yet — adherence appears after 15 days",
      "Add a start date to show adherence.",
    ]);
    const pills = screen.getAllByText(ADHERENCE_BUILDING);
    expect(pills).toHaveLength(3);
    const [w, u] = within(region).getAllByRole("listitem");
    expect(pills.map((p) => p.getAttribute("aria-describedby"))).toEqual([w.id, w.id, u.id]);
  });

  it("works history out locally for a response cached before the field existed", async () => {
    const { adherence_availability: _drop, ...cached } = { ...notDue, adherence_30d: null, adherence_availability: null };
    void _drop;
    renderPage({ kind: "supplement", supplements: [{ ...cached, started_on: null }] });
    expect(await screen.findByText("Add a start date to show adherence.")).toBeTruthy();
  });

  it("explains a neutral today with one of two scheduled doses as not yet complete", async () => {
    const day = today();
    const row: Supplement = {
      ...demoSupplements[0], frequency: "twice_daily", schedule: undefined,
      target_per_day: 2, started_on: addDaysIso(day, -7), ended_on: null,
    };
    renderPage({
      kind: "supplement", supplements: [row],
      intakes: [{ id: "partial-today", supplement_id: row.id, member_id: row.member_id,
        taken_on: day, taken_at: null, dose: null, source: "manual" }],
    });
    const cell = await screen.findByRole("button", {
      name: name => name.startsWith(`${formatDate(day, { weekday: "long", month: "long", day: "numeric" })} — 1 taken · 2 expected`),
    });
    expect(cell.className).not.toMatch(/bg-(sage|ochre)/);
    expect(screen.getByText("1 of 2 doses taken")).toBeTruthy();
  });

  // a day before the item started was read out as "0/1 taken" — a miss that
  // never was. The cell already renders off; its name now says why.
  it("names heatmap days before the item started as not taking", async () => {
    const started = addDaysIso(today(), -3);
    renderPage({
      kind: "supplement",
      supplements: [{ ...demoSupplements[0], started_on: started }],
    });
    const cell = (d: string, status: string) =>
      screen.getByRole("button", {
        name: name => name.startsWith(`${formatDate(d, { weekday: "long", month: "long", day: "numeric" })} — ${status}`),
      });
    await screen.findByText(/^0 of 3 days$/);
    expect(cell(addDaysIso(started, -1), "0 taken · outside active period")).toBeTruthy();
    expect(cell(started, "0 taken · 1 expected")).toBeTruthy();
  });

  it("the intake heatmap never counts a non-dose day as missed", async () => {
    // A once-a-week item that started 13 days ago with nothing logged: its dose day 3 and 10
    // days ago are the only misses — the other past days expected nothing. (One target for
    // every day painted all thirteen orange.)
    const doseDay = addDaysIso(today(), -3);
    const weekday = (new Date(`${doseDay}T12:00:00Z`).getUTCDay() + 6) % 7; // 0 = Mon
    const weekly: DoseSchedule = { ...weekdaysOnly, weekdays: [weekday], anchor_date: null };
    renderPage({
      kind: "supplement",
      supplements: [
        {
          ...demoSupplements[0],
          frequency: "weekly",
          schedule: weekly,
          due_today: false,
          started_on: addDaysIso(today(), -13),
        },
      ],
    });
    expect(await screen.findByText("0 of 2 days")).toBeTruthy();
  });

  it("control: a daily item due today keeps its n/target progress", async () => {
    renderPage({ kind: "supplement", supplements: [{ ...demoSupplements[0], due_today: true }] });
    expect(await screen.findByText("0/1 today")).toBeTruthy();
    expect(screen.queryByText("Not due today")).toBeNull();
  });
});

// Every other surface that lists a regimen reads its schedule the same way: the
// describeSchedule line, and "Not due today" rather than a 0/1 on a non-dose day.
describe("regimen displays elsewhere", () => {
  pinClock(SATURDAY);
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  const line = describeSchedule(weekdaysOnly, formatClock);
  const notDueMed: Supplement = { ...notDue, kind: "medication" };

  it("the person-page card shows the schedule, marks a not-due item, and tallies like its twins", async () => {
    const takenDaily: Supplement = {
      ...demoSupplements[0],
      due_today: true,
      taken_today: true,
      doses_today: 1,
    };
    renderWithApp(<SupplementsCard familyId="fam_demo" member={demoMembers[0]} />, {
      seed: (qc) =>
        qc.setQueryData(["supplements", "fam_demo", "mem_self", "supplement"], [takenDaily, notDue]),
    });
    expect(await screen.findByText(`${line} · Not due today`)).toBeTruthy();
    // "Taken today" counts the whole active stack, exactly as the Android `SupplementStackSection`
    // and iOS `PersonSections` twins do (`taken_today` over `stack.size`): 1 of 2 on every
    // platform. Narrowing it to what is due would be a cross-platform change, not a web one.
    expect(screen.getByText((content, el) => el?.tagName === "SPAN" && content === "1 / 2")).toBeTruthy();
    expect(screen.queryByText("Nothing due")).toBeNull();
  });

  // On the person-page card: its "As needed" badge is for pattern `as_needed` only.
  it("the person-page card badges only an as-needed item As needed", async () => {
    const prn: Supplement = {
      ...notDue,
      id: "supp_prn",
      name: "Ibuprofen",
      dose: 200,
      dose_unit: "mg",
      frequency: "as_needed",
      schedule: { ...weekdaysOnly, pattern: "as_needed", weekdays: [], slots: [], remind: false },
      target_per_day: null,
      adherence_30d: null,
    };
    renderWithApp(<SupplementsCard familyId="fam_demo" member={demoMembers[0]} />, {
      seed: (qc) =>
        qc.setQueryData(
          ["supplements", "fam_demo", "mem_self", "supplement"],
          [{ ...notDue, adherence_30d: null, adherence_availability: { status: "too_sparse" } }, prn],
        ),
    });
    expect(await screen.findByText(`${line} · Not due today`)).toBeTruthy();
    // One badge — Ibuprofen's (its meta line reads "200 mg · As needed"). The scheduled item
    // with no figure says why it has none instead.
    expect(screen.getAllByText("As needed")).toHaveLength(1);
    expect(screen.getByText("200 mg · As needed")).toBeTruthy();
    expect(screen.getByText("Not enough history yet — fewer than 3 doses are expected in this scoring period.")).toBeTruthy();
  });

  it("the emergency card reads a medication's schedule, and a legacy row its frequency", async () => {
    const legacy: Supplement = {
      ...demoSupplements[0],
      id: "supp_legacy",
      name: "Lisinopril",
      kind: "medication",
      dose: 10,
      dose_unit: "mg",
      frequency: "twice_daily",
      schedule: undefined,
    };
    renderWithApp(<EmergencyCard familyId="fam_demo" member={demoMembers[0]} />, {
      seed: (qc) => {
        qc.setQueryData(["records", "fam_demo", "complete", "mem_self"], { rows: [], privateLeftOut: false });
        qc.setQueryData(["supplements", "fam_demo", "mem_self", "medication", "noted"], { rows: [notDueMed, legacy], privateLeftOut: false });
      },
    });
    expect(await screen.findByText(`Metformin · ${line}`)).toBeTruthy();
    expect(screen.getByText("Lisinopril · 10 mg · Every day · twice a day")).toBeTruthy();
  });

  // A stored label/time contradiction is never repaired on read — the emergency
  // card states the time actually saved (08:00), not the label's default (21:00).
  it("the emergency card keeps a stored 'At night' at 08:00 as saved", async () => {
    const conflict: DoseSchedule = { ...weekdaysOnly, slots: [{ time: "08:00", label: "night" }] };
    const nightly: Supplement = { ...notDueMed, id: "supp_conflict", name: "Nightly", schedule: conflict };
    renderWithApp(<EmergencyCard familyId="fam_demo" member={demoMembers[0]} />, {
      seed: (qc) => {
        qc.setQueryData(["records", "fam_demo", "complete", "mem_self"], { rows: [], privateLeftOut: false });
        qc.setQueryData(["supplements", "fam_demo", "mem_self", "medication", "noted"], { rows: [nightly], privateLeftOut: false });
      },
    });
    const text = describeSchedule(conflict, formatClock);
    expect(text).toContain(`at night (${formatClock("08:00")})`);
    expect(await screen.findByText(`Nightly · ${text}`)).toBeTruthy();
    expect(screen.queryByText(new RegExp(formatClock("21:00")))).toBeNull();
  });

  it("the condition hub reads a medication's schedule, and a legacy row its frequency", async () => {
    // The canonical medication tile must describe rich schedules and legacy frequencies.
    const scheduled: Supplement = { ...notDueMed, dose: 500, dose_unit: "mg" };
    const legacy: Supplement = {
      ...demoSupplements[0],
      id: "supp_legacy",
      name: "Lisinopril",
      kind: "medication",
      dose: 10,
      dose_unit: "mg",
      frequency: "twice_daily",
      schedule: undefined,
    };
    renderWithApp(
      <HubRichTile familyId="fam_demo" member={demoMembers[0]} recordId="rec_condition" range={{ preset: "90d" }}
        tile={{ id: "meds", kind: "medications", width: "half", height: "short", supplement_ids: [] }} />,
      {
        route: "/condition/rec_condition",
        seed: (qc) => {
          qc.setQueryData(["supplements", "fam_demo", "mem_self", "medication"], [scheduled, legacy]);
        },
      },
    );
    expect(await screen.findByText(`500 mg · ${line}`)).toBeTruthy();
    expect(screen.getByText("10 mg · Twice daily")).toBeTruthy();
    expect(screen.queryByText(/Custom schedule/)).toBeNull();
  });

  it("the report shows the server's readable schedule as-is and maps a legacy value", () => {
    // The report DTO has no `schedule`: report_share.py writes describe_schedule() into
    // `frequency`. An older payload still carries a legacy value.
    const item = {
      brand: null,
      form: null,
      intake_timing: null,
      route: null,
      prescriber: null,
    };
    const report: Report = {
      member_name: "Jane Doe",
      generated_at: "2026-09-25T10:00:00Z",
      expires_at: "2026-10-25T10:00:00Z",
      sections: ["supplements"],
      window_days: null,
      profile: null,
      records: [],
      measurements: [],
      labs: [],
      immunizations: [],
      hereditary: [],
      supplements: [
        {
          ...item,
          name: "Metformin",
          kind: "medication",
          dose: "500",
          dose_unit: "mg",
          frequency: "Mon, Wed, Fri · 08:00",
        },
        {
          ...item,
          name: "Vitamin D3",
          kind: "supplement",
          dose: "1000",
          dose_unit: "IU",
          frequency: "daily",
        },
      ],
      treatments: [],
      lifestyle: null,
      nutrition: [],
      exercise: [],
      sleep: null,
      assessments: [],
      documents: [],
      cycle: null,
      triggers: [],
      nutrition_note: "",
    };
    render(<ReportView showPrint={false} metaLine="" report={report} />);
    expect(screen.getByText("500 mg · Mon, Wed, Fri · 08:00")).toBeTruthy();
    expect(screen.getByText("1000 IU · Daily")).toBeTruthy();
  });
});

// Ruling (iOS `legacyTimingLabel`, and Android): an item saved
// before dose schedules may still carry a time of day ("morning"). Once any dose has its own
// time or label, that says when — the old value would only repeat or contradict it
// ("… · with dinner (18:30) · Morning") — so it shows ONLY while no dose says when.
describe("legacy time of day", () => {
  // A weekday, so the weekdays-only item is due and the person-page card's line is the
  // schedule alone (no "· Not due today").
  pinClock(WEDNESDAY);
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  const untimed: DoseSchedule = {
    ...weekdaysOnly,
    pattern: "daily",
    weekdays: [],
    slots: [{ time: null, label: null }],
    remind: false,
  };
  const labelled: DoseSchedule = { ...untimed, slots: [{ time: null, label: "with_dinner" }] };
  const morning = (id: string, name: string, schedule: DoseSchedule): Supplement => ({
    ...notDue,
    id,
    name,
    timing: "morning",
    frequency: "daily",
    schedule,
    due_today: true,
  });
  const timedItem = morning("supp_timed", "Metformin", weekdaysOnly);
  const labelledItem = morning("supp_labelled", "Iron", labelled);
  const untimedItem = morning("supp_untimed", "Vitamin D3", untimed);
  const line = (s: DoseSchedule) => describeSchedule(s, formatClock);

  it("the stack card shows it only while no dose says when", async () => {
    renderPage({ kind: "supplement", supplements: [timedItem, labelledItem, untimedItem] });
    expect(await screen.findByText(`${line(untimed)} · Morning`)).toBeTruthy();
    expect(screen.getByText(line(weekdaysOnly))).toBeTruthy();
    expect(screen.getByText(line(labelled))).toBeTruthy();
    expect(screen.getAllByText(/Morning/)).toHaveLength(1);
    // Its icon is the same legacy value: only the untimed card's chip wears the sunrise.
    expect(document.querySelectorAll(".lucide-sunrise")).toHaveLength(1);
  });

  it("the person-page card shows it only while no dose says when", async () => {
    renderWithApp(<SupplementsCard familyId="fam_demo" member={demoMembers[0]} />, {
      seed: (qc) =>
        qc.setQueryData(
          ["supplements", "fam_demo", "mem_self", "supplement"],
          [timedItem, labelledItem, untimedItem],
        ),
    });
    expect(await screen.findByText(`${line(untimed)} · Morning`)).toBeTruthy();
    expect(screen.getByText(line(weekdaysOnly))).toBeTruthy();
    expect(screen.getByText(line(labelled))).toBeTruthy();
    expect(screen.getAllByText(/Morning/)).toHaveLength(1);
  });

  it("the reminder dialog reads the schedule, and the time of day only while no dose says when", async () => {
    const dialog = (supplementId: string) =>
      renderWithApp(
        <SupplementReminderDialog
          familyId="fam_demo"
          supplementId={supplementId}
          memberId={timedItem.member_id}
          canEdit
          open
          onOpenChange={() => {}}
        />,
        {
          seed: (qc) =>
            qc.setQueryData(
              ["supplements", "fam_demo", "notification", timedItem.member_id],
              [{ ...timedItem, frequency: "custom", dose: 500, dose_unit: "mg" }, untimedItem],
            ),
        },
      );
    const timed = dialog("supp_timed");
    // A custom schedule used to read "Custom schedule · Morning".
    expect(await screen.findByText(`500 mg · ${line(weekdaysOnly)}`)).toBeTruthy();
    expect(screen.queryByText(/Custom schedule|Morning/)).toBeNull();
    timed.unmount();

    dialog("supp_untimed");
    expect(await screen.findByText(`${line(untimed)} · Morning`)).toBeTruthy();
  });
});

// Regression: Home's "Review" on a missed medication (and a course's "Open") landed on the whole
// list. `?item=<id>` is the item it was about: scrolled to, marked, and its intake history shown.
describe("SupplementsPage deep link to one item", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  const med = (id: string, name: string): Supplement => ({
    ...demoSupplements[0],
    id,
    name,
    kind: "medication",
    active: true,
  });

  it("scrolls to and marks the linked medication, and shows its intake history", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    renderPage({
      supplements: [med("supp_a", "Metformin"), med("supp_b", "Lisinopril")],
      route: "/medications/mem_self?item=supp_b",
    });
    expect(await screen.findByText("Lisinopril · Intake")).toBeTruthy();
    const linked = document.querySelector('[aria-current="true"]');
    expect(linked?.textContent).toContain("Lisinopril");
    expect(linked?.textContent).not.toContain("Metformin");
    expect(scroll.mock.contexts).toContain(linked);
  });

  it("marks nothing without a link", async () => {
    renderPage({ supplements: [med("supp_a", "Metformin"), med("supp_b", "Lisinopril")] });
    expect(await screen.findByText("Metformin · Intake")).toBeTruthy();
    expect(document.querySelector('[aria-current="true"]')).toBeNull();
  });
});

describe("kind-specific regimen management", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear(); });
  it.each(["medication", "supplement"] as const)("confirms stopping a %s and preserves history", async (kind) => {
    const user = userEvent.setup();
    const row = {...demoSupplements[0], id: "kind-row", name: "Example", kind, active: true, supplement_class: "future_code"};
    const update = vi.spyOn(api, "updateSupplement").mockResolvedValue({...row, active: false});
    const del = vi.spyOn(api, "deleteSupplement");
    const log = vi.spyOn(api, "logSupplement");
    const remove = vi.spyOn(api, "deleteSupplementIntake");
    const success = vi.spyOn(toast, "success");
    renderPage({kind, onboarding: {medications: "done", supplements: "done"}, supplements: [row]});
    expect(await screen.findByText(kind === "medication" ? "Other medicine" : "Other supplement")).toBeTruthy();
    const actions = kind === "medication" ? "Medication actions" : "Supplement actions";
    await user.click(screen.getByRole("button", {name: actions}));
    expect(screen.queryByText("Deactivate")).toBeNull();
    await user.click(screen.getByRole("menuitem", {name: "Stop taking"}));
    expect(await screen.findByText("Stop taking Example? Reminders will stop. Your dose history will be kept.")).toBeTruthy();
    await user.click(screen.getByRole("button", {name: "Keep taking"}));
    expect(update).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", {name: actions}));
    await user.click(screen.getByRole("menuitem", {name: "Stop taking"}));
    await user.click(screen.getByRole("button", {name: "Stop taking"}));
    await waitFor(() => expect(update).toHaveBeenCalledOnce());
    expect(update.mock.calls[0].slice(0,2)).toEqual(["fam_demo", "kind-row"]);
    expect(update.mock.calls[0][2]).toMatchObject({active: false});
    expect(success).toHaveBeenCalledWith("Stopped taking");
    expect(del).not.toHaveBeenCalled(); expect(log).not.toHaveBeenCalled(); expect(remove).not.toHaveBeenCalled();
  });
  it.each(["medication", "supplement"] as const)("mounts exact %s delete and reminder copy", async (kind) => {
    const user = userEvent.setup();
    const row = {...demoSupplements[0], id: "kind-row", name: "Example", kind, active: true};
    renderPage({kind, onboarding: {medications: "done", supplements: "done"}, supplements: [row]});
    await user.click(await screen.findByRole("button", {name: kind === "medication" ? "Medication actions" : "Supplement actions"}));
    await user.click(screen.getByRole("menuitem", {name: "Delete"}));
    expect(await screen.findByText(`This removes the ${kind} and its dose history.`)).toBeTruthy();
    cleanup();
    renderWithApp(<SupplementReminderDialog familyId="fam_demo" supplementId={row.id} memberId={row.member_id} canEdit open onOpenChange={() => {}} />,
      {seed: (qc) => qc.setQueryData(["supplements", "fam_demo", "notification", row.member_id], [row])});
    expect(await screen.findByRole("heading", {name: row.name})).toBeTruthy();
  });
});


describe("B complete cards and next due", () => {
  afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); localStorage.clear(); });
  const row = (): Supplement => ({ ...demoSupplements[0], kind: "medication", active: true,
    name: "FictionalLongUnbreakableMedicationName".repeat(4), started_on: "2026-09-07", ended_on: null,
    schedule: { pattern: "weekdays", every: 1, weekdays: [0], month_day: null, cycle_on: null,
      cycle_off: null, anchor_date: "2026-09-07", slots: Array.from({length: 12}, (_, i) => ({time: `${String(i + 8).padStart(2, "0")}:00`, label: null})), remind: false, tz: "Europe/London" }
  });
  it("keeps the complete name and twelve-slot summary visible and shows next due", async () => {
    const s = row();
    renderPage({ onboarding: {medications: "done"}, supplements: [s] });
    const name = await screen.findByText(s.name);
    expect(name.className).not.toMatch(/truncate|line-clamp/);
    const meta = screen.getByText(new RegExp("12 times a day"));
    expect(meta.className).not.toMatch(/truncate|line-clamp/);
    expect(await screen.findByText(/^Next due:/)).toBeTruthy();
    expect(screen.getByRole("button", {name: "Medication actions"})).toBeTruthy();
  });
  it.each([
    ["2026-09-07T10:00:00Z", "Couldn't check today"],
    ["2026-09-08T10:00:00Z", "Not due today"],
  ])("withholds next due when today's history is unavailable at %s", async (at, progress) => {
    vi.useFakeTimers({toFake: ["Date"]});
    vi.setSystemTime(new Date(at));
    vi.spyOn(api, "listSupplements").mockResolvedValue([row()]);
    vi.spyOn(api, "listSupplementIntakes").mockRejectedValue(new Error("Synthetic failed read"));
    renderWithApp(<ActiveMemberProvider><SupplementsPage kind="medication" /></ActiveMemberProvider>, { onboarding: { medications: "done" } });
    await screen.findByRole("alert");
    expect(await screen.findByText(progress)).toBeTruthy();
    expect(screen.queryByText(/^Next due:/)).toBeNull();
  });
  it("keeps a stopped regimen's full name and start action visible", async () => {
    const s = {...row(), active: false};
    renderPage({onboarding: {medications: "done"}, supplements: [s]});
    await userEvent.click(await screen.findByRole("button", {name: /Stopped medications/}));
    expect(screen.getByText(s.name).className).not.toMatch(/truncate|line-clamp/);
    expect(screen.getByRole("button", {name: "Start taking again"})).toBeTruthy();
  });
  it("reminder cards keep complete non-daily names and next due", async () => {
    const s = row();
    renderWithApp(<SupplementReminderDialog familyId="fam_demo" supplementId={s.id} memberId={s.member_id} canEdit open onOpenChange={() => {}} />, {
      seed: qc => qc.setQueryData(["supplements", "fam_demo", "notification", s.member_id], [s]),
    });
    const name = await screen.findByText(s.name);
    expect(name.className).not.toMatch(/truncate|line-clamp/);
    expect(screen.getByText(/^Next due:/)).toBeTruthy();
    expect(screen.getByText(/12 times a day/)).toBeTruthy();
  });
  it("person summary uses known server doses and keeps full text", async () => {
    const s = row();
    renderWithApp(<SupplementsCard familyId="fam_demo" member={demoMembers[0]} kind="medication" />, {seed: qc => qc.setQueryData(["supplements", "fam_demo", demoMembers[0].id, "medication"], [s])});
    expect((await screen.findByText(s.name)).className).not.toMatch(/truncate|line-clamp/);
    expect(screen.getByText(/^Next due:/)).toBeTruthy();
  });
});

it("reads the schedule's current day before counting handled slots across a date boundary", async () => {
  vi.useFakeTimers({toFake: ["Date"]});
  vi.setSystemTime(new Date("2026-09-07T18:30:00Z"));
  setUserFormatPreferences({ timezone: "UTC" });
  const s: Supplement = {...demoSupplements[0], kind: "medication", name: "Fictional zoned medication",
    started_on: "2026-09-07", schedule: {pattern: "weekdays", every: 1, weekdays: [1], month_day: null,
      cycle_on: null, cycle_off: null, anchor_date: "2026-09-07", remind: false, tz: "Asia/Kathmandu",
      slots: [{time: "08:00", label: null}, {time: "20:00", label: null}]}};
  const read = vi.spyOn(api, "listSupplementIntakes").mockImplementation(async (_fid, params) =>
    params?.end === "2026-09-08" ? [{id: "own-day", supplement_id: s.id, member_id: s.member_id,
      taken_on: "2026-09-08", taken_at: null, source: "manual", dose: null}] : []);
  vi.spyOn(api, "listSupplements").mockResolvedValue([s]);
  try {
    renderWithApp(<ActiveMemberProvider><SupplementsPage kind="medication" /></ActiveMemberProvider>, {onboarding: {medications: "done"}});
    const next = await screen.findByText(/^Next due:/);
    expect(read.mock.calls.some(([, params]) => params?.end === "2026-09-08")).toBe(true);
    expect(next.textContent).toBe(`Next due: ${formatDate("2026-09-08T14:15:00Z")} · ${formatTime("2026-09-08T14:15:00Z")}`);
  } finally { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); clearUserFormatPreferences(); }
});

// TWIN boundary mounts: Android RegimenAdaptiveTest / CareInsuranceNotificationRetryTest,
// iOS RegimenPresentationTests. Raw server counts have no civil-day stamp for legacy rows.
it.each(["person", "reminder", "stack"])("withholds a zoneless Sunday prediction with Monday's server count on the %s mount", async mount => {
  vi.useFakeTimers({toFake: ["Date"]});
  vi.setSystemTime(new Date("2026-09-07T00:30:00Z"));
  setUserFormatPreferences({ timezone: "America/Los_Angeles" });
  const s: Supplement = {...demoSupplements[0], kind: "medication", name: "Fictional Sunday medication",
    active: true, started_on: "2026-09-01", ended_on: null, doses_today: 0, taken_today: false,
    schedule: {pattern: "weekdays", every: 1, weekdays: [6], month_day: null, cycle_on: null,
      cycle_off: null, anchor_date: "2026-09-06", slots: [{time: null, label: null}], remind: false, tz: null}};
  vi.spyOn(api, "listSupplements").mockResolvedValue([s]);
  vi.spyOn(api, "listSupplementIntakes").mockResolvedValue([{id: "sunday-taken", supplement_id: s.id,
    member_id: s.member_id, taken_on: "2026-09-06", taken_at: null, source: "manual", dose: null}]);
  try {
    if (mount === "person") renderWithApp(<SupplementsCard familyId="fam_demo" member={demoMembers[0]} kind="medication" />);
    else if (mount === "reminder") renderWithApp(<SupplementReminderDialog familyId="fam_demo" supplementId={s.id} memberId={s.member_id} canEdit open onOpenChange={() => {}} />);
    else renderWithApp(<ActiveMemberProvider><SupplementsPage kind="medication" /></ActiveMemberProvider>, {onboarding: {medications: "done"}});
    await screen.findByText(s.name);
    if (mount === "stack") await screen.findByText("1/1 today");
    expect(screen.queryByText(/^Next due:/)).toBeNull();
  } finally { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); clearUserFormatPreferences(); }
});


describe("C dated inspection", () => {
  pinClock(new Date("2026-09-07T12:00:00Z"));
  afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear(); clearUserFormatPreferences(); });
  const row = {...notDue, schedule: {...weekdaysOnly, pattern: "daily" as const}, started_on: "2026-09-01"};
  const records: SupplementIntake[] = [
    {id: "intake-0802", supplement_id: row.id, member_id: row.member_id, taken_on: "2026-09-06", taken_at: "2026-09-06T07:02:00Z", dose: "2.5 mg", source: "manual"},
    {id: "intake-date-only", supplement_id: row.id, member_id: row.member_id, taken_on: "2026-09-06", taken_at: null, dose: null, source: "manual"},
  ];
  async function open(role: Role = "owner", onClient?: (qc: QueryClient) => void) {
    setUserFormatPreferences({ timezone: "Europe/London" });
    renderPage({role, supplements: [row], onboarding: {medications: "done"}, onClient});
    vi.mocked(api.listSupplementIntakes).mockResolvedValue(records);
    // The first read may already have started: retry via invalidation is avoided by waiting for
    // the populated history fixture supplied before the asynchronous supplements read resolves.
    const prefix = formatDate("2026-09-06", {weekday: "long", month: "long", day: "numeric"});
    const day = await screen.findByRole("button", {name: n => n.startsWith(`${prefix} —`)});
    fireEvent.click(day);
    return day;
  }
  it("opens on the last five weeks with today selected, and shows a pressed day without writes", async () => {
    const log = vi.spyOn(api, "logSupplement");
    const remove = vi.spyOn(api, "deleteSupplementIntake");
    const day = await open();
    expect(document.querySelectorAll("[data-history-date]")[0].getAttribute("data-history-date")).toBe("2026-08-10");
    expect(await screen.findByText("Time not recorded")).toBeTruthy();
    expect(screen.getByText(/ · 2\.5 mg$/)).toBeTruthy();
    expect(day.closest("[role=gridcell]")!.getAttribute("aria-selected")).toBe("true");
    // The ring around the chosen day has to survive cn().
    expect(day.className).toContain("[outline-style:solid] outline-2");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(log).not.toHaveBeenCalled(); expect(remove).not.toHaveBeenCalled();
  });
  // TWIN: Android RegimenInspectionTest / iOS RegimenInspectionTests historyLinesKeepTheRecordedAmount.
  it("names each dose's recorded amount on its history day", async () => {
    const day = await open();
    const label = day.getAttribute("aria-label")!;
    expect(label).toContain(`· time not recorded, ${formatTime(records[0].taken_at!)} · 2.5 mg`);
    expect(day.getAttribute("title")).toBe(label);
    cleanup();
    records.push({ ...records[1], id: "untimed-half", dose: "1000 IU (half dose)" });
    try {
      expect((await open()).getAttribute("aria-label")).toContain("time not recorded, time not recorded · 1000 IU (half dose)");
    } finally { records.pop(); }
  });
  it("moves by day and week in the calendar, and by week and day in the year, in read-only history", async () => {
    const log = vi.spyOn(api, "logSupplement"); const remove = vi.spyOn(api, "deleteSupplementIntake");
    const day = await open("viewer");
    const at = () => document.activeElement?.getAttribute("data-history-date");
    const grid = screen.getByRole("grid", { name: "Dose history" });
    expect(within(grid).getAllByRole("row")).toHaveLength(5);
    expect(within(grid).getAllByRole("button").filter(b => b.tabIndex === 0)).toEqual([day]);
    expect(day.getAttribute("aria-label")).toContain("Metformin");
    expect(day.getAttribute("aria-label")).toContain("2 taken · 1 expected");
    expect(day.getAttribute("aria-label")).toContain("time not recorded");
    const user = userEvent.setup();
    act(() => day.focus());
    await user.keyboard("{ArrowUp}"); expect(at()).toBe("2026-08-30");
    await user.keyboard("{ArrowLeft}"); expect(at()).toBe("2026-08-29");
    await user.keyboard("{Enter}");
    expect(await screen.findByText("0 taken · outside active period")).toBeTruthy();
    await user.tab();
    expect(grid.contains(document.activeElement)).toBe(false);
    fireEvent.click(screen.getByRole("tab", { name: "1 year" }));
    await waitFor(() => expect(document.querySelectorAll("[data-history-date]").length).toBe(366));
    const year = screen.getByRole("grid", { name: "Dose history" });
    expect(within(year).getAllByRole("row")).toHaveLength(7);
    // Buttons are at least 24px by default; here that would print one day over the next.
    expect(within(year).getAllByRole("button")[0].className).toContain("size-3 min-h-0 min-w-0");
    act(() => document.querySelector<HTMLButtonElement>('[data-history-date="2026-08-29"]')!.focus());
    await user.keyboard("{ArrowUp}"); expect(at()).toBe("2026-08-28");
    await user.keyboard("{ArrowLeft}"); expect(at()).toBe("2026-08-21");
    fireEvent.click(screen.getByRole("button", { name: "Day before" }));
    expect(await screen.findByText("Friday, August 28")).toBeTruthy();
    expect(log).not.toHaveBeenCalled(); expect(remove).not.toHaveBeenCalled();
  });
  it("clamps retained history focus after shrinking the window and announces the range", async () => {
    await open();
    fireEvent.click(screen.getByRole("tab", { name: "1 year" }));
    await waitFor(() => expect(document.querySelector('[data-history-date="2026-03-01"]')).toBeTruthy());
    act(() => document.querySelector<HTMLButtonElement>('[data-history-date="2026-03-01"]')!.focus());
    fireEvent.click(screen.getByRole("tab", { name: "5 weeks" }));
    await waitFor(() => expect(within(screen.getByRole("grid", { name: "Dose history" })).getAllByRole("button").filter(b => b.tabIndex === 0)[0].getAttribute("data-history-date")).toBe("2026-08-10"));
    expect(screen.getByText(/Visible dates:/).textContent).toContain("Active date:");
  });
  it("cancels then confirms precisely the described record id and retains the other record", async () => {
    const log = vi.spyOn(api, "logSupplement");
    const remove = vi.spyOn(api, "deleteSupplementIntake").mockResolvedValue(undefined);
    await open();
    const entry = screen.getByText(/ · 2\.5 mg$/).closest("li")!;
    fireEvent.click(within(entry).getByRole("button", {name: "Remove"}));
    const confirm = screen.getByRole("dialog", {name: "Remove this entry?"});
    expect(confirm.textContent).toContain("Metformin"); expect(confirm.textContent).toContain(formatTime(records[0].taken_at!));
    fireEvent.click(within(confirm).getByRole("button", {name: "Go back"}));
    expect(remove).not.toHaveBeenCalled();
    fireEvent.click(within(entry).getByRole("button", {name: "Remove"}));
    vi.mocked(api.listSupplementIntakes).mockResolvedValue([records[1]]);
    fireEvent.click(within(screen.getByRole("dialog", {name: "Remove this entry?"})).getByRole("button", {name: "Remove this entry"}));
    await waitFor(() => expect(remove).toHaveBeenCalledExactlyOnceWith("fam_demo", "intake-0802"));
    await waitFor(() => expect(screen.queryByText(/ · 2\.5 mg$/)).toBeNull());
    expect(screen.getByText("Time not recorded")).toBeTruthy(); expect(log).not.toHaveBeenCalled();
  });
  // Another device's dose refetches the history: the open question and the grid must stay.
  it("keeps the confirmation open and blocked while the history refreshes", async () => {
    const remove = vi.spyOn(api, "deleteSupplementIntake");
    let client!: QueryClient;
    await open("owner", qc => { client = qc; });
    fireEvent.click(screen.getAllByRole("button", {name: "Remove"})[1]);
    let finish!: (rows: SupplementIntake[]) => void;
    vi.mocked(api.listSupplementIntakes).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    act(() => { void client.invalidateQueries({queryKey: ["supplements"]}); });
    const confirm = () => within(screen.getByRole("dialog", {name: "Remove this entry?"})).getByRole<HTMLButtonElement>("button", {name: /Remove this entry/});
    await waitFor(() => expect(confirm().disabled).toBe(true));
    expect(screen.queryByText("Loading…")).toBeNull();
    finish(records);
    await waitFor(() => expect(confirm().disabled).toBe(false));
    expect(remove).not.toHaveBeenCalled();
  });
  it("reads an item with no start date back to its first dose, so the weeks since are not hidden", async () => {
    renderPage({supplements: [{...row, started_on: null}], onboarding: {medications: "done"}});
    vi.mocked(api.listSupplementIntakes).mockImplementation(async (_family, params) =>
      params?.start && params.start <= "2026-07-01" ? [{...records[0], taken_on: "2026-07-01"}] : []);
    expect(await screen.findByText("0 of 28 days")).toBeTruthy();
  });
  // Each day square once searched the whole dose list for the start day.
  it("does not read the whole dose list again for every day of a year", async () => {
    let reads = 0;
    const dose = {...records[0], taken_on: "2026-09-01", get status() { reads++; return "taken" as const; }};
    renderPage({supplements: [{...row, started_on: null}], onboarding: {medications: "done"}});
    vi.mocked(api.listSupplementIntakes).mockResolvedValue([dose]);
    const year = await screen.findByRole("tab", {name: "1 year"});
    await screen.findByText(/of \d+ days/);
    reads = 0;
    fireEvent.click(year);
    await waitFor(() => expect(document.querySelector('[data-history-date="2025-10-01"]')).toBeTruthy());
    expect(reads).toBeGreaterThan(0);
    expect(reads).toBeLessThan(365);
  });
  it("offers no removal in read-only history", async () => {
    await open("viewer");
    expect(await screen.findByText("Time not recorded")).toBeTruthy();
    expect(screen.queryByRole("button", {name: "Remove"})).toBeNull();
  });
  it.each(["a start date", "no start date"])("loads doses older than a year for All time with %s", async start => {
    const oldDate = "2024-02-03";
    renderPage({supplements: [{...row, started_on: start === "no start date" ? null : "2024-01-01"}], onboarding: {medications: "done"}});
    vi.mocked(api.listSupplementIntakes).mockImplementation(async (_family, params) =>
      params?.start && params.start <= oldDate && params.end && params.end >= oldDate
        ? [{...records[0], id: "older-dose", taken_on: oldDate, taken_at: null, dose: "Historic amount"}] : []);
    fireEvent.click(await screen.findByRole("tab", {name: "All time"}));
    await waitFor(() => expect(document.querySelector(`[data-history-date="${oldDate}"]`)).toBeTruthy());
    fireEvent.click(document.querySelector(`[data-history-date="${oldDate}"]`)!);
    expect(await screen.findByText("Time not recorded · Historic amount")).toBeTruthy();
    expect(screen.getByText("1 of 1 dose taken")).toBeTruthy();
  });
  it("does not use the cached weeks as complete history while All time is loading", async () => {
    renderPage({supplements: [{...row, started_on: "2024-01-01"}], onboarding: {medications: "done"}});
    await screen.findByText("Today, Monday, September 7");
    let finish!: (rows: Awaited<ReturnType<typeof api.listSupplementIntakes>>) => void;
    vi.mocked(api.listSupplementIntakes).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    fireEvent.click(screen.getByRole("tab", {name: "All time"}));
    expect(await screen.findByText("Loading…")).toBeTruthy();
    expect(document.querySelector("[data-history-date]")).toBeNull();
    finish([{...records[0], taken_on: "2024-02-03", taken_at: null}]);
    await waitFor(() => expect(document.querySelector('[data-history-date="2024-02-03"]')).toBeTruthy());
  });
  it("counts no days for an item that has not started", async () => {
    renderPage({supplements: [{...row, started_on: "2026-12-01"}], onboarding: {medications: "done"}});
    expect(await screen.findByText("No days to count in this period")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", {name: "All time"}));
    expect(await screen.findByText("No days to count in this period")).toBeTruthy();
  });
});

describe("exact regimen search target", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-09-07T12:00:00Z"));
  });
  afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); localStorage.clear(); });

  it.each(["medication", "supplement"] as const)("reveals a stopped %s and inspects only its history without writes", async kind => {
    const target = { ...demoSupplements[0], id: "stopped-target", kind, active: false,
      name: "Same name", member_id: "mem_self", started_on: "2026-09-01", ended_on: "2026-09-06" };
    const log = vi.spyOn(api, "logSupplement");
    const patch = vi.spyOn(api, "updateSupplement");
    const remove = vi.spyOn(api, "deleteSupplementIntake");
    renderPage({ kind, role: "viewer", supplements: [
      { ...target, id: "first", active: true, ended_on: null }, target,
    ], route: `/${kind === "medication" ? "medications" : "supplements"}?member=mem_self&item=stopped-target` });
    await screen.findByText("Same name · Intake");
    expect(document.getElementById("linked-stopped-target")?.getAttribute("aria-current")).toBe("true");
    await waitFor(() => expect(api.listSupplementIntakes).toHaveBeenCalledWith("fam_demo", expect.objectContaining({supplement_id: "stopped-target"})));
    expect(vi.mocked(api.listSupplementIntakes).mock.calls.some(([, p]) => p?.supplement_id === "first")).toBe(false);
    fireEvent.click(await screen.findByRole("button", {name: /September 6.*Same name/}));
    expect(await screen.findByText("Sunday, September 6")).toBeTruthy();
    expect(log).not.toHaveBeenCalled(); expect(patch).not.toHaveBeenCalled(); expect(remove).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", {name: /Start taking/})).toBeNull();
  });

  it.each([[], [{...demoSupplements[0], id: "first", kind: "medication", member_id: "mem_self"}] as Supplement[]].map(supplements => ({ supplements })))(
    "shows unavailable for an explicit missing id without another item's history", async ({ supplements }) => {
      renderPage({role: "viewer", supplements, route: "/medications?member=mem_self&item=deleted"});
      expect(await screen.findByText("This item is no longer available.")).toBeTruthy();
      expect(screen.queryByText(/ · Intake$/)).toBeNull();
      expect(vi.mocked(api.listSupplementIntakes).mock.calls.some(([, p]) => !!p?.supplement_id)).toBe(false);
    },
  );
});

function SearchTargetNavigation() {
  const navigate = useNavigate();
  return <>
    <button onClick={() => navigate("/medications?member=mem_self&item=second")}>Other item target</button>
    <button onClick={() => navigate("/medications?member=mem_father&item=father-item")}>Other person target</button>
  </>;
}

it("replaces the history owner when item and person change on the mounted page", async () => {
  vi.useFakeTimers({toFake: ["Date"]});
  vi.setSystemTime(new Date("2026-09-07T12:00:00Z"));
  const items = [
    {...demoSupplements[0], kind: "medication", id: "first", name: "First fixture", member_id: "mem_self"},
    {...demoSupplements[0], kind: "medication", id: "second", name: "Second fixture", member_id: "mem_self"},
    {...demoSupplements[0], kind: "medication", id: "father-item", name: "Other person fixture", member_id: "mem_father"},
  ] as Supplement[];
  vi.spyOn(api, "listSupplements").mockImplementation(async (_, params) => items.filter(s => s.member_id === params?.member_id));
  vi.spyOn(api, "listSupplementIntakes").mockResolvedValue([]);
  try {
    renderWithApp(<ActiveMemberProvider><SearchTargetNavigation /><SupplementsPage kind="medication" /></ActiveMemberProvider>,
      {role: "viewer", route: "/medications?member=mem_self&item=first", seed: qc => {
        qc.setQueryData(["members", "fam_demo"], [...demoMembers.filter(m => m.id !== "mem_father"), {...demoMembers[0], id: "mem_father", display_name: "Other person", is_self: false}]);
      }});
    await screen.findByText("First fixture · Intake");
    // A deliberate history-chip choice must not override a later explicit search target.
    fireEvent.click(screen.getByRole("button", {name: "First fixture", pressed: true}));
    fireEvent.click(screen.getByRole("button", {name: "Other item target"}));
    await screen.findByText("Second fixture · Intake");
    expect(screen.queryByText("First fixture · Intake")).toBeNull();
    fireEvent.click(screen.getByRole("button", {name: "Other person target"}));
    await screen.findByText("Other person fixture · Intake");
    expect(screen.queryByText("Second fixture · Intake")).toBeNull();
    expect(document.getElementById("linked-father-item")?.getAttribute("aria-current")).toBe("true");
  } finally { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); localStorage.clear(); }
});

// Drive the same provider action as AppShell's header, including its registered page navigator.
function HeaderPersonSwitch() {
  const { selectMember } = useActiveMember();
  const location = useLocation();
  return <>
    <button onClick={() => selectMember("mem_father")}>Switch to Sam</button>
    <button onClick={() => selectMember("mem_self")}>Keep Pat</button>
    <output data-testid="person-location">{location.pathname}{location.search}</output>
  </>;
}

describe("regimen selection after a header person change or deletion", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear(); });

  it.each(["medication", "supplement"] as const)("drops a linked %s on header change for populated and empty people", async kind => {
    for (const empty of [false, true]) {
      for (const legacy of [false, true]) {
        const base = kind === "medication" ? "/medications" : "/supplements";
        const pat = { ...demoSupplements[0], kind, id: "pat-item", name: "Pat fixture", member_id: "mem_self" };
        const sam = { ...pat, id: "sam-item", name: "Sam fixture", member_id: "mem_father" };
        const read = vi.spyOn(api, "listSupplements").mockImplementation(async (_, params) =>
          params?.member_id === "mem_self" ? [pat] : empty ? [] : [sam]);
        vi.spyOn(api, "listSupplementIntakes").mockResolvedValue([]);
        renderWithApp(<ActiveMemberProvider><HeaderPersonSwitch /><Routes>
          <Route path={`${base}/:memberId?`} element={<SupplementsPage kind={kind} />} />
        </Routes></ActiveMemberProvider>, { route: legacy
          ? `${base}?member=mem_self&item=pat-item` : `${base}/mem_self?item=pat-item`, seed: qc => {
          qc.setQueryData(["members", "fam_demo"], [demoMembers[0], { ...demoMembers[0], id: "mem_father", user_id: null, is_self: false, display_name: "Sam" }]);
        } });
        await screen.findByText("Pat fixture · Intake");
        fireEvent.click(screen.getByRole("button", { name: "Keep Pat" }));
        expect(screen.getByTestId("person-location").textContent).toBe(`${base}/mem_self?item=pat-item`);
        fireEvent.click(screen.getByRole("button", { name: "Switch to Sam" }));
        await waitFor(() => expect(read).toHaveBeenCalledWith("fam_demo", expect.objectContaining({ member_id: "mem_father" })));
        if (empty) expect(await screen.findByText(PREVIEW_COPY)).toBeTruthy();
        else expect(await screen.findByText("Sam fixture · Intake")).toBeTruthy();
        expect(screen.getByTestId("person-location").textContent).toBe(`${base}/mem_father`);
        expect(screen.queryByText("This item is no longer available.")).toBeNull();
        expect(screen.queryByText("Pat fixture · Intake")).toBeNull();
        cleanup(); vi.restoreAllMocks(); localStorage.clear();
      }
    }
  });

  it.each(["medication", "supplement"] as const)("keeps the Intake card when the chip-selected %s is deleted", async kind => {
    const first = { ...demoSupplements[0], kind, id: "first", name: "First fixture" };
    const second = { ...first, id: "second", name: "Second fixture" };
    let rows = [first, second];
    const remove = vi.spyOn(api, "deleteSupplement").mockImplementation(async () => { rows = [first]; });
    vi.spyOn(api, "listSupplements").mockImplementation(async () => rows);
    vi.spyOn(api, "listSupplementIntakes").mockResolvedValue([]);
    renderWithApp(<ActiveMemberProvider><SupplementsPage kind={kind} /></ActiveMemberProvider>);
    await screen.findByText("First fixture · Intake");
    fireEvent.click(screen.getByRole("button", { name: "Second fixture", pressed: false }));
    await screen.findByText("Second fixture · Intake");
    const user = userEvent.setup();
    await user.click(within(document.getElementById("linked-second")!).getByRole("button", { name: /actions$/ }));
    await user.click(screen.getByRole("menuitem", { name: "Delete" }));
    await user.click(within(screen.getByRole("dialog", { name: "Delete Second fixture?" })).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith("fam_demo", "second"));
    expect(await screen.findByText("First fixture · Intake")).toBeTruthy();
    expect(screen.queryByText("Second fixture · Intake")).toBeNull();
    expect(screen.queryByText("This item is no longer available.")).toBeNull();
  });
});

// The quick dose dialog logs either kind from this page. A supplement logged from Medications
// vanished: the page listed only its own kind. TWIN: Android QuickDoseVisibleOnChecklistTest.
describe("doses of the other kind logged today", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); });

  const med = { ...demoSupplements[0], id: "med1", name: "Metformin", kind: "medication",
    schedule: { ...doseSchedule.scheduleOf(demoSupplements[0], today()), tz: null } };
  const vitD = { ...demoSupplements[0], id: "vitd", name: "Vitamin D3", kind: "supplement",
    schedule: { ...doseSchedule.scheduleOf(demoSupplements[0], today()), tz: null } };
  const magnesium = { ...vitD, id: "mag", name: "Magnesium" };
  const dose = (supplement_id: string, amount: string | null = null): SupplementIntake => ({
    id: `dose-${supplement_id}`, supplement_id, member_id: "mem_self", taken_on: today(),
    taken_at: `${today()}T08:30:00Z`, source: "manual", dose: amount });

  function renderMeds(flags: Record<string, boolean>, regimens: Supplement[] = [med, vitD, magnesium]) {
    const list = vi.spyOn(api, "listSupplements").mockImplementation(async (_f, q) =>
      regimens.filter(s => s.kind === q?.kind));
    vi.spyOn(api, "listSupplementIntakes").mockResolvedValue([dose("med1"), dose("vitd", "1000 IU (half dose)")]);
    renderWithApp(<ActiveMemberProvider><SupplementsPage kind="medication" /></ActiveMemberProvider>, {
      seed: qc => qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], flags),
    });
    return list;
  }

  it("lists a supplement logged today on Medications, linked to its own regimen", async () => {
    renderMeds({ medications: true, supplements: true });
    expect(await screen.findByText("Supplements logged today")).toBeTruthy();
    const link = await screen.findByRole("link", { name: "Vitamin D3" });
    expect(link.getAttribute("href")).toBe("/supplements/mem_self?item=vitd");
    expect(link.closest("li")!.textContent).toContain(`Taken ${formatTime(`${today()}T08:30:00Z`)} · 1000 IU (half dose)`);
    // Only doses actually logged: an untaken supplement is not listed.
    expect(screen.queryByText("Magnesium")).toBeNull();
  });

  it("lists it under the first-run setup card too, when there are no medications yet", async () => {
    renderMeds({ medications: true, supplements: true }, [vitD, magnesium] as Supplement[]);
    expect(await screen.findByText(/like the preview behind this/)).toBeTruthy();
    expect(await screen.findByText("Supplements logged today")).toBeTruthy();
    expect((await screen.findByRole("link", { name: "Vitamin D3" })).getAttribute("href"))
      .toBe("/supplements/mem_self?item=vitd");
  });

  it("neither reads nor shows supplements when that page is hidden", async () => {
    const list = renderMeds({ medications: true });
    expect(await screen.findByText("Metformin")).toBeTruthy();
    expect(screen.queryByText("Supplements logged today")).toBeNull();
    expect(list.mock.calls.every(([, q]) => q?.kind === "medication")).toBe(true);
  });
});
