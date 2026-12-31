import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import axe from "axe-core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Member, Supplement } from "@/lib/types";
import { today } from "@/lib/utils";
import { AddReminderDialog } from "./AddReminderDialog";

const state = vi.hoisted(() => ({ createEvent: vi.fn(), listSupplements: vi.fn(), medications: true }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, createEvent: state.createEvent, listSupplements: state.listSupplements } };
});
vi.mock("@/lib/featureFlags", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/featureFlags")>(),
  useFeatureFlags: () => () => state.medications,
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "user-1" } }) }));
vi.mock("@/components/AddSupplementDialog", () => ({
  AddSupplementDialog: ({ supplement, memberId, kind }: { supplement?: Supplement; memberId: string; kind: string }) => (
    <p>{supplement ? `Schedule editor: ${supplement.name}` : `New ${kind}`} for {memberId}</p>
  ),
}));

const members = [
  { id: "person-1", display_name: "Alice", is_self: true },
  { id: "person-2", display_name: "Bob", is_self: false },
] as Member[];
const show = (defaultMemberId?: string) => {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AddReminderDialog familyId="family-1" members={members} defaultMemberId={defaultMemberId} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Add reminder" }));
};
const pick = (name: RegExp) => fireEvent.click(screen.getByRole("button", { name }));

describe("AddReminderDialog", () => {
  beforeEach(() => {
    state.medications = true;
    state.createEvent.mockReset().mockResolvedValue({});
    state.listSupplements.mockReset().mockResolvedValue([
      { id: "med-1", name: "Metformin", active: true, frequency: "daily", started_on: "2026-01-01" },
      { id: "med-2", name: "Old one", active: false, frequency: "daily", started_on: "2026-01-01" },
    ]);
  });
  afterEach(cleanup);

  it("offers every kind for the chosen person", async () => {
    show("person-2");
    expect((screen.getByLabelText("Person") as HTMLSelectElement).value).toBe("person-2");
    for (const name of [/^Medication/, /^Supplement/, /^Appointment/, /^Measurement/, /^Sleep/, /^Custom/]) {
      expect(screen.getByRole("button", { name })).toBeTruthy();
    }
    expect((await axe.run(screen.getByRole("dialog"), { rules: { "color-contrast": { enabled: false } } })).violations).toEqual([]);
  });

  it("hides the kinds whose page is off", () => {
    state.medications = false;
    show();
    for (const name of [/^Medication/, /^Supplement/, /^Sleep/]) expect(screen.queryByRole("button", { name })).toBeNull();
  });

  it("opens the tracked medication's own schedule and creates no event", async () => {
    show("person-2");
    pick(/^Medication/);
    expect(await screen.findByRole("button", { name: /^Metformin/ })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Old one/ })).toBeNull();
    pick(/^Metformin/);
    expect(screen.getByText("Schedule editor: Metformin for person-2")).toBeTruthy();
    expect(state.createEvent).not.toHaveBeenCalled();
  });

  it("opens the medication form when nothing is tracked yet", async () => {
    state.listSupplements.mockResolvedValue([]);
    show("person-2");
    pick(/^Medication/);
    expect(await screen.findByText("No medications yet.")).toBeTruthy();
    pick(/^Add medication/);
    expect(screen.getByText("New medication for person-2")).toBeTruthy();
  });

  it("opens a supplement's own schedule, or its form, and creates no event", async () => {
    state.listSupplements.mockResolvedValue([{ id: "sup-1", name: "Vitamin D", active: true, frequency: "daily", started_on: "2026-01-01" }]);
    show("person-2");
    pick(/^Supplement/);
    expect(await screen.findByRole("button", { name: /^Vitamin D/ })).toBeTruthy();
    expect(state.listSupplements).toHaveBeenCalledWith("family-1", { member_id: "person-2", kind: "supplement", include_inactive: true });
    pick(/^Add supplement/);
    expect(screen.getByText("New supplement for person-2")).toBeTruthy();
    expect(state.createEvent).not.toHaveBeenCalled();
  });

  it("has a sleep reminder ready to save: 22:00 every day", async () => {
    show("person-2");
    pick(/^Sleep/);
    expect(screen.queryByLabelText("Type")).toBeNull();
    pick(/^Add reminder/);
    await waitFor(() => expect(state.createEvent).toHaveBeenCalledWith("family-1", expect.objectContaining({
      member_id: "person-2", event_type: "sleep", title: "Log your sleep", scheduled_for: today(), scheduled_time: "22:00",
      recurrence_interval: 1, recurrence_unit: "day", reminder_days_before: 0,
    }), expect.anything()));
  });

  it("says when the medications could not be read", async () => {
    state.listSupplements.mockRejectedValue(new Error("down"));
    show();
    pick(/^Medication/);
    expect(await screen.findByText(/Couldn’t load medications/)).toBeTruthy();
    expect(screen.queryByText("No medications yet.")).toBeNull();
  });

  it("starts a custom reminder today, every day, marked as a reminder", async () => {
    show("person-2");
    pick(/^Custom/);
    expect(screen.queryByLabelText("Type")).toBeNull();
    expect(screen.queryByLabelText("Remind me")).toBeNull();
    expect(screen.getByRole("switch", { name: "Repeats" }).getAttribute("aria-checked")).toBe("true");
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Change the filter" } });
    pick(/^Add reminder/);
    await waitFor(() => expect(state.createEvent).toHaveBeenCalledWith("family-1", expect.objectContaining({
      member_id: "person-2", event_type: "other", is_reminder: true, title: "Change the filter",
      scheduled_for: today(), recurrence_interval: 1, recurrence_unit: "day", reminder_days_before: 0,
    }), expect.anything()));
  });

  it("starts a measurement every day, and an appointment as a one-off with notice", async () => {
    show();
    pick(/^Measurement/);
    pick(/^Add reminder/);
    await waitFor(() => expect(state.createEvent).toHaveBeenCalledWith("family-1", expect.objectContaining({
      event_type: "measurement", is_reminder: false, recurrence_interval: 1, recurrence_unit: "day", reminder_days_before: 0,
    }), expect.anything()));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    pick(/^Add reminder/);
    pick(/^Appointment/);
    expect(screen.getByLabelText("Remind me")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Dentist" } });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2027-01-20" } });
    pick(/^Schedule/);
    await waitFor(() => expect(state.createEvent).toHaveBeenLastCalledWith("family-1", expect.objectContaining({
      event_type: "appointment", is_reminder: false, recurrence_interval: null,
    }), expect.anything()));
  });
});
