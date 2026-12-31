import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import axe from "axe-core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SchedulePage } from "@/pages/SchedulePage";
import { AuthContext } from "@/providers/AuthProvider";
import type { CalendarEvent, Member, Supplement } from "@/lib/types";
import { addDaysIso, today } from "@/lib/utils";

/** Each reminder is turned on and off in the Reminders list, and the page says "none" only when
 *  that is true. TWIN: Android ReminderSwitchTest.kt ↔ iOS ReminderSwitchTests.swift. */
const state = vi.hoisted(() => ({
  canEdit: true, toastError: vi.fn(),
  listEvents: vi.fn(), listSupplements: vi.fn(), listTreatmentCycles: vi.fn(),
  updateEvent: vi.fn(), updateSupplement: vi.fn(), armTreatmentReminders: vi.fn(), disarmTreatmentReminders: vi.fn(),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: state.toastError } }));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  const { canEdit: _canEdit, toastError: _toastError, ...calls } = state;
  return { ...actual, api: { ...actual.api, ...calls, listMembers: async () => members } };
});
vi.mock("@/lib/featureFlags", async (importOriginal) => {
  const { openReadGate } = await import("@/test/openReadGate");
  const gate = openReadGate("family-1");
  return { ...await importOriginal<typeof import("@/lib/featureFlags")>(), useFeatureFlags: () => () => true, useFeatureReadGate: () => gate };
});
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "family-1" } }) }));
vi.mock("@/providers/AuthProvider", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/providers/AuthProvider")>(), useAuth: () => ({ user: { id: "user-1" } }),
}));
vi.mock("@/lib/roles", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/roles")>(), useUnitRole: () => ({ canEdit: state.canEdit }),
}));
vi.mock("@/components/UnitSwitcher", () => ({ UnitSwitcher: () => null }));
vi.mock("@/components/AddReminderDialog", () => ({ AddReminderDialog: () => null }));

const members = [{ id: "person-1", display_name: "Alice", is_self: true }] as Member[];
const sleep = (remind: boolean) => ({
  id: "e1", member_id: "person-1", event_type: "sleep", is_reminder: true, remind, title: "Log your sleep", status: "scheduled",
  scheduled_for: addDaysIso(today(), 1), scheduled_time: "22:00", recurrence_interval: 1, recurrence_unit: "day", location: null,
}) as CalendarEvent;
const dose = (remind: boolean, extra: Partial<Supplement> = {}) => ({
  id: "s1", member_id: "person-1", kind: "medication", name: "Verapamil", frequency: "daily", active: true, started_on: "2026-01-01",
  reminder_times: remind ? ["08:00"] : [],
  schedule: { pattern: "daily", every: 1, weekdays: [], month_day: null, cycle_on: null, cycle_off: null, anchor_date: null, tz: "UTC", remind, slots: [{ label: "morning", time: null }] },
  ...extra,
}) as unknown as Supplement;
const course = (armed: boolean, status = "active") => ({
  id: "t1", member_id: "person-1", started_on: "2026-01-01", cycle_length_days: 21, status, regimen: "Infusion course", reminders_event_id: armed ? "e9" : null,
});
const show = () => render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter><SchedulePage variant="reminders" /></MemoryRouter>
  </QueryClientProvider>,
);
const switchFor = (name: string) => screen.findByRole("switch", { name: `Remind about ${name}` });
const settles = (name: string, on: boolean) => waitFor(async () => {
  const control = await switchFor(name) as HTMLButtonElement;
  expect(control.getAttribute("aria-checked")).toBe(String(on));
  expect(control.disabled).toBe(false);
});

describe("ReminderSchedules", () => {
  beforeEach(() => {
    state.canEdit = true;
    for (const mock of [state.listEvents, state.listSupplements, state.listTreatmentCycles]) mock.mockReset().mockResolvedValue([]);
    for (const mock of [state.updateEvent, state.updateSupplement, state.armTreatmentReminders, state.disarmTreatmentReminders, state.toastError]) mock.mockReset().mockResolvedValue({});
  });
  afterEach(cleanup);

  it("turns an event's reminder off in the list, and it is no longer upcoming", async () => {
    state.listEvents.mockResolvedValue([sleep(true)]);
    show();
    await settles("Log your sleep", true);
    expect(state.listEvents).toHaveBeenCalledWith("family-1", { include_off: true });
    expect((await axe.run(document.body, { rules: { "color-contrast": { enabled: false }, region: { enabled: false } } })).violations).toEqual([]);
    state.listEvents.mockResolvedValue([sleep(false)]);
    fireEvent.click(await switchFor("Log your sleep"));
    await waitFor(() => expect(state.updateEvent).toHaveBeenCalledWith("family-1", "e1", { remind: false }));
    await settles("Log your sleep", false);
    fireEvent.click(screen.getByRole("button", { name: "Upcoming and past reminders" }));
    expect(screen.getByText("No upcoming or past reminders.")).toBeTruthy();
  });

  it("turns a dose's reminder on at its own time", async () => {
    state.listSupplements.mockResolvedValue([dose(false)]);
    show();
    await settles("Verapamil", false);
    state.listSupplements.mockResolvedValue([dose(true)]);
    fireEvent.click(await switchFor("Verapamil"));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledWith("family-1", "s1", {
      schedule: expect.objectContaining({ remind: true, slots: [expect.objectContaining({ label: "morning", time: "08:00" })] }),
    }));
    await settles("Verapamil", true);
  });

  it("arms and disarms a treatment", async () => {
    state.listTreatmentCycles.mockResolvedValue([course(false)]);
    show();
    await settles("Infusion course", false);
    state.listTreatmentCycles.mockResolvedValue([course(true)]);
    fireEvent.click(await switchFor("Infusion course"));
    await settles("Infusion course", true);
    expect(state.armTreatmentReminders).toHaveBeenCalledWith("family-1", "t1");
    fireEvent.click(await switchFor("Infusion course"));
    await waitFor(() => expect(state.disarmTreatmentReminders).toHaveBeenCalledWith("family-1", "t1"));
  });

  it("offers no switch for a course the server can't remind about", async () => {
    state.listTreatmentCycles.mockResolvedValue([
      course(false, "paused"),
      { ...course(false), id: "t2", regimen: "Past course", started_on: "2020-01-01", cycles_planned: 2 },
    ]);
    show();
    expect(await screen.findByText("Paused")).toBeTruthy();
    expect(screen.getByText("No upcoming day")).toBeTruthy();
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it("goes back and says why when it is refused", async () => {
    state.listEvents.mockResolvedValue([sleep(false)]);
    state.updateEvent.mockRejectedValue(new Error("This questionnaire is no longer offered."));
    show();
    fireEvent.click(await switchFor("Log your sleep"));
    await waitFor(() => expect(state.toastError).toHaveBeenCalledWith("Log your sleep: This questionnaire is no longer offered."));
    await settles("Log your sleep", false);
  });

  it("has no switch where a reminder can't be changed, or for a viewer", async () => {
    state.listSupplements.mockResolvedValue([dose(false, { frequency: "as_needed", schedule: undefined })]);
    state.listTreatmentCycles.mockResolvedValue([course(false, "completed")]);
    show();
    expect(await screen.findByText("As needed")).toBeTruthy();
    expect(await screen.findByText("Finished")).toBeTruthy();
    expect(screen.queryByRole("switch")).toBeNull();
    cleanup();
    state.canEdit = false;
    state.listEvents.mockResolvedValue([sleep(false)]);
    show();
    expect(await screen.findByText("Off")).toBeTruthy();
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it("still lists the doses that aren't private when the person's own private ones can't be read", async () => {
    state.listSupplements.mockImplementation(async (_family: string, ...rest: unknown[]) => {
      if (rest.length > 0) throw new Error("down");
      return [dose(true)];
    });
    // Signed in, so the person's own rows are read too.
    render(
      <AuthContext.Provider value={{ user: { id: "user-1" }, loading: false } as never}>
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <MemoryRouter><SchedulePage variant="reminders" /></MemoryRouter>
        </QueryClientProvider>
      </AuthContext.Provider>,
    );
    expect(await screen.findByText("Couldn't load private reminder details.")).toBeTruthy();
    await settles("Verapamil", true);
  });

  it("says there are none only when every list was read", async () => {
    state.listTreatmentCycles.mockRejectedValue(new Error("down"));
    show();
    expect(await screen.findByText(/Treatment reminders couldn’t be loaded/)).toBeTruthy();
    expect(screen.queryByText("No reminders set up")).toBeNull();
    state.listTreatmentCycles.mockResolvedValue([]);
    fireEvent.click(screen.getByRole("button", { name: /try again|retry/i }));
    expect(await screen.findByText("No reminders set up")).toBeTruthy();
  });

  it("doesn't say there are none when the events can't be read", async () => {
    state.listEvents.mockRejectedValue(new Error("down"));
    show();
    expect(await screen.findByText("Couldn’t load your reminders")).toBeTruthy();
    expect(screen.queryByText("No reminders set up")).toBeNull();
  });
});
