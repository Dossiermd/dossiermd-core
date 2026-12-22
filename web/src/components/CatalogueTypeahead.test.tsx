/**
 * The twin of Android
 * `ui/CatalogueTypeaheadTest.kt` — plus the idempotency keys on the same three
 * dialogs (food, supplement / medication, workout).
 *
 * Each picker read the catalogue once per keystroke and rendered a failed read exactly like an
 * answer with nothing in it. The supplement picker then ACTED on that false "nothing": "No
 * matches — press Enter or tap here to add it by hand" turned a coded catalogue item (UNII code,
 * default dose, ingredient class) into an uncoded free-text duplicate. The exercise picker offered
 * "Add … as a custom exercise" the same way, and the food picker said "No matches".
 *
 * The keys: a save whose response is lost looks exactly like one that never ran, so the user
 * presses it again. Without a key that second press is a second workout / supplement / diary row.
 */
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { NetworkError } from "@/lib/api";
import { createQueryClient } from "@/lib/queryClient";
import type {
  ExerciseCatalogItem,
  FoodCatalogItem,
  FoodEntry,
  SupplementCatalogItem,
  WorkoutExercise,
  WorkoutSession,
} from "@/lib/types";
import { emptySet, formatPace, sessionDurationSeconds } from "@/lib/workouts";
import { AddFoodDialog } from "./AddFoodDialog";
import { AddSupplementDialog } from "./AddSupplementDialog";
import { AddWorkoutDialog } from "./AddWorkoutDialog";
import { loadWorkoutDraft } from "./LiveWorkoutShell";
import { historyPageOf } from "@/lib/historyPage";

const api = vi.hoisted(() => ({
  unitUsage: vi.fn(),
  searchSupplementCatalog: vi.fn(),
  addSupplement: vi.fn(),
  createCustomSupplement: vi.fn(),
  searchFoodCatalog: vi.fn(),
  logFood: vi.fn(),
  createCustomFood: vi.fn(),
  listFoodEntries: vi.fn(),
  listMealPresets: vi.fn(),
  logMealPreset: vi.fn(),
  searchExerciseCatalog: vi.fn(),
  listAssessments: vi.fn(),
  logWorkout: vi.fn(),
}));

// The real module (NetworkError, ApiError, …) with only the calls these dialogs make replaced —
// the storybook setup's echo mock would answer every write with its own body.
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api };
});

const UNREACHABLE = /couldn't reach the catalogue/i;
const KEY = /^[A-Za-z0-9_-]{8,64}$/;

const METFORMIN: SupplementCatalogItem = {
  id: "s-metformin",
  name: "Metformin",
  default_dose: 500,
  default_unit: "mg",
  form: "tablet",
  category: null,
  unii: "9100L32L2N",
  source: "seed",
  is_custom: false,
};
const MAGNESIUM: SupplementCatalogItem = {
  ...METFORMIN,
  id: "s-magnesium",
  name: "Magnesium",
  unii: null,
};

const food = (id: string, name: string): FoodCatalogItem =>
  ({
    id,
    name,
    brand: null,
    serving_qty: 1,
    serving_unit: "serving",
    verified: true,
    is_custom: false,
    calories: 100,
    protein_g: 1,
    carbs_g: 20,
    fat_g: 0,
  }) as FoodCatalogItem;
const BANANA = food("f-banana", "Banana");
const APPLE = food("f-apple", "Apple");
const logged = (id: string, name: string): FoodEntry => ({
  id,
  member_id: "mem",
  logged_on: "2026-09-23",
  meal: "breakfast",
  name,
  brand: null,
  quantity: 1,
  serving_unit: "serving",
  nutrients: { calories: 100, protein_g: 1, carbs_g: 20, fat_g: 0 } as FoodEntry["nutrients"],
});

const BENCH: WorkoutExercise = {
  catalog_item_id: null,
  name: "Bench press",
  measurement_type: "weight_reps",
  superset_group: null,
  rest_seconds: 90,
  note: null,
  sets: [{ ...emptySet(), weight: 60, reps: 8 }],
};

/** The catalogue down for anything typed; the empty browse still answers. */
const downForTypedQueries = (_family: string, q: string) =>
  q ? Promise.reject(new NetworkError()) : Promise.resolve({ items: [], scope: "full" as const });

function renderWith(ui: ReactNode, qc: QueryClient = createQueryClient()) {
  // The real providers with the policy already resolved.
  render(
    <QueryClientProvider client={qc}>
      <ResolvedFlagFixture familyId="fam" flags={{ medications: true, nutrition: true, exercise: true }}>
        <MemoryRouter>{ui}</MemoryRouter>
      </ResolvedFlagFixture>
    </QueryClientProvider>,
  );
  return qc;
}

/** Wait until the picker has settled on SOME account of the query — fixed or not. */
const settled = (pattern: RegExp) =>
  waitFor(() => expect(screen.queryAllByText(pattern).length).toBeGreaterThan(0));

/** Press a button once it is enabled again (a failed save re-enables it). */
async function press(name: string | RegExp) {
  const button = await screen.findByRole("button", { name });
  await waitFor(() => expect(button).toHaveProperty("disabled", false));
  await userEvent.click(button);
}

/** After an UNCONFIRMED save the form holds, offering Retry: the same details under the same key. */
const pressRetry = async () => userEvent.click(await screen.findByRole("button", { name: "Retry" }));

const idempotencyKeys = (fn: ReturnType<typeof vi.fn>, argIndex: number) =>
  fn.mock.calls.map((c) => (c[argIndex] as { idempotencyKey?: string } | undefined)?.idempotencyKey);

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  api.unitUsage.mockResolvedValue({ default_private: false });
  api.listAssessments.mockResolvedValue([]);
});

// --- supplements: the picker whose Enter key used to create the duplicate --------------------

async function openSupplementSearch() {
  renderWith(<AddSupplementDialog familyId="fam" memberId="mem" />);
  await userEvent.click(screen.getByRole("button", { name: /add supplement/i }));
  return screen.getByPlaceholderText(/search \(e\.g\. vitamin d/i);
}

describe("AddSupplementDialog catalogue search", () => {
  it("aFailedCatalogueReadDoesNotOfferAddAsCustom", async () => {
    api.searchSupplementCatalog.mockImplementation(downForTypedQueries);
    const box = await openSupplementSearch();

    await userEvent.type(box, "metformin");
    await settled(/couldn't reach the catalogue|no matches/i);

    expect(screen.queryByText(/no matches/i)).toBeNull();
    expect(screen.queryByText(/add it by hand/i)).toBeNull();
    expect(screen.getByText(UNREACHABLE)).toBeTruthy();

    // Enter acts only on a catalogue that ANSWERED "nothing" — never on one that failed.
    await userEvent.keyboard("{Enter}");
    expect(screen.queryByLabelText("Name")).toBeNull();

    // The retry is real: the catalogue coming back answers the same query, coded row and all.
    api.searchSupplementCatalog.mockResolvedValue({ items: [METFORMIN], scope: "full" as const });
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("Metformin");
    expect(screen.queryByText(UNREACHABLE)).toBeNull();
    expect(api.searchSupplementCatalog).toHaveBeenLastCalledWith(
      "fam",
      "metformin",
      "supplement",
      expect.any(AbortSignal),
    );
  });

  it("pressingEnterBeforeTheCatalogueAnswersDoesNotSwitchToACustomEntry", async () => {
    // A catalogue that has not answered YET has not said "nothing" either. A guard for the pause
    // the hook opens (text typed but not yet asked), not a regression test: the old per-keystroke
    // query was loading here too.
    api.searchSupplementCatalog.mockImplementation((_f: string, q: string) =>
      q ? new Promise(() => {}) : Promise.resolve({ items: [], scope: "full" as const }),
    );
    const box = await openSupplementSearch();

    await userEvent.type(box, "metformin{Enter}");

    expect(screen.queryByLabelText("Name")).toBeNull();
    expect(screen.queryByText(/add it by hand/i)).toBeNull();
  });

  it("aSuccessfulEmptyAnswerStillOffersAddAsCustom", async () => {
    // The control: the escape the fix narrowed still opens on a real "nothing".
    api.searchSupplementCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    const box = await openSupplementSearch();

    await userEvent.type(box, "Grandma's tonic");
    await screen.findByText(/no matches for "Grandma's tonic"/i);
    await userEvent.keyboard("{Enter}");

    expect(((await screen.findByLabelText("Name")) as HTMLInputElement).value).toBe(
      "Grandma's tonic",
    );
  });

  it("aTypeaheadDebouncesAndHasALengthFloor", async () => {
    api.searchSupplementCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    const box = await openSupplementSearch();
    const asked = () => api.searchSupplementCatalog.mock.calls.map((c) => c[1]);
    // Opening the picker browses the catalogue once (the empty query).
    await waitFor(() => expect(asked()).toEqual([""]));

    // One character is below the floor: nothing is asked for it, however long the pause.
    await userEvent.type(box, "m");
    await new Promise((r) => setTimeout(r, 400));
    expect(asked()).toEqual([""]);

    // Typing on asks once, for the text the pause settled on — not once per keystroke.
    await userEvent.type(box, "etformin");
    await waitFor(() => expect(asked()).toContain("metformin"));
    await new Promise((r) => setTimeout(r, 400));
    expect(asked()).toEqual(["", "metformin"]);
  });

  it("aCatalogueAddRetryReusesTheKeyAndAnotherItemGetsANewOne", async () => {
    api.searchSupplementCatalog.mockResolvedValue({ items: [METFORMIN, MAGNESIUM], scope: "full" as const });
    api.addSupplement.mockRejectedValueOnce(new NetworkError()).mockResolvedValue({ id: "sup-1" });
    await openSupplementSearch();

    await userEvent.click(await screen.findByRole("button", { name: /metformin/i }));
    await userEvent.click(screen.getByRole("button", { name: "Add supplement" }));
    await waitFor(() => expect(api.addSupplement).toHaveBeenCalledTimes(1));
    await pressRetry();
    await waitFor(() => expect(api.addSupplement).toHaveBeenCalledTimes(2));

    // While unconfirmed the picker is held for Retry; once that saved, a different catalogue item
    // is a different intent with its own key.
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: /add supplement/i }));
    await userEvent.click(await screen.findByRole("button", { name: /magnesium/i }));
    await press("Add supplement");
    await waitFor(() => expect(api.addSupplement).toHaveBeenCalledTimes(3));

    const [first, retry, other] = idempotencyKeys(api.addSupplement, 2);
    expect(first).toMatch(KEY);
    expect(retry).toBe(first);
    expect(other).toMatch(KEY);
    expect(other).not.toBe(first);
  });

  it("aCustomAddRetryReusesTheKey", async () => {
    api.searchSupplementCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    api.addSupplement.mockRejectedValueOnce(new NetworkError()).mockResolvedValue({ id: "sup-1" });
    await openSupplementSearch();

    await userEvent.click(screen.getByRole("tab", { name: /custom/i }));
    await userEvent.type(screen.getByLabelText("Name"), "Grandma's tonic");
    await userEvent.click(screen.getByLabelText("Dose not known"));
    await userEvent.click(screen.getByRole("button", { name: "Add supplement" }));
    await waitFor(() => expect(api.addSupplement).toHaveBeenCalledTimes(1));
    await pressRetry();
    await waitFor(() => expect(api.addSupplement).toHaveBeenCalledTimes(2));

    const [first, retry] = idempotencyKeys(api.addSupplement, 2);
    expect(first).toMatch(KEY);
    expect(retry).toBe(first);
  });

  // "Save to my supplements" ran before EVERY press of the keyed add, so the retry of an add
  // whose response was lost filed the custom catalogue item a second time.
  it("aRetriedCustomSupplementSavesTheCatalogueItemOnce", async () => {
    api.searchSupplementCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    api.createCustomSupplement.mockResolvedValue({ ...MAGNESIUM, id: "s-tonic", is_custom: true });
    api.addSupplement.mockRejectedValueOnce(new NetworkError()).mockResolvedValue({ id: "sup-1" });
    await openSupplementSearch();

    await userEvent.click(screen.getByRole("tab", { name: /custom/i }));
    await userEvent.type(screen.getByLabelText("Name"), "Grandma's tonic");
    await userEvent.click(screen.getByLabelText("Dose not known"));
    await userEvent.click(screen.getByLabelText(/save to my supplements/i));
    await userEvent.click(screen.getByRole("button", { name: "Add supplement" }));
    await waitFor(() => expect(api.addSupplement).toHaveBeenCalledTimes(1));
    await pressRetry();
    await waitFor(() => expect(api.addSupplement).toHaveBeenCalledTimes(2));

    expect(api.createCustomSupplement).toHaveBeenCalledTimes(1);
    const [first, retry] = idempotencyKeys(api.addSupplement, 2);
    expect(first).toMatch(KEY);
    expect(retry).toBe(first);
  });
});

// --- food -----------------------------------------------------------------------------------

async function openFoodSearch(qc?: QueryClient) {
  renderWith(<AddFoodDialog familyId="fam" memberId="mem" loggedOn="2026-09-24" />, qc);
  await userEvent.click(screen.getByRole("button", { name: /add food/i }));
  return screen.getByPlaceholderText(/search foods/i);
}

describe("AddFoodDialog catalogue search", () => {
  it("aFailedFoodSearchSaysTheCatalogueCouldNotBeReachedNotNoMatches", async () => {
    api.searchFoodCatalog.mockImplementation(downForTypedQueries);
    const box = await openFoodSearch();

    await userEvent.type(box, "porridge");
    await settled(/couldn't reach the catalogue|no matches/i);

    expect(screen.queryByText(/no matches/i)).toBeNull();
    expect(screen.getByText(UNREACHABLE)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });

  it("aFoodLogRetryReusesTheKeyAndAnotherFoodGetsANewOne", async () => {
    api.searchFoodCatalog.mockResolvedValue({ items: [BANANA, APPLE], scope: "full" as const });
    api.logFood.mockRejectedValueOnce(new NetworkError()).mockResolvedValue({ ...BANANA, id: "entry-1" });
    await openFoodSearch();

    await userEvent.click(await screen.findByRole("button", { name: /banana/i }));
    await userEvent.click(screen.getByRole("button", { name: "Add to diary" }));
    await waitFor(() => expect(api.logFood).toHaveBeenCalledTimes(1));
    await pressRetry();
    await waitFor(() => expect(api.logFood).toHaveBeenCalledTimes(2));

    // Held for Retry while unconfirmed; once that saved, another food is its own intent.
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: /add food/i }));
    await userEvent.click(await screen.findByRole("button", { name: /back to search/i }));
    await userEvent.click(await screen.findByRole("button", { name: /apple/i }));
    await press("Add to diary");
    await waitFor(() => expect(api.logFood).toHaveBeenCalledTimes(3));

    const [first, retry, other] = idempotencyKeys(api.logFood, 2);
    expect(first).toMatch(KEY);
    expect(retry).toBe(first);
    expect(other).toMatch(KEY);
    expect(other).not.toBe(first);
  });

  it("aRecentFoodKeysOnItsRow", async () => {
    api.searchFoodCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    api.listFoodEntries.mockResolvedValue(historyPageOf([logged("e-banana", "Banana"), logged("e-apple", "Apple")]));
    api.logFood.mockRejectedValueOnce(new NetworkError()).mockResolvedValue({ ...logged("e-new", "Banana") });
    await openFoodSearch();
    await userEvent.click(screen.getByRole("tab", { name: /recents/i }));

    await press(/banana/i);
    await waitFor(() => expect(api.logFood).toHaveBeenCalledTimes(1));
    await pressRetry();
    await waitFor(() => expect(api.logFood).toHaveBeenCalledTimes(2));
    // A saved log closes the dialog; reopened, another row is its own intent with its own key.
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await userEvent.click(screen.getByRole("button", { name: /add food/i }));
    await userEvent.click(screen.getByRole("tab", { name: /recents/i }));
    await press(/apple/i);
    await waitFor(() => expect(api.logFood).toHaveBeenCalledTimes(3));

    const [first, again, other] = idempotencyKeys(api.logFood, 2);
    expect(first).toMatch(KEY);
    expect(again).toBe(first);
    expect(other).toMatch(KEY);
    expect(other).not.toBe(first);
  });

  // Radix unmounts an inactive tab, so a one-tap key held by the tab died with a switch away and
  // back — and the retry of a log whose response was lost logged the row a second time.
  it("aRecentFoodKeepsItsKeyAcrossATabSwitch", async () => {
    api.searchFoodCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    api.listFoodEntries.mockResolvedValue(historyPageOf([logged("e-banana", "Banana")]));
    api.logFood.mockRejectedValueOnce(new NetworkError()).mockResolvedValue(logged("e-new", "Banana"));
    await openFoodSearch();

    await userEvent.click(screen.getByRole("tab", { name: /recents/i }));
    await press(/banana/i);
    await waitFor(() => expect(api.logFood).toHaveBeenCalledTimes(1));
    await userEvent.click(screen.getByRole("tab", { name: /search/i }));
    await userEvent.click(screen.getByRole("tab", { name: /recents/i }));
    await pressRetry();
    await waitFor(() => expect(api.logFood).toHaveBeenCalledTimes(2));

    const [first, retry] = idempotencyKeys(api.logFood, 2);
    expect(first).toMatch(KEY);
    expect(retry).toBe(first);
  });

  it("aSavedMealKeepsItsKeyAcrossATabSwitch", async () => {
    api.searchFoodCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    api.listMealPresets.mockResolvedValue([
      { id: "p-oats", name: "Oats", meal: "breakfast", items: null, member_id: null, nutrients: logged("x", "x").nutrients },
    ]);
    api.logMealPreset.mockRejectedValueOnce(new NetworkError()).mockResolvedValue([]);
    await openFoodSearch();

    await userEvent.click(screen.getByRole("tab", { name: /saved/i }));
    await press("Log");
    await waitFor(() => expect(api.logMealPreset).toHaveBeenCalledTimes(1));
    await userEvent.click(screen.getByRole("tab", { name: /search/i }));
    await userEvent.click(screen.getByRole("tab", { name: /saved/i }));
    await pressRetry();
    await waitFor(() => expect(api.logMealPreset).toHaveBeenCalledTimes(2));

    const [first, retry] = idempotencyKeys(api.logMealPreset, 3);
    expect(first).toMatch(KEY);
    expect(retry).toBe(first);
  });

  it("aRetriedCustomFoodSavesTheCatalogueItemOnce", async () => {
    api.searchFoodCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    api.createCustomFood.mockResolvedValue({ ...BANANA, id: "f-lasagne", is_custom: true });
    api.logFood.mockRejectedValueOnce(new NetworkError()).mockResolvedValue(logged("e-new", "Lasagne"));
    await openFoodSearch();

    await userEvent.click(screen.getByRole("tab", { name: /custom/i }));
    await userEvent.type(screen.getByLabelText("Food name"), "Mum's lasagne");
    await userEvent.click(screen.getByLabelText(/save to my foods/i));
    await userEvent.click(screen.getByRole("button", { name: "Add to diary" }));
    await waitFor(() => expect(api.logFood).toHaveBeenCalledTimes(1));
    await pressRetry();
    await waitFor(() => expect(api.logFood).toHaveBeenCalledTimes(2));

    expect(api.createCustomFood).toHaveBeenCalledTimes(1);
    const [first, retry] = idempotencyKeys(api.logFood, 2);
    expect(first).toMatch(KEY);
    expect(retry).toBe(first);
  });

  it("aReplayReceiptIsNotPrependedToTheDiary", async () => {
    // A keyed retry whose first attempt DID land is answered with the receipt, not the row.
    const qc = createQueryClient();
    const diary = ["nutrition", "fam", "mem", "2026-09-24"];
    qc.setQueryData(diary, []);
    api.searchFoodCatalog.mockResolvedValue({ items: [BANANA], scope: "full" as const });
    api.logFood.mockResolvedValue({ id: "entry-1", idempotent_replay: true });
    await openFoodSearch(qc);

    await userEvent.click(await screen.findByRole("button", { name: /banana/i }));
    await userEvent.click(screen.getByRole("button", { name: "Add to diary" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    expect(qc.getQueryData(diary)).toEqual([]);
  });
});

// --- workout --------------------------------------------------------------------------------

describe("AddWorkoutDialog", () => {
  it("saves 2:29 as 149 seconds so a 400 m pace stays 6:13", async () => {
    api.searchExerciseCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    api.logWorkout.mockResolvedValue({ id: "w-149" });
    renderWith(<AddWorkoutDialog familyId="fam" memberId="mem" loggedOn="2026-09-24"
      initialActivity="running" initialExercises={[{ ...BENCH, name: "Run", measurement_type: "distance_duration",
        sets: [{ ...emptySet(), distance_m: 400 }] }]} />);
    await userEvent.click(screen.getByRole("button", { name: /log workout/i }));
    await userEvent.type(screen.getByLabelText("Duration (mm:ss or minutes, optional)"), "2:29");
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: /log workout/i }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    await waitFor(() => expect(api.logWorkout).toHaveBeenCalledOnce());
    const body = api.logWorkout.mock.calls[0][1];
    expect(body.duration_min).toBe(149 / 60);
    const seconds = sessionDurationSeconds(body);
    expect(seconds).toBe(149);
    expect(formatPace(400, seconds)).toBe("6:13 /km");
  });

  it.each([true, false])("prefills a known zero duration (controlled open: %s)", async (open) => {
    api.searchExerciseCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    const session: WorkoutSession = {
      id: "strava-zero", member_id: "mem", performed_on: "2026-09-24",
      activity_type: "running", status: "completed", source: "strava", position: 0,
      started_at: "2026-09-24T08:00:00Z", ended_at: "2026-09-24T09:00:00Z",
      title: "Stationary activity", notes: null, duration_min: 0, exercises: [],
    };
    renderWith(
      <AddWorkoutDialog familyId="fam" memberId="mem" loggedOn={session.performed_on}
        session={session} {...(open ? { open: true } : {})} />,
    );
    if (!open) await userEvent.click(screen.getByRole("button", { name: /log workout/i }));
    expect(screen.getByLabelText("Duration (mm:ss or minutes, optional)")).toHaveProperty("value", "0:00");
  });

  it("aFailedExerciseSearchDoesNotOfferAddAsCustom", async () => {
    api.searchExerciseCatalog.mockImplementation(downForTypedQueries);
    renderWith(<AddWorkoutDialog familyId="fam" memberId="mem" loggedOn="2026-09-24" />);
    await userEvent.click(screen.getByRole("button", { name: /log workout/i }));

    await userEvent.type(screen.getByRole("textbox", { name: "Search exercises to add" }), "Bench");
    await settled(/couldn't reach the catalogue|as a custom exercise/i);

    expect(screen.queryByText(/as a custom exercise/i)).toBeNull();
    expect(screen.getByText(UNREACHABLE)).toBeTruthy();

    // Back, the catalogue answers — and only an answer offers the free-text escape.
    api.searchExerciseCatalog.mockResolvedValue({ items: [
      { id: "e1", name: "Bench press", measurement_type: "weight_reps", category: "strength" } as ExerciseCatalogItem,
    ], scope: "full" as const });
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("Bench press");
    expect(screen.getByText(/as a custom exercise/i)).toBeTruthy();
  });

  it("aSupersededExerciseSearchIsAborted", async () => {
    // A read still in flight when a newer query is asked must be aborted, not run on to the 30 s
    // deadline holding a connection on a slow link.
    api.searchExerciseCatalog.mockImplementation((_f: string, q: string) =>
      q === "Bench" ? new Promise(() => {}) : Promise.resolve({ items: [], scope: "full" as const }),
    );
    renderWith(<AddWorkoutDialog familyId="fam" memberId="mem" loggedOn="2026-09-24" />);
    await userEvent.click(screen.getByRole("button", { name: /log workout/i }));
    const box = screen.getByRole("textbox", { name: "Search exercises to add" });
    const callFor = (q: string) => api.searchExerciseCatalog.mock.calls.find((c) => c[1] === q);

    await userEvent.type(box, "Bench");
    await waitFor(() => expect(callFor("Bench")).toBeTruthy());
    await userEvent.type(box, " press");
    await waitFor(() => expect(callFor("Bench press")).toBeTruthy());

    const signal = (callFor("Bench")![2] as { signal?: AbortSignal } | undefined)?.signal;
    expect(signal).toBeInstanceOf(AbortSignal);
    await waitFor(() => expect(signal!.aborted).toBe(true));
  });

  it("aWorkoutRetryReusesTheKey", async () => {
    api.searchExerciseCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    api.logWorkout.mockRejectedValueOnce(new NetworkError()).mockResolvedValue({ id: "w-1" });
    renderWith(
      <AddWorkoutDialog familyId="fam" memberId="mem" loggedOn="2026-09-24" initialExercises={[BENCH]} />,
    );

    const logOne = async () => {
      await userEvent.click(screen.getByRole("button", { name: /log workout/i }));
      const dialog = await screen.findByRole("dialog");
      await userEvent.click(within(dialog).getByRole("button", { name: /log workout/i }));
      await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));
      return dialog;
    };

    const dialog = await logOne();
    // The finish summary's Retry is the same workout: the same key.
    await userEvent.click(await within(dialog).findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.logWorkout).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // The next workout, after that one landed, is a new intent.
    await logOne();
    await waitFor(() => expect(api.logWorkout).toHaveBeenCalledTimes(3));

    const [first, retry, next] = idempotencyKeys(api.logWorkout, 2);
    expect(first).toMatch(KEY);
    expect(retry).toBe(first);
    expect(next).toMatch(KEY);
    expect(next).not.toBe(first);
  });

  it("aResumedLiveWorkoutReusesItsKey", async () => {
    // A live workout outlives its editor: the draft survives a reload, a closed tab or
    // Minimize-and-navigate, and Resume mounts a FRESH dialog from it. Finishing there after a
    // Finish whose response was lost is the same workout — a new key would log it twice.
    localStorage.clear();
    api.searchExerciseCatalog.mockResolvedValue({ items: [], scope: "full" as const });
    api.logWorkout.mockRejectedValueOnce(new NetworkError()).mockResolvedValue({ id: "w-1" });
    const finish = async () => {
      const dialog = await screen.findByRole("dialog");
      await userEvent.click(within(dialog).getByRole("button", { name: /finish workout/i }));
      await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    };
    const mount = (ui: ReactNode) =>
      render(
        <QueryClientProvider client={createQueryClient()}>
          <ResolvedFlagFixture familyId="fam" flags={{ exercise: true }}>
            <MemoryRouter>{ui}</MemoryRouter>
          </ResolvedFlagFixture>
        </QueryClientProvider>,
      );

    const started = mount(
      <AddWorkoutDialog familyId="fam" memberId="mem" loggedOn="2026-09-24" live initialExercises={[BENCH]} />,
    );
    await userEvent.click(screen.getByRole("button", { name: /log workout/i }));
    await finish();
    await waitFor(() => expect(api.logWorkout).toHaveBeenCalledTimes(1));
    await screen.findByRole("button", { name: "Retry" });
    started.unmount();

    const draft = loadWorkoutDraft();
    expect(draft?.exercises).toHaveLength(1);
    const resumed = mount(
      <AddWorkoutDialog
        familyId="fam"
        memberId={draft!.memberId}
        loggedOn={draft!.loggedOn}
        live
        draft={draft!}
        open
        onOpenChange={() => {}}
      />,
    );
    await finish();
    await waitFor(() => expect(api.logWorkout).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(loadWorkoutDraft()).toBeNull());
    resumed.unmount();

    // The next live workout, after that one landed, is a new intent.
    mount(<AddWorkoutDialog familyId="fam" memberId="mem" loggedOn="2026-09-24" live initialExercises={[BENCH]} />);
    await userEvent.click(screen.getByRole("button", { name: /log workout/i }));
    await finish();
    await waitFor(() => expect(api.logWorkout).toHaveBeenCalledTimes(3));

    const [first, resumedKey, next] = idempotencyKeys(api.logWorkout, 2);
    expect(first).toMatch(KEY);
    expect(resumedKey).toBe(first);
    expect(next).toMatch(KEY);
    expect(next).not.toBe(first);
  });
});
