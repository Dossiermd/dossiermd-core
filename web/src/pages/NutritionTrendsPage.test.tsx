import {QueryClient, QueryClientProvider} from "@tanstack/react-query";
import {cleanup, fireEvent, render, screen, waitFor} from "@testing-library/react";
import {MemoryRouter} from "react-router-dom";
import {afterEach, expect, it, vi} from "vitest";
import {api} from "@/lib/api";
import {setUserTimeZone} from "@/lib/utils";
import {emptyNutrients} from "@/lib/nutrition";
import {NutrientTrends} from "@/components/NutrientTrends";
import {NutritionTrendsPage} from "./NutritionTrendsPage";
import { historyPageOf } from "@/lib/historyPage";
vi.mock("@/providers/UnitProvider", () => ({useUnit: () => ({activeUnit: {id: "f1", role: "owner"}})}));
vi.mock("@/providers/AuthProvider", () => ({useAuth: () => ({user: {id: "u1"}})}));
vi.mock("@/lib/memberRoute", () => ({useMemberRoute: () => ({activeMember: "m1"})}));
afterEach(() => {cleanup(); setUserTimeZone(undefined); vi.useRealTimers(); vi.restoreAllMocks();});
it("keeps food dates civil and resolves water dates in the account zone", async () => {
  vi.useFakeTimers({toFake: ["Date"]}); vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  setUserTimeZone("Asia/Kathmandu");
  vi.spyOn(api, "listMembers").mockResolvedValue([]);
  vi.spyOn(api, "unitUsage").mockResolvedValue({} as never);
  vi.spyOn(api, "getNutritionGoal").mockResolvedValue({calorie_target: 2000, carbs_g: 250, dri_preset: "custom", fat_g: 70, member_id: "m1", protein_g: 100, water_target_ml: 2000});
  const food = vi.spyOn(api, "listFoodEntries").mockResolvedValue(historyPageOf([]));
  const water = vi.spyOn(api, "listMeasurements").mockResolvedValue([]);
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={qc}><MemoryRouter><NutritionTrendsPage /></MemoryRouter></QueryClientProvider>);
  await waitFor(() => expect(water).toHaveBeenCalledWith("f1", expect.objectContaining({start: "2026-10-09T18:15:00.000Z", end: "2026-10-16T18:15:00.000Z", tz: "Asia/Kathmandu"})));
  expect(food).toHaveBeenCalledWith("f1", "m1", "2026-10-10", "2026-10-16", expect.objectContaining({ cursor: null }));
});
it("does not call a failed food read an empty diary", async () => {
  vi.spyOn(api, "listMembers").mockResolvedValue([]);
  vi.spyOn(api, "unitUsage").mockResolvedValue({} as never);
  vi.spyOn(api, "getNutritionGoal").mockResolvedValue({calorie_target: 2000, carbs_g: 250, dri_preset: "custom", fat_g: 70, member_id: "m1", protein_g: 100, water_target_ml: 2000});
  vi.spyOn(api, "listFoodEntries").mockRejectedValue(new Error("offline"));
  vi.spyOn(api, "listMeasurements").mockResolvedValue([]);
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={qc}><MemoryRouter><NutritionTrendsPage /></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText(/load your nutrition history/)).toBeTruthy();
  expect(screen.queryByText(/No food logged/)).toBeNull();
});
it("keeps the picked nutrient when the period changes", async () => {
  vi.spyOn(api, "listMembers").mockResolvedValue([]);
  vi.spyOn(api, "unitUsage").mockResolvedValue({} as never);
  vi.spyOn(api, "getNutritionGoal").mockResolvedValue({calorie_target: 2000, carbs_g: 250, dri_preset: "custom", fat_g: 70, member_id: "m1", protein_g: 100, water_target_ml: 2000});
  const food = vi.spyOn(api, "listFoodEntries").mockImplementation(async (_f, _m, _start, end) => historyPageOf([
    {id: "a", member_id: "m1", logged_on: end, meal: "lunch", name: "Lentils", quantity: 1, serving_unit: "g", nutrients: {...emptyNutrients(), calories: 400, iron_mg: 6}} as never,
  ]));
  vi.spyOn(api, "listMeasurements").mockResolvedValue([]);
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={qc}><MemoryRouter><NutritionTrendsPage /></MemoryRouter></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("combobox", {name: "Other nutrients"}));
  fireEvent.mouseDown(await screen.findByRole("option", {name: /^Iron/}));
  expect(await screen.findByRole("button", {name: /^Iron/, expanded: true})).toBeTruthy();
  const reads = food.mock.calls.length;
  fireEvent.change(screen.getByLabelText("Time range"), {target: {value: "30d"}});
  await waitFor(() => expect(food.mock.calls.length).toBeGreaterThan(reads));
  expect(await screen.findByRole("button", {name: /^Iron/, expanded: true})).toBeTruthy();
});
it("draws a period of hundreds of years, as a half-typed date asks for", () => {
  const days = Array.from({length: 200_000}, (_, i) => ({day: "2026-10-16", nutrients: emptyNutrients(), logged: i === 0}));
  days[0] = {day: "2026-10-16", nutrients: {...emptyNutrients(), calories: 400, protein_g: 20}, logged: true};
  render(<NutrientTrends days={days} targets={{}} units="metric" memberId="m1" shown={{open: null, picked: null}} onShown={() => undefined} />);
  expect(screen.getByText("1 of 200000")).toBeTruthy();
});
