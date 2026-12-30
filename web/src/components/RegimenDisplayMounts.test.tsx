import { notifyManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, SESSION_ENDED_EVENT } from "@/lib/api";
import { setUserTimeZone } from "@/lib/utils";
import { applyFamilyEvent, resyncAll } from "@/lib/realtime";
import { demoMe, demoMembers, demoSupplements, demoUnit } from "../../.storybook/withApp";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { SchedulePage } from "@/pages/SchedulePage";
import { CalendarWidget } from "./CalendarWidget";
import { EventDetailBody } from "./EventDetail";
import { EventDetailDialog } from "./EventDetailDialog";
import { SupplementReminderDialog } from "./SupplementReminderDialog";
import type { CalendarEvent } from "@/lib/types";

vi.mock("@/components/UnitSwitcher", () => ({ UnitSwitcher: () => null }));
vi.mock("@/lib/featureFlags", () => ({ useFeatureFlags: () => () => true, useOptionalOperatorFlag: () => () => true }));
const self = demoMembers[0];
const item = { ...demoSupplements[0], id: "s05-private", member_id: self.id, name: "Zinnia private name", dose: 7.5, dose_unit: "mg", kind: "medication", active: false, exclude_from_processing: true };
const event = Object.freeze({ id: "s05-event", member_id: self.id, supplement_id: item.id, title: "Medication reminder", event_type: "supplement", status: "scheduled", scheduled_for: "2026-09-07", scheduled_time: "08:00:00", recurrence_unit: "day", recurrence_interval: 1, reminder_days_before: 0 } as CalendarEvent);
const mounts: [string, () => ReactNode][] = [
  ["reminders", () => <SchedulePage variant="reminders" />],
  ["calendar", () => <SchedulePage variant="calendar" />],
  ["month", () => <CalendarWidget familyId={demoUnit.id} />],
  ["detail", () => <EventDetailBody familyId={demoUnit.id} event={event} memberName="Maya" onDone={() => {}} />],
  ["detail dialog", () => <EventDetailDialog familyId={demoUnit.id} event={event} memberName="Maya" onOpenChange={() => {}} />],
];
function mount(child: ReactNode, roster = demoMembers, role: "owner" | "admin" | "viewer" = "owner") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(["members", demoUnit.id], roster);
  const ui = (user = demoMe, unit = demoUnit) => <QueryClientProvider client={qc}><MemoryRouter>
    <AuthContext.Provider value={{ user, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} }}>
      <UnitContext.Provider value={{ units: [unit], activeUnit: { ...unit, role }, setActiveUnitId: () => {} }}>{child}</UnitContext.Provider>
    </AuthContext.Provider>
  </MemoryRouter></QueryClientProvider>;
  const rendered = render(ui());
  return { ...rendered, qc, changeFamily: () => rendered.rerender(ui(demoMe, { ...demoUnit, id: "another-family" })), changeUser: () => rendered.rerender(ui({ ...demoMe, id: "another-user" })) };
}
beforeEach(() => {
  // Flush query-observer updates inside awaited act calls, including refreshes while denied.
  notifyManager.setScheduler(queueMicrotask);
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-09-07T07:00:00Z")); setUserTimeZone("Europe/London");
  vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise(() => {}));
  vi.spyOn(api, "listMembers").mockResolvedValue(demoMembers);
  vi.spyOn(api, "listEvents").mockResolvedValue([event]);
  vi.spyOn(api, "listTreatmentCycles").mockResolvedValue([]);
  vi.spyOn(api, "listSupplements").mockResolvedValue([item]);
  vi.spyOn(api, "unitUsage").mockResolvedValue({ hide_past_reminders: false } as Awaited<ReturnType<typeof api.unitUsage>>);
  vi.spyOn(api, "logSupplement"); vi.spyOn(api, "updateSupplement"); vi.spyOn(api, "resolveEvent");
});
afterEach(() => { cleanup(); notifyManager.setScheduler(callback => setTimeout(callback, 0)); vi.restoreAllMocks(); vi.useRealTimers(); });
describe.each(mounts)("private reminder live mount: %s", (name, view) => {
  it("names the exact stopped self item at render time without changing the event", async () => {
    mount(view());
    await waitFor(() => expect(document.body.innerHTML).toContain("Take Zinnia private name"));
    if (name === "month") {
      fireEvent.click(document.querySelector('[data-date="2026-09-07"]')!);
    }
    expect((await screen.findAllByText("Kept private")).length).toBeGreaterThan(0);
    expect(event.title).toBe("Medication reminder");
    expect(api.logSupplement).not.toHaveBeenCalled(); expect(api.updateSupplement).not.toHaveBeenCalled(); expect(api.resolveEvent).not.toHaveBeenCalled();
  });
  it.each([401, 403])("routes the current JSON %s to denied UI and withholds protected content", async status => {
    vi.mocked(api.listSupplements).mockRejectedValue(new ApiError(status, "refused", undefined, true));
    mount(view());
    await waitFor(() => expect(screen.getAllByRole("alert").some(n => /access|permission/i.test(n.textContent ?? ""))).toBe(true));
    expect(document.body.innerHTML).not.toContain("Zinnia private name");
  });
  it.each([401, 403])("retires successful enrichment when a roster refetch returns JSON %s", async status => {
    const { qc } = mount(view());
    await waitFor(() => expect(document.body.innerHTML).toContain("Take Zinnia private name"));
    vi.mocked(api.listMembers).mockRejectedValue(new ApiError(status, "refused", undefined, true));
    await act(async () => { await qc.invalidateQueries({ queryKey: ["members", demoUnit.id] }); });
    await waitFor(() => expect(screen.getAllByRole("alert").some(n => /access|permission/i.test(n.textContent ?? ""))).toBe(true));
    expect(document.body.innerHTML).not.toContain("Zinnia private name");
    expect(document.body.innerHTML).not.toContain("Medication reminder");
    // TanStack intentionally retains the last successful data on a failed refetch.
    const roster = qc.getQueryCache().findAll({ queryKey: ["members", demoUnit.id, "regimen-display"] })[0];
    expect(roster.state.data).toEqual(demoMembers);
    expect(vi.mocked(api.listSupplements).mock.calls[0][2]?.aborted).toBe(true);
    vi.mocked(api.listMembers).mockResolvedValue(demoMembers);
    fireEvent.click(screen.getByRole("button", { name: /try again|retry/i }));
    await waitFor(() => expect(document.body.innerHTML).toContain("Take Zinnia private name"));
  });
  it("keeps a failed read neutral and retries", async () => {
    vi.mocked(api.listSupplements).mockRejectedValueOnce(new Error("offline"));
    mount(view());
    await screen.findByRole("alert");
    expect(document.body.innerHTML).not.toContain("Zinnia private name");
    fireEvent.click(screen.getByRole("button", { name: /try again|retry/i }));
    await waitFor(() => expect(document.body.innerHTML).toContain("Take Zinnia private name"));
  });
  it.each([401, 403])("keeps JSON %s denial sticky through background refresh until Retry", async status => {
    vi.mocked(api.listSupplements).mockRejectedValue(new ApiError(status, "refused", undefined, true));
    const { qc } = mount(view());
    await screen.findByText("Access to this record was rejected.");
    const calls = vi.mocked(api.listSupplements).mock.calls.length;
    vi.mocked(api.listSupplements).mockResolvedValue([item]);
    await act(async () => { applyFamilyEvent(qc, demoUnit.id, "supplements"); });
    await act(async () => { await resyncAll(qc); });
    await act(async () => { await qc.invalidateQueries({ queryKey: ["supplements", demoUnit.id, self.id] }); });
    expect(screen.getByText("Access to this record was rejected.")).toBeTruthy();
    expect(document.body.innerHTML).not.toMatch(/Zinnia private name|Medication reminder/);
    expect(api.listSupplements).toHaveBeenCalledTimes(calls);
    fireEvent.click(screen.getByRole("button", { name: /try again|retry/i }));
    await waitFor(() => expect(document.body.innerHTML).toContain("Take Zinnia private name"));
  });
  it.each([new Error("offline"), new ApiError(503, "unavailable", undefined, true)])("offers Retry after a transient initial roster failure: %s", async error => {
    vi.mocked(api.listMembers).mockRejectedValue(error);
    mount(view());
    expect((await screen.findAllByText("Couldn't load private reminder details.")).length).toBeGreaterThan(0);
    expect(document.body.innerHTML).not.toContain("Zinnia private name");
    // No person's own read without a known person; the Reminders list still reads everyone's doses.
    expect(vi.mocked(api.listSupplements).mock.calls.filter(([, options]) => options?.member_id)).toEqual([]);
    vi.mocked(api.listMembers).mockResolvedValue(demoMembers);
    fireEvent.click(screen.getByRole("button", { name: /try again|retry/i }));
    await waitFor(() => expect(document.body.innerHTML).toContain("Take Zinnia private name"));
  });
  it("refreshes mounted names on regimen changes and removes deleted names without caching them", async () => {
    const { qc } = mount(view());
    await waitFor(() => expect(document.body.innerHTML).toContain("Take Zinnia private name"));
    // The Reminders list reads its doses right after.
    if (name === "reminders") await waitFor(() => expect(api.listSupplements).toHaveBeenCalledTimes(2));
    const calls = vi.mocked(api.listSupplements).mock.calls.length;
    await act(async () => { applyFamilyEvent(qc, "another-family", "supplements"); });
    expect(api.listSupplements).toHaveBeenCalledTimes(calls);
    vi.mocked(api.listSupplements).mockResolvedValue([{ ...item, name: "Updated private name" }]);
    await act(async () => { applyFamilyEvent(qc, demoUnit.id, "supplements"); });
    await waitFor(() => expect(document.body.innerHTML).toContain("Take Updated private name"));
    expect(document.body.innerHTML).not.toContain("Zinnia private name");
    expect(JSON.stringify(qc.getQueryCache().getAll().map(q => q.state.data))).not.toMatch(/Zinnia private name|Updated private name/);
    expect(JSON.stringify(localStorage)).not.toContain("Updated private name");
    expect(JSON.stringify(sessionStorage)).not.toContain("Updated private name");
    vi.mocked(api.listSupplements).mockResolvedValue([{ ...item, name: "Person-scoped update" }]);
    await act(async () => { await qc.invalidateQueries({ queryKey: ["supplements", demoUnit.id, self.id] }); });
    await waitFor(() => expect(document.body.innerHTML).toContain("Take Person-scoped update"));
    vi.mocked(api.listSupplements).mockResolvedValue([]);
    // Local writes invalidate this same prefix; reconnect resync must reach it as well.
    await act(async () => { await qc.invalidateQueries({ queryKey: ["supplements", demoUnit.id] }); });
    await waitFor(() => expect(document.body.innerHTML).not.toContain("Person-scoped update"));
    vi.mocked(api.listSupplements).mockResolvedValue([item]);
    await act(async () => { await resyncAll(qc); });
    await waitFor(() => expect(document.body.innerHTML).toContain("Take Zinnia private name"));
    expect(event.title).toBe("Medication reminder");
    expect(api.logSupplement).not.toHaveBeenCalled(); expect(api.updateSupplement).not.toHaveBeenCalled();
  });
  it("retires an account's pending answer before a new self association is known", async () => {
    let finish!: (rows: typeof item[]) => void;
    vi.mocked(api.listSupplements).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    const mounted = mount(view());
    await waitFor(() => expect(finish).toBeTypeOf("function"));
    vi.mocked(api.listMembers).mockResolvedValue(demoMembers.map(m => ({ ...m, user_id: null, is_self: false })));
    mounted.changeUser();
    await act(async () => finish([item]));
    expect(document.body.innerHTML).not.toContain("Zinnia private name");
  });
  it("leaves a mismatched person/item neutral", async () => {
    vi.mocked(api.listSupplements).mockResolvedValue([{ ...item, member_id: "another-person" }]);
    mount(view());
    await waitFor(() => expect(api.listSupplements).toHaveBeenCalled());
    expect(document.body.innerHTML).not.toContain("Zinnia private name");
  });
  it("retires a pending answer at the session boundary", async () => {
    let finish!: (rows: typeof item[]) => void;
    vi.mocked(api.listSupplements).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    mount(view());
    await waitFor(() => expect(finish).toBeTypeOf("function"));
    act(() => window.dispatchEvent(new Event(SESSION_ENDED_EVENT)));
    await act(async () => finish([item]));
    expect(document.body.innerHTML).not.toContain("Zinnia private name");
  });
});
it("retires an in-flight enrichment read when its regimen changes", async () => {
  let finish!: (rows: typeof item[]) => void;
  vi.mocked(api.listSupplements).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const { qc } = mount(<SchedulePage variant="reminders" />);
  await waitFor(() => expect(finish).toBeTypeOf("function"));
  vi.mocked(api.listSupplements).mockResolvedValue([{ ...item, name: "Updated private name" }]);
  await act(async () => { applyFamilyEvent(qc, demoUnit.id, "supplements"); });
  await waitFor(() => expect(document.body.innerHTML).toContain("Take Updated private name"));
  expect(vi.mocked(api.listSupplements).mock.calls[0][2]?.aborted).toBe(true);
  await act(async () => finish([item]));
  expect(document.body.innerHTML).not.toContain("Zinnia private name");
  expect(document.body.innerHTML).toContain("Take Updated private name");
});
it("allows a new account to read after the previous account was denied", async () => {
  vi.mocked(api.listSupplements).mockRejectedValueOnce(new ApiError(403, "refused", undefined, true));
  const mounted = mount(<EventDetailBody familyId={demoUnit.id} event={event} memberName="Maya" onDone={() => {}} />);
  await screen.findByText("Access to this record was rejected.");
  vi.mocked(api.listMembers).mockResolvedValue(demoMembers.map(m => ({ ...m, user_id: m.id === self.id ? "another-user" : null })));
  mounted.changeUser();
  await waitFor(() => expect(document.body.innerHTML).toContain("Take Zinnia private name"));
  expect(screen.queryByText("Access to this record was rejected.")).toBeNull();
});
it.each(["owner", "admin", "viewer"] as const)("never infers self from roster order for %s", async role => {
  const roster = demoMembers.map(m => ({ ...m, is_self: false, user_id: null }));
  vi.mocked(api.listMembers).mockResolvedValue(roster);
  const { qc } = mount(<SchedulePage variant="reminders" />, roster, role);
  await screen.findByText("Medication reminder");
  // The list of doses reads everyone's; a private one is neither shown nor kept.
  await waitFor(() => expect(api.listSupplements).toHaveBeenCalledTimes(1));
  await act(async () => {});
  expect(document.body.innerHTML).not.toContain("Zinnia private name");
  expect(JSON.stringify(qc.getQueryCache().getAll().map(q => q.state.data))).not.toContain("Zinnia private name");
});
it("the Reminders list switches the person's own private dose, which stays in place while it is read again", async () => {
  const daily = { ...item, active: true, course_complete: false, ended_on: null, frequency: "daily" as const, reminder_times: [], reminder_event_id: null, schedule: undefined };
  vi.mocked(api.listSupplements).mockResolvedValue([daily]);
  vi.mocked(api.updateSupplement).mockResolvedValue(daily);
  const { qc } = mount(<SchedulePage variant="reminders" />);
  const control = await screen.findByRole("switch", { name: "Remind about Zinnia private name" });
  vi.mocked(api.listSupplements).mockResolvedValue([{ ...daily, reminder_times: ["08:00"] }]);
  fireEvent.click(control);
  await waitFor(() => expect(api.updateSupplement).toHaveBeenCalledWith(demoUnit.id, item.id, { schedule: expect.objectContaining({ remind: true }) }));
  await waitFor(() => expect((control as HTMLButtonElement).disabled).toBe(false));
  expect(control.isConnected).toBe(true);
  expect(control.getAttribute("aria-checked")).toBe("true");
  expect(JSON.stringify(qc.getQueryCache().getAll().map(q => q.state.data))).not.toContain("Zinnia private name");
});
it("explicit reminder inspection names and badges the authorized record without a dose write", async () => {
  mount(<SupplementReminderDialog familyId={demoUnit.id} supplementId={item.id} memberId={item.member_id} memberName="Maya" open onOpenChange={() => {}} />);
  await screen.findByText("Zinnia private name");
  expect(screen.getByText("Kept private")).toBeTruthy();
  expect(screen.getByText(/7.5 mg/)).toBeTruthy();
  expect(api.logSupplement).not.toHaveBeenCalled();
});

it("a live Reminders family switch retires the previous family's pending answer", async () => {
  let finish!: (rows: typeof item[]) => void;
  vi.mocked(api.listSupplements).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  const mounted = mount(<SchedulePage variant="reminders" />);
  await waitFor(() => expect(finish).toBeTypeOf("function"));
  const oldAnswer = finish;
  mounted.changeFamily();
  await act(async () => oldAnswer([item]));
  await screen.findByText("Medication reminder");
  expect(document.body.innerHTML).not.toContain("Zinnia private name");
});
