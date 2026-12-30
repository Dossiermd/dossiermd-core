import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState, type ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CalendarEvent } from "@/lib/types";
import { ApiError } from "@/lib/api";
import { addDaysIso, today } from "@/lib/utils";
import { EventDetailBody, resolveEventKeyed } from "./EventDetail";
import { EventDetailDialog } from "./EventDetailDialog";
import moved from "../../../tests/fixtures/event_moved_v1.json";

// Resolving a LIVING reminder (a daily supplement or reading) logs the dose and
// rolls the same row forward. A retry after a lost response therefore resolved the NEXT
// occurrence — a phantom dose dated tomorrow — unless it carries the first attempt's key.

const state = vi.hoisted(() => ({
  resolveEvent: vi.fn(),
  createEvent: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: state.toastError } }));
vi.mock("@/lib/api", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  sessionEpoch: () => 0,
  LOCAL_PHI_CLEARED_EVENT: "dossiermd:local-phi-cleared",
  ApiError: class ApiError extends Error {
    constructor(public status: number, message: string, public detail?: unknown, public isApiResponse = false) { super(message); }
  },
  api: {
    resolveEvent: state.resolveEvent,
    createEvent: state.createEvent,
    deleteEvent: vi.fn(),
  },
}));
vi.mock("@/components/WriteGate", () => ({
  WriteGate: ({ children }: { children: ReactNode }) => children,
}));
// The edit form stands in as its save: a saved edit is what the detail view reacts to.
vi.mock("@/components/AddEventDialog", () => ({
  AddEventDialog: ({ onSaved }: { onSaved: () => void }) => (
    <button type="button" onClick={onSaved}>
      Save edit
    </button>
  ),
}));

const event = (over: Partial<CalendarEvent> = {}) =>
  ({
    id: "event-1",
    member_id: "person-1",
    event_type: "supplement",
    title: "Take vitamin D",
    scheduled_for: addDaysIso(today(), 1),
    scheduled_time: null,
    status: "scheduled",
    location: null,
    notes: null,
    reminder_days_before: 0,
    recurrence_interval: 1,
    recurrence_unit: "day",
    ...over,
  }) as CalendarEvent;

type Call = [string, string, string, string, { idempotencyKey?: string } | undefined];
const keyOf = (i: number) => (state.resolveEvent.mock.calls[i] as Call)[4]?.idempotencyKey;
const dayOf = (i: number) => (state.resolveEvent.mock.calls[i] as Call)[3];

function renderBody(ev: CalendarEvent, onDone = vi.fn()) {
  const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const ui = (e: CalendarEvent) => (
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <EventDetailBody familyId="family-1" event={e} memberName="Alice" onDone={onDone} />
      </MemoryRouter>
    </QueryClientProvider>
  );
  const view = render(ui(ev));
  return { ...view, rerenderWith: (e: CalendarEvent) => view.rerender(ui(e)) };
}

beforeEach(() => {
  window.dispatchEvent(new Event("dossiermd:local-phi-cleared"));
  state.resolveEvent.mockReset();
  state.createEvent.mockReset();
  state.toastError.mockReset();
});

it.each([
  ["scheduled", "Overdue"], ["completed", "Done"], ["cancelled", "Cancelled"], ["missed", "Missed"],
] as const)("dialog event badges reserve Close clearance (%s)", (status, label) => {
  const ev = event({ status, scheduled_for: addDaysIso(today(), -1) });
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    <EventDetailDialog familyId="family-1" event={ev} memberName="Alice" onOpenChange={() => {}} />
  </MemoryRouter></QueryClientProvider>);
  const header = screen.getByText(label).parentElement!.parentElement!;
  expect(header.querySelector("h2")?.textContent).toBe(ev.title);
  expect(screen.getByRole("button", { name: "Close" })).toBeDefined();
  expect(header.contains(screen.getByText(label))).toBe(true);
  // jsdom has no rectangles: the whole row, including badges, owns the clearance.
  expect(header.classList.contains("pr-[max(3rem,48px)]")).toBe(true);
  expect(header.classList.contains("flex-wrap")).toBe(true);
});

it("the routable event header keeps its full width without a dialog Close", () => {
  const ev = event();
  renderBody(ev);
  const header = screen.getByRole("heading", { name: ev.title }).parentElement!.parentElement!;
  expect(header.className).not.toContain("pr-[max(3rem,48px)]");
});

it("names the zone of a time that is not in the account's zone", () => {
  const { container } = renderBody(event({ scheduled_time: "09:00", timezone: "Asia/Tokyo" }));
  expect(container.textContent).toContain("Tokyo time");
});

describe("EventDetailBody resolve keys", () => {
  it("aResolveRetryReusesTheKey", async () => {
    state.resolveEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "event-1" });
    const onDone = vi.fn();
    renderBody(event(), onDone);

    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: /mark done/i }));
    await screen.findByRole("alert");
    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: /mark done/i }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());

    expect(state.resolveEvent).toHaveBeenCalledTimes(2);
    expect(keyOf(0)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keyOf(1)).toBe(keyOf(0));
  });

  // The key follows the EVENT until a resolve of it is confirmed — not the day the row happens to
  // show. The first attempt may have landed and rolled the row on to D+1; a refetch between the
  // lost response and the retry (SSE reconnect, refetch-on-reconnect) then shows D+1, and a key
  // derived from that day resolved the next occurrence after all (twin of Android
  // CalendarScreen.kt, one key per event detail, rotated only when a resolve lands).
  it("aRetryAfterARefetchMovedTheDayReusesTheKey", async () => {
    state.resolveEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "event-2" });
    const ev = event({ id: "event-2", scheduled_for: today() });
    const { rerenderWith } = renderBody(ev);

    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: /mark done/i }));
    await screen.findByRole("alert");
    rerenderWith({ ...ev, scheduled_for: addDaysIso(ev.scheduled_for, 1) });
    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: /mark done/i }));
    await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));

    expect(keyOf(0)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keyOf(1)).toBe(keyOf(0));
    // The retry still answers for the day the person tapped, not the day now on screen.
    expect([dayOf(0), dayOf(1)]).toEqual([ev.scheduled_for, ev.scheduled_for]);
  });

  it("anUnconfirmedAttemptLocksOtherOutcomesAndRetriesTheOriginal", async () => {
    // "Mark done" may have landed. Other outcomes stay locked while explicit Retry keeps
    // the completed status and key of that first attempt.
    state.resolveEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "event-3" });
    renderBody(event({ id: "event-3", recurrence_interval: null, recurrence_unit: null }));

    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: /mark done/i }));
    await screen.findByRole("alert");
    expect(screen.getByRole("button", { name: /^cancel$/i }).hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));

    expect(state.resolveEvent.mock.calls[1][2]).toBe("completed");
    expect(keyOf(1)).toBe(keyOf(0));
  });

  it("aNewKeyOnlyAfterAConfirmedResolve", async () => {
    state.resolveEvent.mockResolvedValue({ id: "event-4" });
    const ev = event({ id: "event-4", scheduled_for: today() });
    const { rerenderWith } = renderBody(ev);

    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: /mark done/i }));
    await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(1));
    // Once the row shows its next day, that occurrence is a new resolve.
    rerenderWith({ ...ev, scheduled_for: addDaysIso(ev.scheduled_for, 1) });
    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: /mark done/i }));
    await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));
    expect(keyOf(1)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keyOf(1)).not.toBe(keyOf(0));
    expect(dayOf(1)).toBe(addDaysIso(ev.scheduled_for, 1));
  });

  it("aRemountKeepsTheUnconfirmedKey", async () => {
    // Closing and reopening the detail view (or the row moving to another agenda section) must
    // not forget a key whose resolve may have landed.
    state.resolveEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "event-5" });
    const ev = event({ id: "event-5" });
    const first = renderBody(ev);
    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: /mark done/i }));
    await screen.findByRole("alert");
    first.unmount();

    renderBody(ev);
    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: /mark done/i }));
    await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));
    expect(keyOf(1)).toBe(keyOf(0));
  });

  it("aKeyDoesNotOutliveItsDay", async () => {
    // Keys live for the page session, not one detail view. A lost response the person never
    // retried must not swallow TOMORROW's "Mark done" as a replay — that would log nothing while
    // saying it had. A key is reused on a later day only for the occurrence it was made for.
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      vi.setSystemTime(new Date(2026, 8, 24, 12));
      state.resolveEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "event-6" });
      const ev = event({ id: "event-6", scheduled_for: today() });
      const first = renderBody(ev);
      fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: /mark done/i }));
      await screen.findByRole("alert");

      vi.setSystemTime(new Date(2026, 8, 25, 12));
      first.unmount();
      renderBody({ ...ev, scheduled_for: today() });
      fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? screen.getByRole("button", { name: /mark done/i }));
      await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));
      expect(keyOf(1)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
      expect(keyOf(1)).not.toBe(keyOf(0));
    } finally {
      vi.useRealTimers();
    }
  });

  // The key follows the OCCURRENCE, not the calendar day. A resolve at 23:55 whose response
  // was lost may already have logged D and rolled the row on; the retry after midnight, from the
  // same snapshot still showing D, must replay it rather than log a phantom D+1 (twin of Android
  // CalendarScreen.kt, one key for the life of the detail).
  const doneButton = () => screen.getByRole("button", { name: /mark done|attended/i });

  it("theSameOccurrenceKeepsItsKeyAcrossMidnight", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      vi.setSystemTime(new Date(2026, 8, 24, 23, 55));
      state.resolveEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "event-7" });
      const ev = event({ id: "event-7", scheduled_for: today() });
      const { rerenderWith } = renderBody(ev);
      fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? doneButton());
      await screen.findByRole("alert");

      vi.setSystemTime(new Date(2026, 8, 25, 0, 5));
      rerenderWith({ ...ev });
      fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? doneButton());
      await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));
      expect(keyOf(0)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
      expect(keyOf(1)).toBe(keyOf(0));
    } finally {
      vi.useRealTimers();
    }
  });

  it("theNextOccurrenceGetsAFreshKey", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      vi.setSystemTime(new Date(2026, 8, 24, 12));
      state.resolveEvent.mockResolvedValue({ id: "event-8" });
      const ev = event({ id: "event-8", scheduled_for: today() });
      const { rerenderWith } = renderBody(ev);
      fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? doneButton());
      await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(1));

      vi.setSystemTime(new Date(2026, 8, 25, 12));
      rerenderWith({ ...ev, scheduled_for: today() });
      fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? doneButton());
      await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));
      expect(keyOf(1)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
      expect(keyOf(1)).not.toBe(keyOf(0));
    } finally {
      vi.useRealTimers();
    }
  });

  it("anEventMovedBackToAResolvedDateIsResolvedAgain", async () => {
    // Another device can move the event back to a date this tab already resolved. Replaying the
    // confirmed resolve would log nothing and say it had; the server tells a repeat apart itself.
    state.resolveEvent.mockResolvedValue({ id: "event-10" });
    const ev = event({ id: "event-10", scheduled_for: today() });
    const { rerenderWith } = renderBody(ev);
    fireEvent.click(doneButton());
    await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(1));

    rerenderWith({ ...ev, scheduled_for: addDaysIso(ev.scheduled_for, 1) });
    rerenderWith({ ...ev });
    fireEvent.click(doneButton());
    await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));
    expect(keyOf(1)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keyOf(1)).not.toBe(keyOf(0));
    expect(dayOf(1)).toBe(ev.scheduled_for);
  });

  it("aRescheduleRetryReusesTheKey", async () => {
    state.createEvent.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "event-2" });
    renderBody(event({ event_type: "appointment" }));

    fireEvent.click(screen.getByRole("button", { name: /reschedule/i }));
    fireEvent.change(screen.getByLabelText("New date"), {
      target: { value: addDaysIso(today(), 5) },
    });
    // The panel's submit replaces the "Reschedule" opener, so there is exactly one again.
    const go = () => screen.getByRole("button", { name: /^reschedule$/i });
    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? go());
    await screen.findByRole("alert");
    fireEvent.click(screen.queryByRole("button", { name: "Retry" }) ?? go());
    await waitFor(() => expect(state.createEvent).toHaveBeenCalledTimes(2));

    const key = (i: number) =>
      (state.createEvent.mock.calls[i] as [string, unknown, { idempotencyKey?: string }])[2]
        ?.idempotencyKey;
    expect(key(0)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(key(1)).toBe(key(0));
  });
});

describe("EventDetailBody reschedule links", () => {
  it("books one occurrence with all the event links", async () => {
    state.createEvent.mockResolvedValue({ id: "new-event" });
    renderBody(event({
      event_type: "assessment",
      title: "Retake assessment",
      notes: "Bring notes",
      location: "Clinic",
      scheduled_time: "09:30",
      reminder_days_before: 3,
      record_id: "record-1",
      metric_type: "other",
      custom_metric: "Energy",
      questionnaire_key: "phq9",
      recurrence_weekdays: "0,2",
      recurrence_until: "2027-01-01",
      recurrence_count: 5,
    }));
    fireEvent.click(screen.getByRole("button", { name: /^reschedule$/i }));
    fireEvent.change(screen.getByLabelText("New date"), { target: { value: "2026-12-01" } });
    fireEvent.click(screen.getByRole("button", { name: /^reschedule$/i }));
    await waitFor(() => expect(state.createEvent).toHaveBeenCalled());
    expect(state.createEvent.mock.calls[0][1]).toEqual({
      member_id: "person-1",
      event_type: "assessment",
      title: "Retake assessment",
      notes: "Bring notes",
      location: "Clinic",
      scheduled_for: "2026-12-01",
      scheduled_time: "09:30",
      reminder_days_before: 3,
      record_id: "record-1",
      metric_type: "other",
      custom_metric: "Energy",
      questionnaire_key: "phq9",
    });
  });

  it("says when its reminder is off", () => {
    renderBody(event({ event_type: "appointment", supplement_id: null, reminder_days_before: 7, remind: false }));
    expect(screen.getByText("Off")).toBeTruthy();
    expect(screen.queryByText(/day\(s\) before/)).toBeNull();
  });

  it("leaves supplement dates to the regimen schedule", () => {
    renderBody(event({ scheduled_for: addDaysIso(today(), -1) }));
    expect(screen.queryByRole("button", { name: /reschedule/i })).toBeNull();
    expect(screen.queryByLabelText("New date")).toBeNull();
    expect(screen.queryByText(/Reschedule below/)).toBeNull();
  });

  it("hides reschedule for a regimen reminder whose type was edited", () => {
    renderBody(event({ event_type: "medication", supplement_id: "regimen-1" }));
    expect(screen.queryByRole("button", { name: /reschedule/i })).toBeNull();
    expect(screen.queryByLabelText("New date")).toBeNull();
  });

  it.each([
    { exclude_from_processing: true },
    { document_id: "document-1" },
    { treatment_cycle_id: "treatment-1" },
  ])("hides reschedule for a linked event whose type was edited: %j", (link) => {
    renderBody(event({ event_type: "medication", ...link }));
    expect(screen.queryByRole("button", { name: /reschedule/i })).toBeNull();
    expect(screen.queryByLabelText("New date")).toBeNull();
  });

  it.each([
    { exclude_from_processing: true },
    { document_id: "document-1" },
    { treatment_cycle_id: "treatment-1" },
  ])("hides an already-open date panel for a linked event: %j", (link) => {
    const ev = event({ event_type: "appointment" });
    const { rerenderWith } = renderBody(ev);
    fireEvent.click(screen.getByRole("button", { name: /^reschedule$/i }));
    expect(screen.getByLabelText("New date")).toBeTruthy();
    rerenderWith({ ...ev, ...link });
    expect(screen.queryByRole("button", { name: /reschedule/i })).toBeNull();
    expect(screen.queryByLabelText("New date")).toBeNull();
    expect(state.createEvent).not.toHaveBeenCalled();
  });

  it("hides an already-open date panel when the event has a regimen link", () => {
    const ev = event({ event_type: "medication" });
    const { rerenderWith } = renderBody(ev);
    fireEvent.click(screen.getByRole("button", { name: /^reschedule$/i }));
    expect(screen.getByLabelText("New date")).toBeTruthy();
    rerenderWith({ ...ev, supplement_id: "regimen-1" });
    expect(screen.queryByRole("button", { name: /reschedule/i })).toBeNull();
    expect(screen.queryByLabelText("New date")).toBeNull();
    expect(state.createEvent).not.toHaveBeenCalled();
  });

  it("shows the server's closed-questionnaire refusal and keeps the detail open", async () => {
    const message = "This questionnaire isn't available for new assessments.";
    state.createEvent.mockRejectedValue(new ApiError(422, message, undefined, true));
    const onDone = vi.fn();
    renderBody(event({ event_type: "assessment", questionnaire_key: "ad8" }), onDone);
    fireEvent.click(screen.getByRole("button", { name: /^reschedule$/i }));
    fireEvent.change(screen.getByLabelText("New date"), { target: { value: "2026-12-01" } });
    fireEvent.click(screen.getByRole("button", { name: /^reschedule$/i }));
    expect((await screen.findByRole("alert")).textContent).toContain(message);
    expect(onDone).not.toHaveBeenCalled();
    expect((screen.getByLabelText("New date") as HTMLInputElement).value).toBe("2026-12-01");
  });
});

import { act } from "@testing-library/react";
import { setUserFormatPreferences, clearUserFormatPreferences } from "@/lib/utils";
it("updates mounted event date and clock from a confirmed profile event", () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
  setUserFormatPreferences({ country: "GB", timezone: "UTC" }, { locale: "en-US", timezone: "America/New_York" });
  try {
    renderBody(event({ scheduled_for: "2026-06-22", scheduled_time: "08:05" }));
    expect(screen.getByText("22/06/2026 · 08:05")).toBeTruthy();
    act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }, { locale: "en-GB", timezone: "Asia/Kathmandu" }));
    expect(screen.getByText("06/22/2026 · 8:05 AM")).toBeTruthy();
  } finally { act(clearUserFormatPreferences); vi.useRealTimers(); }
});


it.each([[null, "22/06/2026"], ["not-a-clock", "22/06/2026 · Time unavailable"]])(
  "omits absent detail clocks and labels malformed clocks: %s", (clock, expected) => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "UTC" });
    try {
      renderBody(event({ scheduled_for: "2026-06-22", scheduled_time: clock }));
      expect(screen.getByText(expected!)).toBeTruthy();
    } finally { act(clearUserFormatPreferences); vi.useRealTimers(); }
  },
);

vi.mock("@/providers/AuthProvider", async importOriginal => ({
  ...await importOriginal<typeof import("@/providers/AuthProvider")>(),
  useAuth: () => ({ user: { id: "u1" } }),
}));

it("retains an unknown reschedule when its detail dialog is hidden and reopened", async () => {
  const ev = event({ id: "hidden-reschedule", event_type: "appointment", recurrence_interval: null, recurrence_unit: null });
  state.createEvent.mockRejectedValueOnce(new Error("lost")).mockResolvedValue({ ...ev, id: "new-event" });
  function Host() {
    const [selected, setSelected] = useState<CalendarEvent | null>(ev);
    return <><button onClick={() => setSelected(ev)}>Open details</button>
      <EventDetailDialog familyId="family-1" event={selected} memberName="Alice" onOpenChange={(open) => !open && setSelected(null)} />
    </>;
  }
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><Host /></MemoryRouter></QueryClientProvider>);
  fireEvent.click(screen.getByRole("button", { name: /^reschedule$/i }));
  fireEvent.change(screen.getByLabelText("New date"), { target: { value: "2026-12-01" } });
  fireEvent.click(screen.getByRole("button", { name: /^reschedule$/i }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
  fireEvent.click(screen.getByRole("button", { name: "Open details" }));
  expect((screen.getByLabelText("New date") as HTMLInputElement).value).toBe("2026-12-01");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(state.createEvent).toHaveBeenCalledTimes(2));
  expect(state.createEvent.mock.calls[1]).toEqual(state.createEvent.mock.calls[0]);
});


it("refuses a different outcome from another launcher instead of silently recording the old status", async () => {
  state.resolveEvent.mockRejectedValueOnce(new Error("lost"));
  const ev = event({ id: "conflicting-status", scheduled_for: addDaysIso(today(), -1) });
  await expect(resolveEventKeyed("family-1", ev, "completed", "old-key-123")).rejects.toThrow("lost");
  renderBody(ev);
  fireEvent.click(screen.getByRole("button", { name: "Missed" }));
  await screen.findByRole("alert");
  expect(state.resolveEvent).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
});

it("sends the new outcome under the same key after a refusal that stored nothing", async () => {
  state.resolveEvent.mockRejectedValueOnce(new ApiError(428, "Unlock first", { code: "vault_locked" }, true));
  const ev = event({ id: "refused-then-changed", scheduled_for: addDaysIso(today(), -1) });
  renderBody(ev);
  fireEvent.click(screen.getByRole("button", { name: /attended/i }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Missed" }));
  await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));
  expect(state.resolveEvent.mock.calls.map((call) => call[2])).toEqual(["completed", "missed"]);
  expect(keyOf(1)).toBe(keyOf(0));
});

it("sends the new outcome after two refusals that stored nothing", async () => {
  state.resolveEvent.mockRejectedValueOnce(new ApiError(429, "Slow down", undefined, true))
    .mockRejectedValueOnce(new ApiError(428, "Unlock first", { code: "vault_locked" }, true));
  renderBody(event({ id: "refused-twice", scheduled_for: addDaysIso(today(), -1) }));
  fireEvent.click(screen.getByRole("button", { name: /attended/i }));
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.getByRole("button", { name: "Missed" }).matches(":disabled")).toBe(false));
  fireEvent.click(screen.getByRole("button", { name: "Missed" }));
  await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(3));
  expect(state.resolveEvent.mock.calls.map((call) => call[2])).toEqual(["completed", "completed", "missed"]);
});

it("lets the reopened event take another outcome after a refusal", async () => {
  state.resolveEvent.mockRejectedValueOnce(new ApiError(429, "Slow down", undefined, true)).mockResolvedValue(event());
  const ev = event({ id: "refused-then-reopened", scheduled_for: addDaysIso(today(), -1) });
  await expect(resolveEventKeyed("family-1", ev, "completed", "old-key-123")).rejects.toThrow("Slow down");
  await resolveEventKeyed("family-1", ev, "missed", "other-key-123");
  expect(state.resolveEvent.mock.calls.map((call) => call[2])).toEqual(["completed", "missed"]);
});

it("keeps the first outcome while another send of it is still under way", async () => {
  let lose!: (reason: Error) => void;
  state.resolveEvent.mockReturnValueOnce(new Promise((_, reject) => { lose = reject; }))
    .mockRejectedValueOnce(new ApiError(429, "Slow down", undefined, true));
  const ev = event({ id: "refused-beside-a-send", scheduled_for: addDaysIso(today(), -1) });
  const first = resolveEventKeyed("family-1", ev, "completed", "old-key-123");
  await expect(resolveEventKeyed("family-1", ev, "completed")).rejects.toThrow("Slow down");
  lose(new Error("lost"));
  await expect(first).rejects.toThrow("lost");
  await expect(resolveEventKeyed("family-1", ev, "missed")).rejects.toMatchObject({ status: 409 });
  expect(state.resolveEvent).toHaveBeenCalledTimes(2);
});

it("keeps the first outcome when a refusal follows a lost answer", async () => {
  const refusal = new ApiError(428, "Unlock first", { code: "vault_locked" }, true);
  state.resolveEvent.mockRejectedValueOnce(new Error("lost")).mockRejectedValueOnce(refusal).mockResolvedValue(event());
  const ev = event({ id: "lost-then-refused" });
  await expect(resolveEventKeyed("family-1", ev, "completed", "old-key-123")).rejects.toThrow("lost");
  await expect(resolveEventKeyed("family-1", ev, "completed", "old-key-123")).rejects.toBe(refusal);
  await expect(resolveEventKeyed("family-1", ev, "missed", "other-key-123")).rejects.toMatchObject({ status: 409 });
  expect(state.resolveEvent).toHaveBeenCalledTimes(2);
});

it("deletes an expired pending resolve so a reviewed new attempt can proceed", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  try {
    vi.setSystemTime(new Date(2026, 8, 24, 12));
    const ev = event({ id: "expired-resolve" });
    state.resolveEvent.mockRejectedValueOnce(new Error("lost")).mockResolvedValue(ev);
    await expect(resolveEventKeyed("family-1", ev, "completed", "old-key-123")).rejects.toThrow("lost");
    vi.setSystemTime(new Date(2026, 8, 30, 12));
    await expect(resolveEventKeyed("family-1", ev, "completed", "old-key-123")).rejects.toMatchObject({ status: 409 });
    await resolveEventKeyed("family-1", ev, "completed", "reviewed-new-key");
    expect(state.resolveEvent).toHaveBeenCalledTimes(2);
    expect(keyOf(1)).toBe("reviewed-new-key");
  } finally { vi.useRealTimers(); }
});

const movedRefusal = () => new ApiError(moved.status, "moved", moved.detail, true);

it("says a moved event was not saved and reads it again without a duplicate warning", async () => {
  state.resolveEvent.mockRejectedValueOnce(movedRefusal());
  const onOpenChange = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    <EventDetailDialog familyId="family-1" event={event({ id: "moved-event" })} memberName="Alice" onOpenChange={onOpenChange} />
  </MemoryRouter></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /mark done/i }));
  expect((await screen.findByRole("alert")).textContent).toBe(moved.detail.message);
  expect(screen.queryByText(/saved history/i)).toBeNull();
  expect(screen.queryByRole("button", { name: "Start a new entry" })).toBeNull();
  expect(onOpenChange).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: moved.action }));
  await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  expect(screen.queryByText("Start a new entry?")).toBeNull();
  expect(state.resolveEvent).toHaveBeenCalledTimes(1);
});

it("closes a dialog that holds a moved event without asking to leave", async () => {
  state.resolveEvent.mockRejectedValueOnce(movedRefusal());
  const onOpenChange = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    <EventDetailDialog familyId="family-1" event={event({ id: "moved-close" })} memberName="Alice" onOpenChange={onOpenChange} />
  </MemoryRouter></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /mark done/i }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
});

it("lets another answer through once a lost attempt turns out to have met a moved event", async () => {
  state.resolveEvent.mockRejectedValueOnce(new Error("lost")).mockRejectedValueOnce(movedRefusal()).mockResolvedValue(event());
  const ev = event({ id: "lost-then-moved" });
  await expect(resolveEventKeyed("family-1", ev, "completed", "old-key-123")).rejects.toThrow("lost");
  await expect(resolveEventKeyed("family-1", ev, "completed", "old-key-123")).rejects.toMatchObject({ detail: moved.detail });
  await resolveEventKeyed("family-1", ev, "missed", "new-key-123");
  expect(keyOf(2)).toBe("new-key-123");
});

it("closes a dialog that holds a spent attempt once the person has reviewed it", async () => {
  state.resolveEvent.mockRejectedValueOnce(new ApiError(409, "spent", undefined, true));
  const onOpenChange = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>
    <EventDetailDialog familyId="family-1" event={event({ id: "spent-event" })} memberName="Alice" onOpenChange={onOpenChange} />
  </MemoryRouter></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: /mark done/i }));
  fireEvent.click(await screen.findByRole("button", { name: "Start a new entry" }));
  expect(onOpenChange).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
  await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  expect(state.resolveEvent).toHaveBeenCalledTimes(1);
});

it("requires review before starting a new resolve and sends only after a fresh action", async () => {
  state.resolveEvent.mockRejectedValueOnce(new ApiError(409, "spent", undefined, true)).mockResolvedValue({ id: "reviewed-event" });
  renderBody(event({ id: "reviewed-event" }));
  fireEvent.click(screen.getByRole("button", { name: /mark done/i }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
  fireEvent.click(screen.getByRole("button", { name: "Start new entry" }));
  expect(state.resolveEvent).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: /mark done/i }));
  await waitFor(() => expect(state.resolveEvent).toHaveBeenCalledTimes(2));
  expect(keyOf(1)).not.toBe(keyOf(0));
});
