import {QueryClient, QueryClientProvider} from "@tanstack/react-query";
import {cleanup, fireEvent, render, screen} from "@testing-library/react";
import {MemoryRouter} from "react-router-dom";
import {afterEach, expect, it, vi} from "vitest";
import {api} from "@/lib/api";
import {setUserTimeZone} from "@/lib/utils";
import {demoMembers, demoWorkouts} from "../../.storybook/withApp";
import {ExercisePage} from "./ExercisePage";
import { historyPageOf } from "@/lib/historyPage";
vi.mock("@/providers/UnitProvider", () => ({useUnit: () => ({activeUnit: {id: "f1"}})}));
// Partial: the regimen display reads the real AuthContext (null outside a provider).
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()), useAuth: () => ({user: {id: "u1"}}),
}));
vi.mock("@/lib/memberRoute", () => ({useMemberRoute: () => ({activeMember: "m1"})}));
vi.mock("@/lib/roles", () => ({useUnitRole: () => ({canEdit: false})}));
afterEach(() => {cleanup(); setUserTimeZone(undefined); vi.useRealTimers(); vi.restoreAllMocks();});
it("includes Monday's first account-local wearable reading in this week", async () => {
  vi.useFakeTimers({toFake: ["Date"]}); vi.setSystemTime(new Date("2026-10-19T12:00:00Z"));
  setUserTimeZone("Pacific/Auckland");
  vi.spyOn(api, "listMembers").mockResolvedValue(demoMembers);
  vi.spyOn(api, "listWorkouts").mockResolvedValue(historyPageOf(demoWorkouts));
  vi.spyOn(api, "searchExerciseCatalog").mockResolvedValue({ items: [], scope: "full" as const });
  vi.spyOn(api, "getWorkoutGoal").mockResolvedValue(null as never);
  vi.spyOn(api, "listRoutines").mockResolvedValue([]);
  vi.spyOn(api, "listConnections").mockResolvedValue([]);
  vi.spyOn(api, "listPlans").mockResolvedValue([]);
  vi.spyOn(api, "listEvents").mockResolvedValue([]);
  vi.spyOn(api, "listMeasurements").mockResolvedValue([
    {id: "steps", member_id: "m1", metric_type: "steps", value: 321, value2: null, unit: "steps", custom_metric: null, notes: null, source: "device", measured_at: "2026-10-18T11:30:00Z", canonical_value: 321, canonical_value2: null, canonical_unit: "steps", canonical_status: "ready", canonical_version: 1},
  ]);
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={qc}><MemoryRouter><ExercisePage view="cardio" /></MemoryRouter></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("tab", {name: "Zones"}));
  expect(await screen.findByText("321")).toBeTruthy();
  expect(api.listMeasurements).toHaveBeenCalledWith("f1", expect.objectContaining({
    start: "2026-10-18T11:00:00.000Z", end: "2026-10-20T11:00:00.000Z", tz: "Pacific/Auckland",
  }));
  for (const [, params] of vi.mocked(api.listMeasurements).mock.calls) {
    expect(params?.start).toMatch(/Z$/);
    expect(params?.end).toMatch(/Z$/);
    expect(params?.tz).toBe("Pacific/Auckland");
  }
});
