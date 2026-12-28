import {QueryClient, QueryClientProvider} from "@tanstack/react-query";
import {cleanup, fireEvent, render, screen, waitFor} from "@testing-library/react";
import {MemoryRouter} from "react-router-dom";
import {Toaster} from "sonner";
import {afterEach, expect, it, vi} from "vitest";
import {api, ApiError} from "@/lib/api";
import {demoMembers, demoWorkouts} from "../../.storybook/withApp";
import {ExercisePage} from "./ExercisePage";
import { historyPageOf } from "@/lib/historyPage";
vi.mock("@/providers/UnitProvider", () => ({useUnit: () => ({activeUnit: {id: "f1"}})}));
vi.mock("@/providers/AuthProvider", async (original) => ({
  ...(await original<typeof import("@/providers/AuthProvider")>()), useAuth: () => ({user: {id: "u1"}}),
}));
vi.mock("@/lib/memberRoute", () => ({useMemberRoute: () => ({activeMember: "mem_self"})}));
vi.mock("@/lib/roles", () => ({useUnitRole: () => ({canEdit: true})}));
afterEach(() => {cleanup(); vi.restoreAllMocks();});

// Each deleted workout's Undo is its own keyed attempt. A second Undo
// while the first restore is still unresolved used to be dropped silently — the workout was lost.
it("two quick deletes and Undos restore both workouts, each under its own key", async () => {
  const first = demoWorkouts[0];
  const second = {...first, id: "wk_2", title: "Pull day", position: 1};
  vi.spyOn(api, "listMembers").mockResolvedValue(demoMembers);
  vi.spyOn(api, "listWorkouts").mockResolvedValue(historyPageOf([first, second]));
  vi.spyOn(api, "searchExerciseCatalog").mockResolvedValue({ items: [], scope: "full" as const });
  vi.spyOn(api, "getWorkoutGoal").mockResolvedValue(null as never);
  vi.spyOn(api, "listRoutines").mockResolvedValue([]);
  vi.spyOn(api, "listConnections").mockResolvedValue([]);
  vi.spyOn(api, "listPlans").mockResolvedValue([]);
  vi.spyOn(api, "listEvents").mockResolvedValue([]);
  vi.spyOn(api, "listMeasurements").mockResolvedValue([]);
  vi.spyOn(api, "deleteWorkout").mockResolvedValue(undefined as never);
  let releaseFirst: () => void = () => {};
  const log = vi.spyOn(api, "logWorkout")
    .mockImplementationOnce(() => new Promise((resolve) => { releaseFirst = () => resolve({} as never); }))
    .mockResolvedValue({} as never);
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={qc}><MemoryRouter><ExercisePage /><Toaster /></MemoryRouter></QueryClientProvider>);

  // The list mock keeps answering both rows; delete the first, then the second.
  for (const [index, title] of ["Push day", "Pull day"].entries()) {
    await screen.findAllByText(title);
    const deletes = await screen.findAllByRole("button", {name: "Delete workout"});
    fireEvent.click(deletes[index]);
    fireEvent.click(await screen.findByRole("button", {name: "Delete"}));
    await waitFor(() => expect(api.deleteWorkout).toHaveBeenCalledTimes(index + 1));
  }
  const undos = await screen.findAllByRole("button", {name: "Undo"});
  expect(undos).toHaveLength(2);
  fireEvent.click(undos[0]);
  await waitFor(() => expect(log).toHaveBeenCalledTimes(1));
  fireEvent.click(undos[1]);
  expect(await screen.findByText("1 more workout is waiting to be restored.")).toBeTruthy();
  expect(log).toHaveBeenCalledTimes(1);
  releaseFirst();
  await waitFor(() => expect(log).toHaveBeenCalledTimes(2));

  const [one, two] = log.mock.calls as unknown as [string, {title: string}, {idempotencyKey?: string}][];
  expect(new Set([one[1].title, two[1].title])).toEqual(new Set(["Push day", "Pull day"]));
  expect(one[2]?.idempotencyKey).toBeTruthy();
  expect(two[2]?.idempotencyKey).toBeTruthy();
  expect(two[2]?.idempotencyKey).not.toBe(one[2]?.idempotencyKey);
});

// A definitely refused Undo stored nothing; it can be dismissed so the
// next waiting Undo runs, instead of blocking the line.
it("a refused Undo can be dismissed and the next waiting Undo is sent", async () => {
  const first = demoWorkouts[0];
  const second = {...first, id: "wk_2", title: "Pull day", position: 1};
  vi.spyOn(api, "listMembers").mockResolvedValue(demoMembers);
  vi.spyOn(api, "listWorkouts").mockResolvedValue(historyPageOf([first, second]));
  vi.spyOn(api, "searchExerciseCatalog").mockResolvedValue({ items: [], scope: "full" as const });
  vi.spyOn(api, "getWorkoutGoal").mockResolvedValue(null as never);
  vi.spyOn(api, "listRoutines").mockResolvedValue([]);
  vi.spyOn(api, "listConnections").mockResolvedValue([]);
  vi.spyOn(api, "listPlans").mockResolvedValue([]);
  vi.spyOn(api, "listEvents").mockResolvedValue([]);
  vi.spyOn(api, "listMeasurements").mockResolvedValue([]);
  vi.spyOn(api, "deleteWorkout").mockResolvedValue(undefined as never);
  let refuseFirst: () => void = () => {};
  const log = vi.spyOn(api, "logWorkout")
    .mockImplementationOnce(() => new Promise((_resolve, reject) => {
      refuseFirst = () => reject(new ApiError(403, "Fictional refusal", {code: "refused"}, true));
    }))
    .mockResolvedValue({} as never);
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={qc}><MemoryRouter><ExercisePage /><Toaster /></MemoryRouter></QueryClientProvider>);

  for (const [index, title] of ["Push day", "Pull day"].entries()) {
    await screen.findAllByText(title);
    const deletes = await screen.findAllByRole("button", {name: "Delete workout"});
    fireEvent.click(deletes[index]);
    fireEvent.click(await screen.findByRole("button", {name: "Delete"}));
    await waitFor(() => expect(api.deleteWorkout).toHaveBeenCalledTimes(index + 1));
  }
  const undos = await screen.findAllByRole("button", {name: "Undo"});
  fireEvent.click(undos[0]);
  await waitFor(() => expect(log).toHaveBeenCalledTimes(1));
  fireEvent.click(undos[1]);
  refuseFirst();
  fireEvent.click(await screen.findByRole("button", {name: "Dismiss"}));
  await waitFor(() => expect(log).toHaveBeenCalledTimes(2));
  const [one, two] = log.mock.calls as unknown as [string, {title: string}, {idempotencyKey?: string}][];
  expect(one[1].title).not.toBe(two[1].title);
  expect(two[2]?.idempotencyKey).not.toBe(one[2]?.idempotencyKey);
});

// Create takes no heart rate, calories or vendor id, and syncs leave a deleted workout out: an
// Undo would keep a lesser copy for good, so a synced workout says so and offers none.
it("a synced workout says it can't be restored and offers no Undo", async () => {
  const synced = {...demoWorkouts[0], has_route: false, source: "oura", external_id: "oura:1"};
  vi.spyOn(api, "listMembers").mockResolvedValue(demoMembers);
  vi.spyOn(api, "listWorkouts").mockResolvedValue(historyPageOf([synced]));
  vi.spyOn(api, "searchExerciseCatalog").mockResolvedValue({ items: [], scope: "full" as const });
  vi.spyOn(api, "getWorkoutGoal").mockResolvedValue(null as never);
  vi.spyOn(api, "listRoutines").mockResolvedValue([]);
  vi.spyOn(api, "listConnections").mockResolvedValue([]);
  vi.spyOn(api, "listPlans").mockResolvedValue([]);
  vi.spyOn(api, "listEvents").mockResolvedValue([]);
  vi.spyOn(api, "listMeasurements").mockResolvedValue([]);
  vi.spyOn(api, "deleteWorkout").mockResolvedValue(undefined as never);
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={qc}><MemoryRouter><ExercisePage /><Toaster /></MemoryRouter></QueryClientProvider>);

  fireEvent.click((await screen.findAllByRole("button", {name: "Delete workout"}))[0]);
  expect(await screen.findByText(/It came from a connected account and can't be restored\./)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", {name: "Delete"}));
  // Scoped to its own toast: sonner keeps the earlier tests' toasts.
  const removed = await screen.findByText("Workout removed — a synced workout can't be restored");
  expect(removed.closest("li")?.querySelector("button[data-action]")).toBeNull();
});

it("Undo brings a phone workout back with its distance, calories and ID", async () => {
  const totals = {total_distance_m: 1500, calories: 420, external_id: "hc-1"};
  const synced = {...demoWorkouts[0], has_route: false, source: "health_app", ...totals};
  vi.spyOn(api, "listMembers").mockResolvedValue(demoMembers);
  vi.spyOn(api, "listWorkouts").mockResolvedValue(historyPageOf([synced]));
  vi.spyOn(api, "searchExerciseCatalog").mockResolvedValue({ items: [], scope: "full" as const });
  vi.spyOn(api, "getWorkoutGoal").mockResolvedValue(null as never);
  vi.spyOn(api, "listRoutines").mockResolvedValue([]);
  vi.spyOn(api, "listConnections").mockResolvedValue([]);
  vi.spyOn(api, "listPlans").mockResolvedValue([]);
  vi.spyOn(api, "listEvents").mockResolvedValue([]);
  vi.spyOn(api, "listMeasurements").mockResolvedValue([]);
  vi.spyOn(api, "deleteWorkout").mockResolvedValue(undefined as never);
  const log = vi.spyOn(api, "logWorkout").mockReset().mockResolvedValue({} as never);
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={qc}><MemoryRouter><ExercisePage /><Toaster /></MemoryRouter></QueryClientProvider>);

  fireEvent.click((await screen.findAllByRole("button", {name: "Delete workout"}))[0]);
  fireEvent.click(await screen.findByRole("button", {name: "Delete"}));
  // Sonner keeps the earlier tests' toasts, whose Undo belongs to a page that is gone.
  await waitFor(() => {
    for (const undo of screen.getAllByRole("button", {name: "Undo"})) fireEvent.click(undo);
    expect(log).toHaveBeenCalled();
  });
  expect(log.mock.calls[0][1]).toMatchObject({distance_m: 1500, calories: 420, external_id: "hc-1"});
});
