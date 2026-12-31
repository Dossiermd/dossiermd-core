import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { SleepEntry } from "@/lib/types";
import { addDaysIso, clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { SleepPage } from "./SleepPage";

vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1", hidden_features: [] } }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f1", role: "owner" } }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m1" }) }));
vi.mock("@/lib/useRegimenOverlay", () => ({ useRegimenOverlayControl: () => ({ lanes: [], shownLanes: [], selected: [], setSelected: vi.fn() }) }));

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
  setUserFormatPreferences({ country: "GB", timezone: "UTC" }, { locale: "en-US", timezone: "America/New_York" });
});
afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

function renderPage(clock: string | null = "08:05") {
  const nights = Array.from({ length: 5 }, (_, index) => {
    const day = addDaysIso("2026-06-22", -index);
    return {
      id: `sleep-${index}`, member_id: "m1", night_of: day, duration_min: 480, duration_basis: "reported", quality: 4,
      awakenings: 0, nocturia: 0, latency_min: 5, journal: null, source: "manual",
      tz_offset_min: 0, stages: null,
      sleep_start: `${addDaysIso(day, -1)}T23:05:00Z`, sleep_end: `${day}T07:05:00Z`,
    };
  }) as SleepEntry[];
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["members", "f1"], [{ id: "m1", user_id: "u1", display_name: "Alice" }]);
  client.setQueryData(["sleep", "f1", "m1", "30d", undefined, undefined], nights);
  client.setQueryData(["events", "f1", "m1", "with-off"], [{ id: "sleep-reminder", member_id: "m1", event_type: "sleep", status: "scheduled", scheduled_for: "2026-06-22", scheduled_time: clock, recurrence_weekdays: null }]);
  return render(<QueryClientProvider client={client}><MemoryRouter><SleepPage /></MemoryRouter></QueryClientProvider>);
}

it("updates schedule tiles and the cached verdict from the account clock", () => {
  renderPage();
  expect(screen.getByText("23:05")).toBeTruthy();
  expect(screen.getByText("07:05")).toBeTruthy();
  expect(screen.getByText(/Bedtime averages 23:05 and wake 07:05/)).toBeTruthy();
  act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }, { locale: "en-GB", timezone: "Asia/Kathmandu" }));
  expect(screen.getByText("11:05 PM")).toBeTruthy();
  expect(screen.getByText("7:05 AM")).toBeTruthy();
  expect(screen.getByText(/Bedtime averages 11:05 PM and wake 7:05 AM/)).toBeTruthy();
});

it.each([["08:05", "08:05", "8:05 AM"], [null, null, null], ["bad-clock", "Time unavailable", "Time unavailable"]])(
  "formats both collapsed and expanded sleep reminders: %s", (clock, gb, us) => {
    const { container } = renderPage(clock);
    const toggle = () => screen.getByRole("button", { name: /Remind me to log sleep/ });
    expect(toggle().textContent).toContain(gb ? `${gb} · Every day` : "Every day");
    expect(toggle().textContent).not.toContain("—");
    act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }, { locale: "en-GB", timezone: "Asia/Kathmandu" }));
    expect(toggle().textContent).toContain(us ? `${us} · Every day` : "Every day");
    fireEvent.click(toggle());
    const reminder = container.querySelector("li")!;
    expect(reminder.textContent).toContain(us ?? "Every day");
    expect(reminder.textContent).not.toContain("—");
    expect(reminder.textContent).not.toContain("bad-clock");
  },
);
