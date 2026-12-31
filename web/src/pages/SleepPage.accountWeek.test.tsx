import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import type { SleepEntry } from "@/lib/types";
import { addDaysIso, formatDate, setUserTimeZone } from "@/lib/utils";
import { SleepPage } from "./SleepPage";

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", role: "owner" } }),
}));
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "u1" } }),
}));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m1" }) }));
// As SleepPage.test: the regimen overlay control reads the feature-flag provider.
vi.mock("@/lib/useRegimenOverlay", () => ({ useRegimenOverlayControl: () => ({ lanes: [], shownLanes: [], selected: [], setSelected: vi.fn() }) }));

afterEach(() => {
  cleanup();
  setUserTimeZone(null);
  vi.useRealTimers();
});

it.each([
  ["Europe/London", "2026-10-18T23:30:00Z", "2026-10-19"],
  ["Asia/Kathmandu", "2026-10-18T18:30:00Z", "2026-10-19"],
  ["America/New_York", "2026-10-19T02:00:00Z", "2026-10-18"],
])("opens the account's current journal week at the UTC week boundary: %s", async (zone, now, day) => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(now));
  setUserTimeZone(zone);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: 0 } },
  });
  const nights: SleepEntry[] = [day, addDaysIso(day, -1)].map((night_of) => ({
    id: night_of, member_id: "m1", night_of, duration_min: 450, duration_basis: "reported", quality: 4,
    latency_min: null, awakenings: null, nocturia: null, journal: null,
    sleep_start: null, sleep_end: null, stages: null, source: "manual",
  }));
  client.setQueryData(["members", "f1"], [{ id: "m1", user_id: "u1", display_name: "Jane" }]);
  client.setQueryData(["sleep", "f1", "m1", "30d", undefined, undefined], nights);
  client.setQueryData(["events", "f1", "m1", "with-off"], []);
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter><SleepPage /></MemoryRouter>
    </QueryClientProvider>,
  );
  const nightLabel = formatDate(day, { weekday: "short", month: "short", day: "numeric" });
  // Accessible without opening another week: the account's own current night is exposed.
  expect(await screen.findByRole("button", { name: `Edit the night of ${nightLabel}` })).toBeTruthy();
});
