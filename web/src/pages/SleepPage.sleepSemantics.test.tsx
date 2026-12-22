import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { SleepPage } from "./SleepPage";
import { toast } from "sonner";
import type { SleepEntry } from "@/lib/types";
import { today, addDaysIso } from "@/lib/utils";
const state = vi.hoisted(() => ({ listSleep: vi.fn(), createSleep: vi.fn(), deleteSleep: vi.fn(), undo: undefined as undefined | (() => void) }));
vi.mock("@/lib/api", () => ({ ApiError: class extends Error {
  }, api: { ...state, listMembers: vi.fn(async () => [{ id: "p", display_name: "Ada", user_id: "u" }]), listEvents: vi.fn(async () => []), listMeasurements: vi.fn(async () => []) },
  // The audit's SleepPage fences its writes by session: one stable session here.
  sessionEpoch: () => 1, LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared" }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f", role: "owner" } }) }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u", is_demo: false } }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true, canManage: true, isOwner: true, role: "owner" }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "p" }) }));
vi.mock("@/lib/useRegimenOverlay", () => ({ useRegimenOverlay: () => [], useRegimenOverlayControl: () => ({ lanes: [], shownLanes: [], selected: [], setSelected: vi.fn() }) }));
vi.mock("@/components/RegimenOverlayChips", () => ({ RegimenOverlayChips: () => null }));
vi.mock("@/lib/intent", () => ({ useDoIntent: () => null }));
vi.mock("@/components/MeasurementChart", () => ({ MeasurementChart: ({ yLabel }: {
    yLabel: string;
  }) => <p>{yLabel}</p> }));
vi.mock("sonner", () => ({ toast: { success: vi.fn((_t, o) => { state.undo = o?.action?.onClick; }), error: vi.fn() } }));
const night = (i: number, basis = "unknown", duration_min = 480): SleepEntry => ({ id: `s${i}`, member_id: "p", night_of: addDaysIso(today(), -i), source: "manual", sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z", duration_min, duration_basis: basis, quality: 4, journal: "Late coffee", stages: null } as SleepEntry);
function show() { return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><SleepPage /></MemoryRouter></QueryClientProvider>); }
beforeEach(() => { vi.clearAllMocks(); state.undo = undefined; state.listSleep.mockResolvedValue([]); });
it("unknown-only window retains in-bed average, logged and eligible counts", async () => {
  state.listSleep.mockResolvedValue([night(0), night(1), night(2)]);
  show();
  expect(await screen.findByText("Time in bed — asleep time not recorded")).toBeTruthy();
  expect(screen.getByText(/0 eligible asleep nights · 3 timed nights/)).toBeTruthy();
  expect(screen.getByText("Time in bed (hours)")).toBeTruthy();
  expect(screen.getAllByText("Time in bed 8h")[0]).toBeTruthy();
  expect(screen.queryByText(/Short nights —/)).toBeNull();
});
it("mixed page uses only eligible asleep totals", async () => {
  state.listSleep.mockResolvedValue([night(0), night(1, "reported", 420), night(2, "device", 390)]);
  show();
  expect(await screen.findByText("Avg asleep time")).toBeTruthy();
  expect(screen.getAllByText("6h 45m").length).toBeGreaterThan(0);
  expect(screen.getByText(/2 eligible asleep nights · 3 timed nights/)).toBeTruthy();
  expect(screen.getByText("Asleep time (hours)")).toBeTruthy();
});
it("409 unreadable sleep is a read failure rather than empty", async () => {
  state.listSleep.mockRejectedValue(new Error("409 sleep_data_unreadable"));
  show();
  expect(await screen.findByText(/Couldn't load your sleep/)).toBeTruthy();
  expect(screen.queryByText(/No sleep logged/)).toBeNull();
});
it("delete and Undo reconstruct device provenance and observations", async () => {
  const e = { ...night(0, "device", 420), source: "device", source_app: "Oura", synced_night_of: "2026-07-03", stages: [{ stage: "light", start: "2026-07-01T23:00:00Z", end: "2026-07-02T06:00:00Z" }] } as SleepEntry;
  state.listSleep.mockResolvedValue([e]);
  state.deleteSleep.mockResolvedValue({});
  state.createSleep.mockResolvedValue(e);
  show();
  fireEvent.click((await screen.findAllByRole("button", { name: /delete/i }))[0]);
  fireEvent.click(screen.getByRole("button", { name: /^delete$/i }));
  await waitFor(() => expect(state.undo).toBeTypeOf("function"));
  state.undo!();
  await waitFor(() => expect(state.createSleep).toHaveBeenCalled());
  expect(state.createSleep.mock.calls[0][1]).toMatchObject({ duration_min: 420, duration_basis: "device", source_app: "Oura", synced_night_of: "2026-07-03", journal: "Late coffee", stages: e.stages });
});

it("keeps recorded quality useful when only one night has an asleep total", async () => {
  state.listSleep.mockResolvedValue(Array.from({ length: 7 }, (_, i) => ({
    ...night(i, i === 0 ? "reported" : "unknown", 420), quality: 1,
  })));
  show();
  expect(await screen.findByText("Rough nights — you're rating them 1.0 out of 5.")).toBeTruthy();
  expect(screen.queryByText(/Short nights —/)).toBeNull();
});
it("does not promise Undo when a legacy total cannot be recreated", async () => {
  state.listSleep.mockResolvedValue([{ ...night(0), duration_min: null, legacy_duration_min: 480 }]);
  state.deleteSleep.mockResolvedValue({});
  show();
  fireEvent.click((await screen.findAllByRole("button", { name: /delete/i }))[0]);
  expect(screen.getByText(/Undo isn't available.*legacy/i)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /^delete$/i }));
  await waitFor(() => expect(vi.mocked(toast.success).mock.calls.some(([message]) => message === "Entry removed")).toBe(true));
  expect(state.undo).toBeUndefined();
});
