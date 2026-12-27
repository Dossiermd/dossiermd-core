import { api, sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { addDaysIso, clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { ExercisePage } from "./ExercisePage";
import { completeHistoryOf } from "@/lib/historyPage";

// The regimen display owner reads AuthContext directly; both carry the same user.
vi.mock("@/providers/AuthProvider", async () => {
  const { createContext } = await import("react");
  const auth = { user: { id: "u1", hidden_features: [] } };
  return { useAuth: () => auth, AuthContext: createContext(auth) };
});
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f1", role: "owner" } }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m1" }) }));

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
  setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "America/New_York" });
});
afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); vi.restoreAllMocks(); });

function renderPage(seed?: (client: QueryClient) => void, view?: "strength", readings?: object[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["members", "f1"], [{ id: "m1", user_id: "u1", display_name: "Alice" }]);
  for (const day of ["2026-06-20", "2026-06-21", "2026-06-22"]) {
    client.setQueryData(["workouts", "f1", "m1", addDaysIso(day, -29), day], completeHistoryOf([]));
  }
  client.setQueryData(["workouts", "f1", "m1", "all-time"], completeHistoryOf([]));
  client.setQueryData(["exercise-catalog", "f1", "all"], []);
  client.setQueryData(["workout-goal", "f1", "m1"], {});
  client.setQueryData(["routines", "f1"], []);
  client.setQueryData(["connections", "f1"], []);
  client.setQueryData(["plans", "f1"], []);
  seed?.(client);
  client.setQueryData(["feature-flags", "u1", sessionEpoch(), "f1"], {});
  // The wearables card reads its own account-zone week window, so answer the fetch.
  vi.spyOn(api, "listMeasurements").mockResolvedValue((readings ?? [{ id: "reading", member_id: "m1", metric_type: "steps", value: 5000, measured_at: "2026-06-22T23:30:00Z", source: "device" }]) as never);
  render(<QueryClientProvider client={client}><FeatureFlagProvider><MemoryRouter><ExercisePage view={view} /></MemoryRouter></FeatureFlagProvider></QueryClientProvider>);
}

it("formats the complete last-sync instant while keeping workout civil dates stable", async () => {
  renderPage();
  fireEvent.click(screen.getByRole("tab", { name: "Cardio" }));
  expect((await screen.findByText(/last sync/)).textContent).toBe("Synced from your connected devices · last sync 23/06/2026");
  expect(screen.getByLabelText("Jump to date").getAttribute("aria-description")).toBe("22/06/2026");
  act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }, { locale: "en-GB", timezone: "UTC" }));
  expect(screen.getByText(/last sync/).textContent).toBe("Synced from your connected devices · last sync 06/23/2026");
  expect(screen.getByLabelText("Jump to date").getAttribute("aria-description")).toBe("06/22/2026");
});

it("counts one source per day in the weekly wearable totals", async () => {
  const row = (id: string, day: string, value: number, extra: object) =>
    ({ id, member_id: "m1", metric_type: "steps", unit: "steps", value, canonical_value: value, canonical_unit: "steps", canonical_status: "ready", canonical_version: 1, measured_at: `${day}T08:00:00Z`, ...extra });
  const phone = { source: "health_app", source_app: null };
  const ring = { source: "device", source_app: "Oura" };
  renderPage(undefined, undefined, [
    row("phone-mon", "2026-06-22", 9000, phone), row("ring-mon", "2026-06-22", 8000, ring),
  ]);
  fireEvent.click(screen.getByRole("tab", { name: "Cardio" }));
  expect(await screen.findByText("8,000")).toBeTruthy();
  expect(screen.queryByText("17,000")).toBeNull();
});

it("uses the canonical mounted date picker without changing ISO selection or navigation", () => {
  renderPage();
  const input = screen.getByLabelText("Jump to date") as HTMLInputElement;
  expect(input.value).toBe("2026-06-22");
  expect(input.max).toBe("2026-06-22");
  expect(input.getAttribute("aria-description")).toBe("22/06/2026");
  expect(screen.getByText("Today ·")).toBeTruthy();
  const showPicker = vi.fn();
  Object.defineProperty(input, "showPicker", { value: showPicker });
  fireEvent.click(input);
  expect(showPicker).toHaveBeenCalledOnce();
  act(() => input.focus());
  act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }, { locale: "en-GB", timezone: "UTC" }));
  expect(screen.getByLabelText("Jump to date")).toBe(input);
  expect(document.activeElement).toBe(input);
  expect(input.value).toBe("2026-06-22");
  expect(input.getAttribute("aria-description")).toBe("06/22/2026");
  fireEvent.click(screen.getByRole("button", { name: "Previous day" }));
  expect(input.value).toBe("2026-06-21");
  expect(input.getAttribute("aria-description")).toBe("06/21/2026");
  fireEvent.click(screen.getByRole("button", { name: "Next day" }));
  expect(input.value).toBe("2026-06-22");
  expect((screen.getByRole("button", { name: "Next day" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(input, { target: { value: "2026-06-20" } });
  expect(input.value).toBe("2026-06-20");
  expect(input.getAttribute("aria-description")).toBe("06/20/2026");
});

it("names the routine copy in text while it is on the wire", async () => {
  // Text on the disabled button, not just a disabled state, so a screen reader announces the busy state.
  let land!: (value: unknown) => void;
  const copy = vi.spyOn(api, "copyRoutine").mockReturnValue(new Promise((resolve) => { land = resolve; }) as never);
  renderPage((client) => {
    client.setQueryData(["connections", "f1"], [{ id: "c1", status: "accepted", other_family_name: "Fictional relatives" }]);
    client.setQueryData(["shared-routines", "f1", "c1"], [{ id: "r1", name: "Fictional push day", activity_type: "strength_training", exercises: [] }]);
  });
  fireEvent.click(await screen.findByRole("button", { name: "Copy" }));
  const busy = (await screen.findByRole("button", { name: "Copying…" })) as HTMLButtonElement;
  expect(busy.disabled).toBe(true);
  expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
  // The family whose page this is, not one the server has to guess.
  expect(copy).toHaveBeenCalledWith("f1", "c1", "r1", expect.anything());
  await act(async () => { land({ id: "copied", name: "Fictional push day", exercises: [] }); });
});

it("dates every point of the exercise progress chart", async () => {
  const session = (id: string, performed_on: string, weight: number) => ({ id, member_id: "m1", title: "Lift",
    activity_type: "strength", performed_on, source: "manual",
    exercises: [{ name: "Bench press", sets: [{ reps: 5, weight, set_type: "normal", completed: true }] }] });
  const rows = completeHistoryOf([session("w1", "2026-06-15", 60), session("w2", "2026-06-20", 65)]);
  renderPage((client) => {
    client.setQueryData(["workouts", "f1", "m1", "all-time"], rows);
    for (const day of ["2026-06-20", "2026-06-21", "2026-06-22"]) {
      client.setQueryData(["workouts", "f1", "m1", addDaysIso(day, -29), day], rows);
    }
  }, "strength");
  expect((await screen.findByText(/^Latest .* · /)).textContent).toContain("20/06/2026");
});

it.each([[undefined, "Exercise"], ["strength" as const, "Exercise: Strength"]])("keeps one stable page heading (%s)", (view, name) => {
  renderPage(undefined, view);
  expect(screen.getAllByRole("heading", { level: 1 }).map((h) => h.textContent)).toEqual([name]);
});
