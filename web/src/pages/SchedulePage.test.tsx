import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { CalendarEvent, Member } from "@/lib/types";
import { addDaysIso, clearUserFormatPreferences, setUserFormatPreferences, today } from "@/lib/utils";
import { EventDetailBody } from "@/components/EventDetail";
import { SchedulePage } from "./SchedulePage";

const state = vi.hoisted(() => ({ resolveEvent: vi.fn(), toastError: vi.fn(), medications: true }));
// The page tests here are not about gating: every read is admitted (a resolved gate for family-1),
// and only the "medications" page switch varies. Everything else the module exports stays real.
vi.mock("@/lib/featureFlags", async (importOriginal) => {
  const { openReadGate } = await import("@/test/openReadGate");
  const gate = openReadGate("family-1");
  return {
    ...await importOriginal<typeof import("@/lib/featureFlags")>(),
    useFeatureFlags: () => (key: string) => key !== "medications" || state.medications,
    useFeatureReadGate: () => gate,
  };
});

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: state.toastError } }));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, resolveEvent: state.resolveEvent } };
});
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "family-1" } }),
}));
vi.mock("@/components/UnitSwitcher", () => ({ UnitSwitcher: () => null }));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("@/components/AddEventDialog", () => ({
  AddEventDialog: ({ defaultMemberId }: { defaultMemberId?: string }) => (
    <span data-testid="add-event-member">{defaultMemberId ?? "self"}</span>
  ),
}));
vi.mock("@/components/AddReminderDialog", () => ({
  AddReminderDialog: ({ defaultMemberId }: { defaultMemberId?: string }) => (
    <span data-testid="add-reminder-member">{defaultMemberId ?? "self"}</span>
  ),
}));
vi.mock("@/components/CalendarWidget", () => ({
  CalendarWidget: ({ memberId }: { memberId?: string }) => (
    <span data-testid="calendar-member">{memberId ?? "everyone"}</span>
  ),
}));
vi.mock("@/components/EventDetailDialog", () => ({ EventDetailDialog: () => null }));
vi.mock("@/components/MemberAvatar", () => ({ MemberAvatar: () => null }));

const members = [
  { id: "person-1", display_name: "Alice", is_deceased: false },
  { id: "person-2", display_name: "Bob", is_deceased: false },
] as Member[];

const event = (id: string, memberId: string, title: string) =>
  ({
    id,
    member_id: memberId,
    event_type: "appointment",
    scheduled_for: addDaysIso(today(), 2),
    scheduled_time: null,
    status: "scheduled",
    title,
    location: null,
    recurrence_interval: null,
    recurrence_unit: null,
  }) as CalendarEvent;

function Location() {
  const location = useLocation();
  return <span data-testid="location">{`${location.pathname}${location.search}`}</span>;
}

describe("SchedulePage reminder buckets", () => {
  afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

  it("moves a 20:00 reminder from Upcoming to Due now at 20:00, and orders both by the instant", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-06-22T09:00:20Z"));
    setUserFormatPreferences({ country: "GB", timezone: "UTC" }, { locale: "en-GB", timezone: "UTC" });
    const reminder = (id: string, time: string | null, due: string) => ({
      ...event(id, "person-1", `Reminder ${id}`), event_type: "measurement", scheduled_for: "2026-06-22",
      scheduled_time: time, timezone: "UTC", reminder_due_at: due,
    });
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    client.setQueryData(["members", "family-1"], members);
    client.setQueryData(["events", "family-1", "with-off"], [
      reminder("D", "21:00", "2026-06-22T21:00:00Z"), reminder("C", "20:00", "2026-06-22T20:00:00Z"),
      reminder("B", "08:00", "2026-06-22T08:00:00Z"), reminder("A", null, "2026-06-22T00:00:00Z"),
    ]);
    render(<QueryClientProvider client={client}><MemoryRouter><SchedulePage variant="reminders" /></MemoryRouter></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Upcoming and past reminders" }));
    // The rows with a switch are the list of reminders, not their occurrences.
    const listed = (n: HTMLElement) => n.closest("button")?.nextElementSibling?.getAttribute("role") === "switch";
    const order = () => screen.getAllByText(/^(Due now|Upcoming|Reminder \w)$/).filter((n) => !listed(n)).map((n) => n.textContent);
    expect(order()).toEqual(["Due now", "Reminder A", "Reminder B", "Upcoming", "Reminder C", "Reminder D"]);
    expect(screen.getByText(/Any time today/)).toBeTruthy();
    act(() => { vi.advanceTimersByTime(11 * 3_600_000 - 21_000); });
    expect(order().indexOf("Upcoming")).toBe(3);
    act(() => { vi.advanceTimersByTime(1_000); });
    expect(order()).toEqual(["Due now", "Reminder A", "Reminder B", "Reminder C", "Upcoming", "Reminder D"]);
  });
});

describe("SchedulePage person context", () => {
  it("lists reminders and coming appointments, not custom appointments, for the chosen person", () => {
    const qc = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    qc.setQueryData(["members", "family-1"], members);
    qc.setQueryData(["events", "family-1", "with-off"], [
      event("a", "person-2", "Eye clinic"),
      { ...event("b", "person-2", "Change the filter"), event_type: "other", is_reminder: true },
      { ...event("c", "person-2", "Parents evening"), event_type: "other", is_reminder: false },
    ]);
    render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={["/reminders?member=person-2"]}>
      <SchedulePage variant="reminders" />
    </MemoryRouter></QueryClientProvider>);
    expect(screen.getAllByText("Eye clinic")).toHaveLength(1);
    expect(screen.getByText("Change the filter")).toBeTruthy();
    expect(screen.queryByText("Parents evening")).toBeNull();
    expect(screen.getByTestId("add-reminder-member").textContent).toBe("person-2");
  });
  it("honors ?member on arrival and writes the selected person back to the URL", async () => {
    localStorage.setItem("mm-schedule-member:family-1", "person-1");
    const queryClient = new QueryClient({
      defaultOptions: { queries: { staleTime: Infinity, retry: false } },
    });
    queryClient.setQueryData(["members", "family-1"], members);
    queryClient.setQueryData(
      ["events", "family-1"],
      [event("event-1", "person-1", "Alice appointment"), event("event-2", "person-2", "Bob appointment")],
    );

    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/calendar?member=person-2"]}>
          <SchedulePage />
          <Location />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByRole("button", { name: "Bob" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText("Bob appointment")).toBeTruthy();
    expect(screen.queryByText("Alice appointment")).toBeNull();
    expect(screen.getByTestId("calendar-member").textContent).toBe("person-2");
    expect(screen.getByTestId("add-event-member").textContent).toBe("person-2");

    fireEvent.click(screen.getByRole("button", { name: "Alice" }));
    await waitFor(() =>
      expect(screen.getByTestId("location").textContent).toBe("/calendar?member=person-1"),
    );
    expect(screen.getByText("Alice appointment")).toBeTruthy();
    expect(screen.queryByText("Bob appointment")).toBeNull();
    expect(screen.getByTestId("add-event-member").textContent).toBe("person-1");
  });

  it.each(["calendar", "reminders"] as const)("lists and removes an existing AD8 reminder in %s", async (variant) => {
    const del = vi.spyOn(api, "deleteEvent").mockReset().mockResolvedValue(undefined);
    const queryClient = new QueryClient({
      defaultOptions: { queries: { staleTime: Infinity, retry: false }, mutations: { retry: false } },
    });
    const reminder: CalendarEvent = {
      ...event("ad8-reminder", "person-2", "Take AD8"), event_type: "assessment",
      questionnaire_key: "ad8", recurrence_interval: 1, recurrence_unit: "month",
    };
    queryClient.setQueryData(["members", "family-1"], members);
    queryClient.setQueryData(variant === "reminders" ? ["events", "family-1", "with-off"] : ["events", "family-1"], [reminder]);

    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/calendar?member=person-2"]}>
          <SchedulePage variant={variant} />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    if (variant === "reminders") fireEvent.click(screen.getByRole("button", { name: "Upcoming and past reminders" }));
    expect(screen.getAllByText("Take AD8").length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Delete event" }));
    expect(await screen.findByRole("dialog")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(del).toHaveBeenCalledExactlyOnceWith("family-1", "ad8-reminder"));
  });
});

describe("SchedulePage row resolve", () => {
  it("aResolveRetryReusesTheKey", async () => {
    // A lost response on "Mark done": the retry must carry the first attempt's key, or a living
    // reminder (already rolled forward by the first attempt) resolves its NEXT occurrence.
    state.resolveEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "event-2" });
    const queryClient = new QueryClient({
      defaultOptions: { queries: { staleTime: Infinity, retry: false }, mutations: { retry: false } },
    });
    queryClient.setQueryData(["members", "family-1"], members);
    queryClient.setQueryData(["events", "family-1"], [event("event-2", "person-2", "Bob appointment")]);

    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/calendar?member=person-2"]}>
          <SchedulePage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: "Mark done" }));
    await screen.findByRole("alert");
    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: "Mark done" }));
    await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));

    const key = (i: number) =>
      (state.resolveEvent.mock.calls[i] as [string, string, string, string, { idempotencyKey?: string }])[4]
        ?.idempotencyKey;
    expect(state.resolveEvent.mock.calls[0].slice(0, 3)).toEqual(["family-1", "event-2", "completed"]);
    expect(state.resolveEvent.mock.calls[0][3]).toBe(event("event-2", "person-2", "Bob appointment").scheduled_for);
    expect(key(0)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(key(1)).toBe(key(0));
  });

  it("theRowAndTheDetailViewShareAnUnconfirmedKey", async () => {
    // The row's "Mark done" loses its response; the person then opens the event (the dialog
    // gets the row's snapshot) and taps "Mark done" there. Both are the same resolve, so the
    // dialog must replay the row's key rather than mint its own and resolve the next day.
    state.resolveEvent.mockReset();
    state.toastError.mockReset();
    state.resolveEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "event-3" });
    const queryClient = new QueryClient({
      defaultOptions: { queries: { staleTime: Infinity, retry: false }, mutations: { retry: false } },
    });
    const ev = event("event-3", "person-2", "Bob appointment");
    queryClient.setQueryData(["members", "family-1"], members);
    queryClient.setQueryData(["events", "family-1"], [ev]);

    const page = render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/calendar?member=person-2"]}>
          <SchedulePage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: "Mark done" }));
    await screen.findByRole("alert");
    page.unmount();

    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <EventDetailBody familyId="family-1" event={ev} memberName="Bob" onDone={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: /mark done/i }));
    await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));

    const key = (i: number) =>
      (state.resolveEvent.mock.calls[i] as [string, string, string, string, { idempotencyKey?: string }])[4]
        ?.idempotencyKey;
    expect(key(0)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(key(1)).toBe(key(0));
  });
});


describe("SchedulePage account clock formatting", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "UTC" }, { locale: "en-US", timezone: "America/New_York" });
  });
  afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

  it.each([["08:05", "22 Jun 08:05", "Jun 22 8:05 AM"], [null, "22 Jun", "Jun 22"], ["bad-clock", "22 Jun Time unavailable", "Jun 22 Time unavailable"]])(
    "formats agenda clocks and updates a mounted row: %s", (clock, gb, us) => {
      const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
      queryClient.setQueryData(["members", "family-1"], members);
      queryClient.setQueryData(["events", "family-1"], [{ ...event("clock-event", "person-1", "Appointment"), scheduled_for: "2026-06-22", scheduled_time: clock }]);
      render(<QueryClientProvider client={queryClient}><MemoryRouter initialEntries={["/calendar?member=person-1"]}>
        <SchedulePage />
      </MemoryRouter></QueryClientProvider>);
      expect(screen.getByText((text, node) => node?.tagName === "P" && text.startsWith("Appointment · ") && text.includes(gb!))).toBeTruthy();
      act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }, { locale: "en-GB", timezone: "Asia/Kathmandu" }));
      expect(screen.getByText((text, node) => node?.tagName === "P" && text.startsWith("Appointment · ") && text.includes(us!))).toBeTruthy();
    },
  );
});

vi.mock("@/providers/AuthProvider", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/providers/AuthProvider")>(),
  useAuth: () => ({ user: { id: "u1" } }),
}));
