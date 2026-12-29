// The Water card's log and Undo both read the viewed day's list: Undo removes the LAST drink in
// it, and the quick-adds must not fire again against a list that doesn't yet show the previous
// one. So each write stays pending until the day's list has been refetched. That
// refetch is the one ownWrite starts, and the card waits for it by returning
// awaitOwnRefresh(qc, waterKey) from onSuccess — a typo in the key or a dropped `return` would
// re-enable the buttons against a stale list. These tests pin that wiring at the page.
//
// The harness mocks every api MUTATION method (.storybook/vitest.setup.ts), so writes never reach
// fetch: they are read from its `__storyMutations` log. GETs go through a fetch spy.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchUrl } from "@/test/fetchUrl";
import { demoFeatureFlags, demoFoodEntries, demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { ApiError, api, sessionEpoch } from "@/lib/api";
import { CLOCK_AHEAD } from "@/lib/readingClock";
import { setRealtimeStreamLive } from "@/lib/realtime";
import type { Measurement } from "@/lib/types";
import { addDaysIso, clearUserFormatPreferences, effectiveTimeZone, setUserFormatPreferences, setUserTimeZone, today } from "@/lib/utils";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { waterFromDisplay, waterUnit } from "@/lib/nutrition";
import { INVALID_DECIMAL_FORMS, VALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { NutritionPage } from "./NutritionPage";
import { completeHistoryOf } from "@/lib/historyPage";

const mutationLog = () =>
  (globalThis as unknown as { __storyMutations: { method: string; body?: Record<string, unknown> }[] })
    .__storyMutations;

function json(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body } as unknown as Response;
}

const drink = (id: string, ml: number): Measurement =>
  ({
    id,
    member_id: "mem_self",
    metric_type: "other",
    custom_metric: "hydration",
    value: ml,
    value2: null,
    unit: "ml",
    measured_at: `${today()}T12:00:00Z`,
    notes: null,
    source: "manual",
    canonical_value: null, canonical_unit: null, canonical_status: "custom", canonical_version: 1,
  }) as Measurement;

/** The viewed day's list, served from `rows`, each response held until `release()`. */
function serveDay() {
  const net = { rows: [] as Measurement[], gets: 0, release: () => {} };
  let gate: Promise<void> = Promise.resolve();
  const hold = () => {
    gate = new Promise((r) => (net.release = r));
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = fetchUrl(input);
    if (url.pathname.endsWith("/measurements")) {
      if (url.searchParams.get("start")?.startsWith(today()) && url.searchParams.get("metric_type") === "other") {
        net.gets++;
        await gate;
        return json(net.rows);
      }
      return json([]); // the page's own energy-expended read
    }
    return new Promise<Response>(() => {});
  });
  return { net, hold };
}

function mount(
  foodEntries = demoFoodEntries,
  units: "metric" | "imperial" = "metric",
  water: Measurement[] = [],
  energy: Measurement[] = [],
  goalRead: "seeded" | "live" = "seeded",
) {
  const day = today();
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["usage", "fam_demo"], { nutrition_units: units });
  // A diary, so the page renders its body rather than the first-run setup.
  qc.setQueryData(["nutrition", "fam_demo", "mem_self", addDaysIso(day, -7), day], completeHistoryOf(foodEntries));
  qc.setQueryData(
    ["nutrition", "fam_demo", "mem_self", "day", day],
    completeHistoryOf(foodEntries.filter((e) => e.logged_on === day)),
  );
  if (goalRead === "seeded") qc.setQueryData(["nutrition-goal", "fam_demo", "mem_self"], null);
  qc.setQueryData(["measurements", "fam_demo", "mem_self", "energy", day, effectiveTimeZone()], energy);
  // No water logged yet today.
  qc.setQueryData(["measurements", "fam_demo", "mem_self", "water", day, effectiveTimeZone()], water);
  // The page keeps the food dialog (and its flag-gated Estimate tab) mounted, so the page needs the
  // resolved availability policy the app shell always supplies.
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], demoFeatureFlags);
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/nutrition/mem_self"]}>
        <AuthContext.Provider
          value={{
            user: demoMe,
            loading: false,
            sessionUnverified: false,
            login: async () => null,
            completeTwofa: async () => {},
            loginWithPasskey: async () => {},
            logout: () => {},
            refreshUser: async () => {},
          }}
        >
          <UnitContext.Provider
            value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}
          >
            <FeatureFlagProvider>
            <ActiveMemberProvider>
              <Link to={`/nutrition/${demoMembers[1].id}`}>Other person</Link>
              <Routes>
                <Route path="/nutrition/:memberId" element={<NutritionPage />} />
              </Routes>
            </ActiveMemberProvider>
            </FeatureFlagProvider>
          </UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return qc;
}

const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;
const tick = () => new Promise((r) => setTimeout(r, 30));

describe("NutritionPage water log → Undo", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
    setRealtimeStreamLive(false);
  });

  it("each write waits for the day's refetched list: Undo removes the drink just logged", async () => {
    const { net, hold } = serveDay();
    mount();
    await screen.findByRole("button", { name: "+200 ml" });
    const base = mutationLog().length;
    const writes = () => mutationLog().slice(base).map((w) => w.method);

    // Log a drink; the server now holds it, but the day's list response is held back.
    net.rows = [drink("w1", 200)];
    hold();
    fireEvent.click(button("+200 ml"));
    await waitFor(() => expect(writes()).toEqual(["createMeasurement"]));
    await waitFor(() => expect(net.gets).toBe(1)); // the own-write refresh reached the day's list
    await tick();
    expect(button("+330 ml").disabled).toBe(true);

    net.release();
    await waitFor(() => expect(button("+330 ml").disabled).toBe(false));
    // Undo exists only because the refreshed list has the drink — it is what Undo removes.
    const undo = await screen.findByRole("button", { name: "Undo last drink" });

    net.rows = [];
    hold();
    fireEvent.click(undo);
    await waitFor(() => expect(writes()).toEqual(["createMeasurement", "deleteMeasurement"]));
    await waitFor(() => expect(net.gets).toBe(2));
    await tick();
    // Still pending: the stale list still shows the removed drink, and a second Undo would
    // target it again.
    expect(button("Undo last drink").disabled).toBe(true);

    net.release();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Undo last drink" })).toBeNull());
  });

  it("a fast clock's drink is saved at the server's time, or the card says to check the clock", async () => {
    serveDay();
    mount();
    const refused = (serverTimeMs: number) => Object.assign(
      new ApiError(422, "refused", [{ loc: ["body", "measured_at"], msg: "Value error" }], true), { serverTimeMs });
    const create = vi.spyOn(api, "createMeasurement").mockRejectedValueOnce(refused(Date.now() - 48 * 3_600_000));
    fireEvent.click(await screen.findByRole("button", { name: "+200 ml" }));
    expect(await screen.findByText(CLOCK_AHEAD, { exact: false })).toBeTruthy();
    expect(create).toHaveBeenCalledTimes(1);

    const serverNow = Date.now();
    create.mockRejectedValueOnce(refused(serverNow)).mockResolvedValueOnce(drink("w1", 200));
    fireEvent.click(button("+200 ml"));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(3));
    expect(create.mock.calls[2][1].measured_at).toBe(new Date(serverNow).toISOString());
    expect(create.mock.calls[2][2]?.idempotencyKey).toBe(create.mock.calls[1][2]?.idempotencyKey);
  });
});


describe("NutritionPage custom-unit measurement inputs",()=>{
 afterEach(()=>{cleanup();vi.restoreAllMocks();localStorage.clear();});
 it("hydration_and_expended_energy_keep_custom_scales_separate",async()=>{
  const water=[drink("ml",500),{...drink("litres",0.5),unit:"l"},{...drink("cups",999),unit:"cups"},{...drink("pending",250),canonical_status:"pending" as const}];
  const energy=[{...drink("kcal",100),custom_metric:"calories_burned",unit:"kcal"},{...drink("kj",400),custom_metric:"calories_burned",unit:"kJ"}];
  mount(demoFoodEntries, "metric", water, energy);
  expect(await screen.findByText("500 ml")).toBeTruthy();
  expect(screen.getByText(/3 excluded from calculations/)).toBeTruthy();
  expect(screen.getByText(/1 pending reading/)).toBeTruthy();
  expect(screen.getByText("Expended").previousElementSibling?.textContent).toBe("100");
  expect(screen.getByText("Expended").previousElementSibling?.textContent).not.toBe("500");
  expect(screen.getByText("1 excluded from kcal calculations — other units or readings need review.", { exact: true })).toBeTruthy();
 });
 it("discloses all-excluded kcal inputs without presenting an expenditure subtotal",async()=>{
  mount(demoFoodEntries, "metric", [{...drink("litres",0.5),unit:"l"}], [
   {...drink("kj1",400),custom_metric:"calories_burned",unit:"kJ"},
   {...drink("kj2",200),custom_metric:"calories_burned",unit:"kJ"},
  ]);
  expect(await screen.findByText("Water total unavailable for ml.")).toBeTruthy();
  expect(screen.getByText("Expenditure unavailable for kcal.")).toBeTruthy();
  expect(screen.getByText("2 excluded from kcal calculations — other units or readings need review.", { exact: true })).toBeTruthy();
  expect(screen.queryByText("Expended", { exact: true })).toBeNull();
  expect(screen.queryByText(/No water logged this day/)).toBeNull();
 });
 it.each(["eligible-only", "empty"])("does not disclose kcal exclusions for %s inputs",async(input)=>{
  mount(demoFoodEntries, "metric", [],input==="eligible-only"?[{...drink("kcal",100),custom_metric:"calories_burned",unit:"kcal"}]:[]);
  await screen.findByRole("button",{name:"+200 ml"});
  if(input==="eligible-only") expect(screen.getByText("Expended").previousElementSibling?.textContent).toBe("100");
  else expect(screen.getByText("Connect a tracker to see calories burned")).toBeTruthy();
  expect(screen.queryByText(/excluded from kcal calculations/)).toBeNull();
  expect(screen.queryByText("Expenditure unavailable for kcal.")).toBeNull();
 });
});

it("reads the whole account water day, including its UTC-previous evening", async () => {
  setUserTimeZone("Asia/Kathmandu");
  vi.useFakeTimers({toFake: ["Date"]}); vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const urls: URL[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const u = new URL(String(input), "http://localhost"); urls.push(u);
    if (u.pathname.endsWith("/measurements")) return json([{...drink("evening", 250), measured_at: "2026-10-15T18:30:00Z"}]);
    return new Promise<Response>(() => {});
  });
  try {
    const client = mount();
    void client.invalidateQueries({queryKey: ["measurements"]});
    await waitFor(() => expect(urls.some(u => u.searchParams.get("start") === "2026-10-15T18:15:00.000Z" && u.searchParams.get("end") === "2026-10-16T18:15:00.000Z" && u.searchParams.get("tz") === "Asia/Kathmandu")).toBe(true));
    expect(await screen.findByText("250 ml")).toBeTruthy();
  } finally {cleanup(); setUserTimeZone(undefined); vi.useRealTimers(); vi.restoreAllMocks();}
});

beforeEach(() => setUserTimeZone("UTC"));
afterEach(() => setUserTimeZone(undefined));

it("counts burned calories by the selected account day", async () => {
  vi.useFakeTimers({toFake: ["Date"]}); vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  setUserTimeZone("Asia/Kathmandu");
  const urls: URL[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const url = new URL(String(input), "http://localhost");
    urls.push(url);
    if (url.pathname.endsWith("/measurements")) return json([
      {...drink("inside", 325), unit: "kcal", custom_metric: "calories_burned", measured_at: "2026-10-15T18:30:00Z"},
      {...drink("outside", 999), unit: "kcal", custom_metric: "calories_burned", measured_at: "2026-10-16T18:15:00Z"},
      {...drink("review", 400), unit: "kJ", custom_metric: "calories_burned", measured_at: "2026-10-15T18:45:00Z"},
      {...drink("outside-review", 400), unit: "kJ", custom_metric: "calories_burned", measured_at: "2026-10-16T18:15:00Z"},
    ]);
    return new Promise<Response>(() => {});
  });
  try {
    const client = mount();
    await act(async () => client.invalidateQueries({queryKey: ["measurements", "fam_demo", "mem_self", "energy"]}));
    const label = await screen.findByText("Expended");
    expect(label.parentElement?.textContent).toContain("325");
    expect(label.parentElement?.textContent).not.toContain("999");
    expect(screen.getByText("1 excluded from kcal calculations — other units or readings need review.", {exact: true})).toBeTruthy();
    const request = urls.find(u => u.pathname.endsWith("/measurements"))!.searchParams;
    expect([request.get("start"), request.get("end"), request.get("tz")]).toEqual([
      "2026-10-15T18:15:00.000Z", "2026-10-16T18:15:00.000Z", "Asia/Kathmandu",
    ]);
  } finally {cleanup(); setUserTimeZone(undefined); vi.useRealTimers(); vi.restoreAllMocks();}
});


describe("NutritionPage account date picker", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "America/New_York" });
  });
  afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); vi.restoreAllMocks(); });

  it("keeps ISO selection and date navigation while the mounted picker follows account policy", () => {
    const qc = mount(demoFoodEntries.map((entry) => ({ ...entry, logged_on: "2026-06-22" })));
    // Keep every navigated read local: choosing a day changes its query, never a stored date.
    for (const day of ["2026-06-20", "2026-06-21"]) {
      qc.setQueryData(["nutrition", "fam_demo", "mem_self", addDaysIso(day, -7), day], demoFoodEntries.map((entry) => ({ ...entry, logged_on: day })));
      qc.setQueryData(["measurements", "fam_demo", "mem_self", "water", day], []);
    }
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
});

// DECIMAL_FORM_CASE D15.water
describe.each(["metric", "imperial"] as const)("custom water %s", (units) => {
  beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-19T08:05:00Z")); });
  afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); localStorage.clear(); setRealtimeStreamLive(false); });
  it.each(VALID_DECIMAL_FORMS)("commaAndDotReachTheRealSave: %s", async (raw, expected) => {
    serveDay(); mount(demoFoodEntries, units);
    const field = screen.getByLabelText(`Custom amount in ${waterUnit(units)}`) as HTMLInputElement;
    const base = mutationLog().length;
    fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field); expect(field.value).toBe(raw);
    fireEvent.click(button("Add custom amount"));
    await waitFor(() => expect(mutationLog().slice(base)).toHaveLength(1));
    expect(mutationLog().slice(base)[0]).toMatchObject({ method: "createMeasurement", body: {
      member_id: "mem_self", metric_type: "other", custom_metric: "hydration", unit: "ml", value: waterFromDisplay(expected, units),
    } });
  });
  it("malformedNonblankBlocksTheRealSave and correcting retains the draft", async () => {
    serveDay(); mount(demoFoodEntries, units); const base = mutationLog().length;
    const field = screen.getByLabelText(`Custom amount in ${waterUnit(units)}`) as HTMLInputElement;
    // No numeric prefill: new water starts blank and does not write.
    expect(field.value).toBe("");
    for (const raw of [...INVALID_DECIMAL_FORMS, "-1", "0", ""]) {
      fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field); expect(field.value).toBe(raw);
      if (raw) expect(field.getAttribute("aria-invalid")).toBe("true");
      fireEvent.click(button("Add custom amount")); fireEvent.keyDown(field, { key: "Enter" });
      expect(mutationLog().slice(base)).toHaveLength(0);
    }
    fireEvent.change(field, { target: { value: "6,2" } }); fireEvent.click(button("Add custom amount"));
    await waitFor(() => expect(mutationLog().slice(base)).toHaveLength(1));
  });
});

// Saving targets or meals replaces the whole record, so neither editor may open on an unread goal.
// Twins: Android FailedReadSectionsTest ↔ iOS FailedReadEmptyStateTests.
describe("a goal that could not be read", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    localStorage.clear();
  });
  const saved = {
    member_id: "mem_self", calorie_target: 1700, protein_g: 90, carbs_g: 180, fat_g: 55,
    water_target_ml: 2600, dri_preset: "eu", nutrient_targets: {}, meals: ["Feed 1", "Feed 2"],
  };
  /** The goal read stays pending until `answer()`, then fails until `net.ok`. */
  function serveGoal() {
    const net = { ok: false, answer: () => {} };
    const gate = new Promise<void>((r) => (net.answer = r));
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (!fetchUrl(input).pathname.endsWith("/nutrition-goal")) return new Promise<Response>(() => {});
      await gate;
      if (net.ok) return json(saved);
      return new Response(JSON.stringify({ detail: "no" }), { status: 500, headers: { "content-type": "application/json" } });
    });
    return net;
  }

  it("keeps Targets and Meals shut until a retry reads it", async () => {
    const net = serveGoal();
    mount(demoFoodEntries, "metric", [], [], "live");
    await screen.findByRole("button", { name: "Meals" });
    expect([button("Meals").disabled, button("Targets").disabled]).toEqual([true, true]);

    net.answer();
    const notice = await screen.findAllByText(/Couldn't load your targets\. The defaults are shown\./);
    fireEvent.click(button("Meals"));
    fireEvent.click(button("Targets"));
    expect(screen.queryByRole("dialog")).toBeNull();

    net.ok = true;
    const retry = notice[0].closest("[role=alert]")!.parentElement!.querySelector("button")!;
    fireEvent.click(retry);
    await waitFor(() => expect(button("Targets").disabled).toBe(false));
    expect(screen.queryByText(/Couldn't load your targets/)).toBeNull();
    fireEvent.click(button("Meals"));
    expect((await screen.findByLabelText<HTMLInputElement>("Meal 1 name")).value).toBe("Feed 1");
  });

  it("shuts them again when a re-read fails, because the old values could overwrite newer ones", async () => {
    const net = serveGoal();
    net.ok = true;
    net.answer();
    const qc = mount(demoFoodEntries, "metric", [], [], "live");
    await waitFor(() => expect(button("Targets").disabled).toBe(false));
    net.ok = false;
    await act(() => qc.invalidateQueries({ queryKey: ["nutrition-goal"] }));
    expect((await screen.findAllByText("Using your last saved targets.")).length).toBeGreaterThan(0);
    expect([button("Meals").disabled, button("Targets").disabled]).toEqual([true, true]);
  });

  it("closes an open editor when the person changes, so one person's goal is never saved to another", async () => {
    const net = serveGoal();
    net.ok = true;
    net.answer();
    mount(demoFoodEntries, "metric", [], [], "live");
    await waitFor(() => expect(button("Meals").disabled).toBe(false));
    fireEvent.click(button("Meals"));
    await screen.findByLabelText("Meal 1 name");
    fireEvent.click(screen.getByText("Other person"));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("keeps the first-run goals button shut, then opens it on the saved goal", async () => {
    const net = serveGoal();
    mount([], "metric", [], [], "live");
    await screen.findByRole("button", { name: "Set your daily goals" });
    net.answer();
    expect(await screen.findByText("Couldn't load your targets.")).toBeTruthy();
    expect(button("Set your daily goals").disabled).toBe(true);

    net.ok = true;
    fireEvent.click(button("Try again"));
    await waitFor(() => expect(button("Set your daily goals").disabled).toBe(false));
    fireEvent.click(button("Set your daily goals"));
    expect((await screen.findByLabelText<HTMLInputElement>("Calorie target (kcal)")).value).toBe("1700");
  });
});
