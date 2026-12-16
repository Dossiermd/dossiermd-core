import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { CalendarWidget } from "./CalendarWidget";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import type { ReactNode } from "react";
import type { CalendarEvent } from "@/lib/types";

const state = vi.hoisted(() => ({ listEvents: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => ({ ...await importOriginal<typeof import("@/lib/api")>(), api: { listEvents: state.listEvents, listMembers: async () => [{id:"p", display_name:"Pat"}], unitUsage: async () => ({hide_past_reminders:false}) } }));
vi.mock("./EventDetail", () => ({
  EventDetailBody: ({ renderContent }: { renderContent: (content: ReactNode) => ReactNode }) => renderContent(<p>Event actions</p>),
}));
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-09-09T12:00Z"));
  setUserFormatPreferences({country:"GB", timezone:"UTC"});
});
it("returns to the date after inspecting an event through its real detail dialog", async () => {
  state.listEvents.mockResolvedValue([{id:"e", member_id:"p", title:"Visit", event_type:"appointment", status:"scheduled", scheduled_for:"2026-09-09"}]);
  const qc = new QueryClient({defaultOptions:{queries:{retry:false}}});
  render(<QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f" userId="u1"><CalendarWidget familyId="f" memberId="p" /></ResolvedFlagFixture></QueryClientProvider>);
  const date = await screen.findByRole("button", {name: /^9 September 2026 — 1 event/});
  const user = userEvent.setup(); date.focus(); await user.keyboard("{Enter}");
  await user.click(within(screen.getByRole("dialog")).getByRole("button", {name:/Visit/}));
  expect(screen.getByRole("dialog", {name:"Visit"})).toBeTruthy();
  await user.keyboard("{Escape}");
  expect(document.activeElement).toBe(date);
});
afterEach(() => { cleanup(); vi.useRealTimers(); clearUserFormatPreferences(); });
it("formats agenda clocks, rejects malformed values and reacts to confirmed profile changes", async () => {
  state.listEvents.mockResolvedValue([
    { id: "valid", member_id: "p", title: "Timed visit", event_type: "appointment", status: "scheduled", scheduled_for: "2026-09-09", scheduled_time: "08:05" },
    { id: "invalid", member_id: "p", title: "Invalid clock", event_type: "appointment", status: "scheduled", scheduled_for: "2026-09-09", scheduled_time: "25:99" },
  ]);
  const qc = new QueryClient({defaultOptions:{queries:{retry:false}}});
  render(<QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f" userId="u1"><CalendarWidget familyId="f" memberId="p" /></ResolvedFlagFixture></QueryClientProvider>);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", {name: /^9 September 2026 — 2 events/}));
  const agenda = screen.getByRole("dialog");
  expect(within(agenda).getByRole("heading", {name: "Wednesday, 9 September 2026"})).toBeTruthy();
  const valid = within(agenda).getByRole("button", {name: /Timed visit/});
  const invalid = within(agenda).getByRole("button", {name: /Invalid clock/});
  expect(valid.textContent).toContain("08:05");
  expect(invalid.textContent).toContain("Time unavailable");
  expect(agenda.textContent).not.toContain("25:99");

  act(() => setUserFormatPreferences({country: "US", timezone: "Asia/Kathmandu"}));
  expect(within(agenda).getByRole("heading", {name: "Wednesday, September 9, 2026"})).toBeTruthy();
  expect(within(agenda).getByRole("button", {name: /Timed visit/})).toBe(valid);
  expect(valid.textContent).toContain("8:05 AM");
  expect(valid.textContent).not.toContain("08:05");
  expect(invalid.textContent).toContain("Time unavailable");
  expect(agenda.textContent).not.toContain("25:99");
  act(() => setUserFormatPreferences({date_style: "ymd", timezone: "America/Los_Angeles"}));
  expect(within(agenda).getByRole("heading", {name: "Wednesday, 2026 September 9"})).toBeTruthy();
});
it("updates an inspected date when its pending events arrive without claiming an empty day", async () => {
  let resolve!: (events: CalendarEvent[]) => void;
  state.listEvents.mockReturnValue(new Promise<CalendarEvent[]>(done => { resolve = done; }));
  const qc = new QueryClient({defaultOptions:{queries:{retry:false}}});
  render(<QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f" userId="u1"><CalendarWidget familyId="f" memberId="p" /></ResolvedFlagFixture></QueryClientProvider>);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", {name: /^9 September 2026/}));
  expect(within(screen.getByRole("dialog")).queryByText("0 events")).toBeNull();
  expect(within(screen.getByRole("dialog")).getByText("Loading events…")).toBeTruthy();
  await act(async () => resolve([{id:"e", member_id:"p", title:"Arrived visit", event_type:"appointment", status:"scheduled", scheduled_for:"2026-09-09"} as CalendarEvent]));
  expect(await within(screen.getByRole("dialog")).findByText("1 event")).toBeTruthy();
  expect(within(screen.getByRole("dialog")).getByRole("button", {name:/Arrived visit/})).toBeTruthy();
});
it.each([0, 1, 3])("opens an empty or populated date with %i real plurals and returns focus", async count => {
  state.listEvents.mockResolvedValue(Array.from({length:count}, (_, i) => ({
    id:String(i), member_id:"p", title:`Visit ${i}`, event_type:"appointment", status:"scheduled", scheduled_for:"2026-09-09",
  } as CalendarEvent)));
  const qc = new QueryClient({defaultOptions:{queries:{retry:false}}});
  render(<QueryClientProvider client={qc}><ResolvedFlagFixture familyId="f" userId="u1"><CalendarWidget familyId="f" memberId="p" /></ResolvedFlagFixture></QueryClientProvider>);
  const label = `${count} event${count === 1 ? "" : "s"}`;
  const date = await screen.findByRole("button", {name: new RegExp(`^9 September 2026 — ${label}`)});
  const grid = screen.getByRole("grid");
  expect(within(grid).getAllByRole("button")).toHaveLength(42);
  expect(grid.querySelector("button button")).toBeNull();
  const user = userEvent.setup();
  date.focus(); await user.keyboard("{Enter}");
  expect(within(screen.getByRole("dialog")).getByText(label)).toBeTruthy();
  await user.keyboard("{Escape}");
  expect(document.activeElement).toBe(date);
});
