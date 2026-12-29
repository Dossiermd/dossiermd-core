import { QueryClient, QueryClientProvider, QueryObserver } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ALL_NUTRIENT_KEYS, NUTRIENT_KEYS, NUTRIENT_LABELS, NUTRIENT_UNITS, emptyNutrients } from "@/lib/nutrition";
import { DECIMAL_HINT } from "@/lib/utils";
import { VALID_DECIMAL_FORMS, INVALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { ApiError } from "@/lib/api";
import { AddFoodDialog } from "./AddFoodDialog";

const api = vi.hoisted(() => ({
  searchFoodCatalog: vi.fn(), foodBarcode: vi.fn(), logFood: vi.fn(), createCustomFood: vi.fn(),
  listMealPresets: vi.fn(), createMealPreset: vi.fn(), logMealPreset: vi.fn(),
  foodEstimateStatus: vi.fn(), estimateFood: vi.fn(), logFoodBatch: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ sessionEpoch: () => 0, LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared", api,
  ApiError: class ApiError extends Error { status: number; isApiResponse: boolean; constructor(status = 0, message = "", _detail?: unknown, isApiResponse = false) { super(message); this.isApiResponse = isApiResponse; this.status = status; } } }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
// Decimal cases use text estimates; the photo-policy matrix lives in AddFoodDialog.policy.test.tsx.
vi.mock("@/lib/featureFlags", () => ({ useOperatorFlag: () => (key: string) => key !== "food_estimate_photo" }));
const food = { id: "food-1", name: "Synthetic oats", serving_qty: 100, serving_unit: "g", brand: null,
  source: "seed", is_custom: false, ...emptyNutrients(), calories: 100, protein_g: 10 };
const label = (key: keyof typeof NUTRIENT_LABELS) => `${NUTRIENT_LABELS[key]} (${NUTRIENT_UNITS[key]})`;
const button = (name: string) => screen.getByRole("button", { name });
function enter(label: string, raw: string) {
  const input = screen.getByLabelText(label) as HTMLInputElement;
  fireEvent.change(input, { target: { value: raw } });
  fireEvent.blur(input);
  expect(input.value).toBe(raw);
  return input;
}
function hint(input: HTMLElement) {
  expect(input.getAttribute("inputmode")).toBe("decimal");
  expect(document.getElementById(input.getAttribute("aria-describedby")!)?.textContent).toBe(DECIMAL_HINT);
}
async function open(tab = "Search") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(<QueryClientProvider client={client}><AddFoodDialog familyId="family-1" memberId="person-1" loggedOn="2026-10-01" /></QueryClientProvider>);
  fireEvent.click(button("Add food"));
  if (tab !== "Search") await userEvent.setup().click(screen.getByRole("tab", { name: tab }));
  return client;
}
async function catalog(barcode = false) {
  await open();
  if (barcode) {
    fireEvent.change(screen.getByPlaceholderText(/barcode/i), { target: { value: "0012345678901" } });
    fireEvent.click(button("Look up"));
  } else {
    fireEvent.change(screen.getByPlaceholderText(/Search foods/), { target: { value: "oats" } });
    fireEvent.click(await screen.findByRole("button", { name: /Synthetic oats/ }));
  }
  await screen.findByLabelText("Amount");
}
async function custom() {
  await open("Custom");
  enter("Food name", "Synthetic lunch");
  fireEvent.click(button("Micronutrients (optional)"));
}
async function savedMeal() {
  await open("Saved");
  fireEvent.click(button("Save a new meal"));
  enter("Meal name", "Synthetic lunch");
  fireEvent.click(button("Show more nutrients"));
}
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-19T08:05:00Z"));
  Object.values(api).forEach((mock) => mock.mockReset().mockResolvedValue({}));
  api.searchFoodCatalog.mockResolvedValue({ items: [food], scope: "full" as const }); api.foodBarcode.mockResolvedValue(food);
  api.listMealPresets.mockResolvedValue([]); api.logFood.mockResolvedValue({ id: "entry-1" });
  api.foodEstimateStatus.mockResolvedValue({ text: true, photo: false }); api.logFoodBatch.mockResolvedValue([]);
});
afterEach(() => { cleanup(); vi.useRealTimers(); });

it("decimal case keys cover the complete nutrient registry", () => {
  expect(new Set(ALL_NUTRIENT_KEYS)).toEqual(new Set(Object.keys(NUTRIENT_LABELS)));
  expect(ALL_NUTRIENT_KEYS).toHaveLength(new Set(ALL_NUTRIENT_KEYS).size);
});

// DECIMAL_FORM_CASE D10.quantity
describe.each([false, true])("catalog/barcode=%s", (barcode) => {
  it.each([...VALID_DECIMAL_FORMS, ["1,5", 1.5] as const])("commaAndDotReachTheRealSave %s", async (raw, amount) => {
    await catalog(barcode); hint(enter("Amount", raw));
    fireEvent.click(button("Add to diary"));
    await waitFor(() => expect(api.logFood).toHaveBeenCalledOnce());
    expect(api.logFood.mock.calls[0][1]).toMatchObject({ member_id: "person-1", logged_on: "2026-10-01", quantity: amount,
      serving_unit: "serving", source: barcode ? "barcode" : "catalog",
      nutrients: { calories: Math.round(100 * amount * 100) / 100, protein_g: Math.round(10 * amount * 100) / 100 } });
    expect(typeof api.logFood.mock.calls[0][1].quantity).toBe("number");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
  it("malformedNonblankBlocksTheRealSave and correction retains selection", async () => {
    await catalog(barcode);
    for (const raw of [...INVALID_DECIMAL_FORMS, "-1", "0", ""]) {
      const field = enter("Amount", raw);
      expect((button("Add to diary") as HTMLButtonElement).disabled).toBe(true);
      if (raw) expect(field.getAttribute("aria-invalid")).toBe("true");
      fireEvent.click(button("Add to diary")); expect(api.logFood).not.toHaveBeenCalled();
    }
    enter("Amount", "1,5"); fireEvent.click(button("Add to diary"));
    await waitFor(() => expect(api.logFood).toHaveBeenCalledOnce());
    expect(api.logFood.mock.calls[0][1].nutrients.calories).toBe(150);
  });
});

// DECIMAL_FORM_CASE D11.quantity
// DECIMAL_FORM_CASE D11.nutrients
// The "Save to my foods" parent. TWIN: AddSupplementDialog.test.tsx,
// Android SupplementCatalogParentRetryTest, iOS SupplementCatalogParentRetryTests.
describe("custom food catalogue parent", () => {
  const parentKey = (n: number) => (api.createCustomFood.mock.calls[n][2] as { idempotencyKey?: string }).idempotencyKey;
  const entryKey = (n: number) => (api.logFood.mock.calls[n][2] as { idempotencyKey?: string }).idempotencyKey;
  const dialog = (familyId: string, memberId = "person-1") =>
    <QueryClientProvider client={client}><AddFoodDialog familyId={familyId} memberId={memberId} loggedOn="2026-10-01" /></QueryClientProvider>;
  let client: QueryClient;
  async function start(familyId = "family-1") {
    client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const view = render(dialog(familyId));
    fireEvent.click(button("Add food"));
    await userEvent.setup().click(screen.getByRole("tab", { name: "Custom" }));
    enter("Food name", "Synthetic lunch");
    fireEvent.click(screen.getByRole("checkbox", { name: "Save to my foods for next time" }));
    return view;
  }

  it("confirms the parent on success and never re-posts it for the same entry's Retry", async () => {
    api.createCustomFood.mockResolvedValue({ id: "item-1" });
    api.logFood.mockRejectedValueOnce(new Error("fixture connection lost")).mockResolvedValue({ id: "entry-1" });
    await start();
    fireEvent.click(button("Add to diary"));
    await screen.findByRole("button", { name: "Retry" });
    fireEvent.click(button("Retry"));
    await waitFor(() => expect(api.logFood).toHaveBeenCalledTimes(2));
    expect(api.createCustomFood).toHaveBeenCalledTimes(1);
    expect(entryKey(1)).toBe(entryKey(0));
  });

  it("marks the parent refused on a definitive 4xx, so the next save mints a new parent key", async () => {
    api.createCustomFood.mockRejectedValueOnce(new ApiError(422, "Check the food name", undefined, true)).mockResolvedValue({ id: "item-1" });
    await start();
    fireEvent.click(button("Add to diary"));
    await waitFor(() => expect(api.createCustomFood).toHaveBeenCalledTimes(1));
    await waitFor(() => expect((button("Add to diary") as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button("Add to diary"));
    await waitFor(() => expect(api.createCustomFood).toHaveBeenCalledTimes(2));
    expect(parentKey(1)).not.toBe(parentKey(0));
  });

  it.each([["family", "family-2", "person-1"], ["person", "family-1", "person-2"]])(
    "a %s switch never reuses the previous parent key (F1 → F2: no 409, no replayed item)", async (_label, familyId, memberId) => {
      api.createCustomFood.mockResolvedValue({ id: "item-1" });
      // The diary child's answer is lost: the F1 attempt stays unsettled with a confirmed parent.
      api.logFood.mockRejectedValueOnce(new Error("fixture connection lost")).mockResolvedValue({ id: "entry-2" });
      const view = await start();
      fireEvent.click(button("Add to diary"));
      await screen.findByRole("button", { name: "Retry" });
      view.rerender(dialog(familyId, memberId));
      await waitFor(() => expect((button("Add to diary") as HTMLButtonElement).disabled).toBe(false));
      fireEvent.click(button("Add to diary"));
      await waitFor(() => expect(api.createCustomFood).toHaveBeenCalledTimes(2));
      expect(api.createCustomFood.mock.calls[1][0]).toBe(familyId);
      expect(parentKey(1)).not.toBe(parentKey(0));
    });
});

describe("custom food", () => {
  // No numeric edit/prefill path: opens with quantity 1 and blank nutrient fields.
  it.each(ALL_NUTRIENT_KEYS)("commaAndDotReachTheRealSave for %s, per-serving catalog and scaled diary", async (key) => {
    for (const [raw, number] of VALID_DECIMAL_FORMS) {
      await custom(); hint(enter(label(key), raw)); enter("Number of servings eaten", "1,5");
      fireEvent.click(screen.getByRole("checkbox", { name: "Save to my foods for next time" }));
      fireEvent.click(button("Add to diary"));
      await waitFor(() => expect(api.logFood).toHaveBeenCalledOnce());
      expect(api.createCustomFood.mock.calls[0][1]).toMatchObject({ serving_qty: 1, serving_unit: "g", [key]: number });
      expect(api.logFood.mock.calls[0][1]).toMatchObject({ quantity: 1.5, serving_unit: "g", nutrients: { [key]: Math.round(number * 1.5 * 100) / 100 } });
      cleanup(); api.logFood.mockClear(); api.createCustomFood.mockClear();
    }
  });
  it.each(ALL_NUTRIENT_KEYS)("malformedNonblankBlocksTheRealSave before either write: %s", async (key) => {
    await custom(); enter("Number of servings eaten", "1,5");
    fireEvent.click(screen.getByRole("checkbox", { name: "Save to my foods for next time" }));
    for (const raw of [...INVALID_DECIMAL_FORMS, "-1"]) {
      expect(enter(label(key), raw).getAttribute("aria-invalid")).toBe("true");
      fireEvent.click(button("Add to diary"));
      expect(api.createCustomFood).not.toHaveBeenCalled(); expect(api.logFood).not.toHaveBeenCalled();
    }
    enter(label(key), "6,2"); fireEvent.click(button("Add to diary"));
    await waitFor(() => expect(api.logFood).toHaveBeenCalledOnce());
    expect(api.logFood.mock.calls[0][1].nutrients[key]).toBe(9.3);
  });
  it("quantity runs every grammar vector; blankKeepsExistingMeaning and reopen resets", async () => {
    for (const [raw, number] of VALID_DECIMAL_FORMS) {
      await custom(); hint(enter("Number of servings eaten", raw));
      fireEvent.click(button("Add to diary")); await waitFor(() => expect(api.logFood).toHaveBeenCalledOnce());
      expect(api.logFood.mock.calls[0][1]).toMatchObject({ quantity: number, nutrients: emptyNutrients() });
      cleanup(); api.logFood.mockClear();
    }
    await custom();
    for (const raw of [...INVALID_DECIMAL_FORMS, "", "0", "-1"]) {
      enter("Number of servings eaten", raw); fireEvent.click(button("Add to diary")); expect(api.logFood).not.toHaveBeenCalled();
    }
    cleanup(); await custom(); expect((screen.getByLabelText("Number of servings eaten") as HTMLInputElement).value).toBe("1");
  });
  it("keeps the validated quantity and unit while catalog saving awaits", async () => {
    let release!: () => void;
    api.createCustomFood.mockImplementation(() => new Promise<{ id: string }>((resolve) => { release = () => resolve({ id: "catalog-food-1" }); }));
    await custom(); enter("Number of servings eaten", "1,5"); enter("Calories (kcal)", "6,2");
    fireEvent.click(screen.getByRole("checkbox", { name: "Save to my foods for next time" }));
    fireEvent.click(button("Add to diary")); await waitFor(() => expect(api.createCustomFood).toHaveBeenCalledOnce());
    expect((screen.getByLabelText("Number of servings eaten").closest("fieldset") as HTMLFieldSetElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Serving unit"), { target: { value: "oz" } });
    await act(async () => release()); await waitFor(() => expect(api.logFood).toHaveBeenCalledOnce());
    expect(api.logFood.mock.calls[0][1]).toMatchObject({ quantity: 1.5, serving_unit: "g", nutrients: { calories: 9.3 } });
  });
});

// DECIMAL_FORM_CASE D12.nutrients
describe("saved meals", () => {
  // The existing web form exposes ten nutrients, native exposes four. No new editors here.
  it.each(NUTRIENT_KEYS)("commaAndDotReachTheRealSave and blankKeepsExistingMeaning: %s", async (key) => {
    for (const [raw, number] of VALID_DECIMAL_FORMS) {
      await savedMeal(); hint(enter(label(key), raw)); fireEvent.click(button("Save meal"));
      await waitFor(() => expect(api.createMealPreset).toHaveBeenCalledOnce());
      expect(api.createMealPreset.mock.calls[0][1]).toMatchObject({ name: "Synthetic lunch", nutrients: { [key]: number } });
      for (const other of NUTRIENT_KEYS.filter((k) => k !== key)) expect(api.createMealPreset.mock.calls[0][1].nutrients[other]).toBe(0);
      cleanup(); api.createMealPreset.mockClear();
    }
  });
  it.each(NUTRIENT_KEYS)("malformedNonblankBlocksTheRealSave: %s", async (key) => {
    await savedMeal();
    for (const raw of [...INVALID_DECIMAL_FORMS, "-1"]) {
      expect(enter(label(key), raw).getAttribute("aria-invalid")).toBe("true");
      fireEvent.click(button("Save meal")); expect(api.createMealPreset).not.toHaveBeenCalled();
    }
    enter(label(key), "6,2"); fireEvent.click(button("Save meal"));
    await waitFor(() => expect(api.createMealPreset).toHaveBeenCalledOnce());
  });
  it("quick log sends the saved preset identity without a decimal editor", async () => {
    api.listMealPresets.mockResolvedValue([{ id: "preset", name: "Synthetic meal", meal: "breakfast", nutrients: food }]);
    await open("Saved"); fireEvent.click(await screen.findByRole("button", { name: "Log" }));
    await waitFor(() => expect(api.logMealPreset).toHaveBeenCalledOnce());
    expect(api.logMealPreset.mock.calls[0].slice(0, 3)).toEqual(["family-1", "preset", { member_id: "person-1", logged_on: "2026-10-01", meal: "breakfast" }]);
  });
  // One retained attempt per saved meal (each has its
  // own endpoint). A lost Oats log never swallows Soup's tap; tapping Oats again shows Oats' own
  // attempt, whose Retry resends Oats' key.
  // TWIN: Android NutritionInlineRetryTest.eachSavedMealOwnsItsAttemptSoARefusalNeverSwallowsAnotherMealsTap;
  // iOS CreateSubmitStoreTests.testEachSavedMealOwnsItsAttempt.
  it("eachSavedMealOwnsItsAttemptAndAnotherMealIsNeverSwallowed", async () => {
    api.listMealPresets.mockResolvedValue([
      { id: "p-oats", name: "Oats", meal: "breakfast", nutrients: food },
      { id: "p-soup", name: "Soup", meal: "lunch", nutrients: food },
    ]);
    // Oats' answer is lost (unknown, locked), then Soup's (so the sheet stays open); Oats' Retry answers.
    api.logMealPreset.mockRejectedValueOnce(new Error("fixture connection lost"))
      .mockRejectedValueOnce(new Error("fixture connection lost")).mockResolvedValue({});
    await open("Saved");
    await screen.findByText("Soup");
    const logs = () => screen.getAllByRole("button", { name: "Log" }) as HTMLButtonElement[];
    const key = (n: number) => (api.logMealPreset.mock.calls[n][3] as { idempotencyKey?: string } | undefined)?.idempotencyKey;
    fireEvent.click(logs()[0]);
    await waitFor(() => expect(api.logMealPreset).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(logs()[0].disabled).toBe(true));
    // Another meal's Log is not locked by Oats' unresolved attempt, and its tap is sent.
    await waitFor(() => expect(logs()[1].disabled).toBe(false));
    fireEvent.click(logs()[1]);
    await waitFor(() => expect(api.logMealPreset).toHaveBeenCalledTimes(2));
    expect(api.logMealPreset.mock.calls[1][1]).toBe("p-soup");
    expect(key(1)).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(key(1)).not.toBe(key(0));
    await waitFor(() => expect(logs()[1].disabled).toBe(true));
    // Oats again brings back its own attempt (no new send); Retry resends Oats' key.
    await waitFor(() => expect(logs()[0].disabled).toBe(false));
    fireEvent.click(logs()[0]);
    await waitFor(() => expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy());
    expect(api.logMealPreset).toHaveBeenCalledTimes(2);
    expect(logs()[0].disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.logMealPreset).toHaveBeenCalledTimes(3));
    expect(api.logMealPreset.mock.calls[2][1]).toBe("p-oats");
    expect(key(2)).toBe(key(0));
  });
  it("asks before closing while another saved meal's log waits for its answer", async () => {
    api.listMealPresets.mockResolvedValue([
      { id: "p-oats", name: "Oats", meal: "breakfast", nutrients: food },
      { id: "p-soup", name: "Soup", meal: "lunch", nutrients: food },
    ]);
    api.logMealPreset.mockRejectedValueOnce(new Error("fixture connection lost"))
      .mockRejectedValueOnce(new ApiError(403, "refused", undefined, true));
    await open("Saved");
    await screen.findByText("Soup");
    const logs = () => screen.getAllByRole("button", { name: "Log" }) as HTMLButtonElement[];
    fireEvent.click(logs()[0]);
    await waitFor(() => expect(logs()[1].disabled).toBe(false));
    await screen.findByRole("button", { name: "Retry" });
    fireEvent.click(logs()[1]);
    await waitFor(() => expect(api.logMealPreset).toHaveBeenCalledTimes(2));
    await screen.findByText(/Couldn't save this entry/);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    fireEvent.click(await screen.findByRole("button", { name: "Keep editing" }));
    // Oats' own unconfirmed log is on screen again.
    expect(screen.getByText(/couldn't confirm whether this was saved/)).toBeTruthy();
    expect(logs()[0].disabled).toBe(true);
  });
});

// DECIMAL_FORM_CASE D13.quantity
// DECIMAL_FORM_CASE D13.nutrients
// D13 is read-only on web: preserve original numeric values through remove/confirm.
it("estimate confirmation preserves tiny quantity and hidden micronutrients", async () => {
  const nutrients = Object.fromEntries(ALL_NUTRIENT_KEYS.map((key) => [key, 1e-7]));
  const row = { name: "Synthetic oats", raw_text: "oats", quantity: 1e-7, serving_unit: "g", nutrients, source: "text_estimate", confidence: 0.8 };
  api.estimateFood.mockResolvedValue({ items: [row, { ...row, name: "Remove me" }] });
  await open("Estimate"); enter("Describe what you ate", "Synthetic oats"); fireEvent.click(button("Estimate"));
  fireEvent.click(await screen.findByRole("button", { name: "Remove Remove me" }));
  expect(screen.queryByLabelText("Amount")).toBeNull();
  fireEvent.click(button("Save 1 item")); await waitFor(() => expect(api.logFoodBatch).toHaveBeenCalledOnce());
  expect(api.logFoodBatch.mock.calls[0][1]).toMatchObject({ member_id: "person-1", entries: [{ quantity: 1e-7, nutrients }] });
});

// A committed batch whose answer was lost keeps its proposal frozen. Retry sends
// the original key/body even after the live day and meal defaults change, and the 200 marker
// refreshes the CAPTURED day without inserting the proposal as saved rows.
it("retries a lost estimate batch with its original key, day and meal", async () => {
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const row = { raw_text: "oats", quantity: 1, serving_unit: "serving", nutrients: food, source: "text_estimate", confidence: 0.8 };
  api.estimateFood.mockResolvedValue({ items: [{ ...row, name: "Synthetic oats" }, { ...row, raw_text: "milk", name: "Synthetic milk" }] });
  api.logFoodBatch.mockRejectedValueOnce(new TypeError("Fictional response lost after commit"))
    .mockResolvedValue({ id: "person-1", idempotent_replay: true });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const captured = ["nutrition", "family-1", "person-1", "day", "2026-10-16"];
  const read = vi.fn().mockResolvedValue([]);
  const stop = new QueryObserver(client, { queryKey: captured, queryFn: read, staleTime: Infinity }).subscribe(() => {});
  const view = (day: string, meal: "lunch" | "dinner") => <QueryClientProvider client={client}>
    <AddFoodDialog familyId="family-1" memberId="person-1" loggedOn={day} defaultMeal={meal} /></QueryClientProvider>;
  try {
    const { rerender } = render(view("2026-10-16", "lunch"));
    await waitFor(() => expect(read).toHaveBeenCalledOnce());
    fireEvent.click(button("Add food"));
    await userEvent.setup().click(screen.getByRole("tab", { name: "Estimate" }));
    enter("Describe what you ate", "Synthetic oats and milk"); fireEvent.click(button("Estimate"));
    fireEvent.click(await screen.findByRole("button", { name: "Save 2 items" }));
    await waitFor(() => expect(api.logFoodBatch).toHaveBeenCalledOnce());
    expect((await screen.findByRole("alert")).textContent).toContain("We couldn't confirm whether this was saved. Your details are still here.");
    expect(screen.getByRole("button", { name: "Save 2 items" }).matches(":disabled")).toBe(true);
    expect(screen.getByText("Synthetic milk")).toBeTruthy();
    rerender(view("2026-10-17", "dinner"));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.logFoodBatch).toHaveBeenCalledTimes(2));
    const [first, second] = api.logFoodBatch.mock.calls;
    expect(second).toEqual(first);
    expect(first[1]).toMatchObject({ member_id: "person-1", logged_on: "2026-10-16", meal: "lunch",
      entries: [expect.objectContaining({ name: "Synthetic oats" }), expect.objectContaining({ name: "Synthetic milk" })] });
    expect(first[2]?.idempotencyKey).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    expect(client.getQueryData(captured)).toEqual([]);
  } finally { stop(); client.clear(); }
});

it("acknowledges a batch replay without treating the marker as food rows", async () => {
  const row = { name: "Synthetic oats", raw_text: "oats", quantity: 1, serving_unit: "g", nutrients: food, source: "text_estimate", confidence: 0.8 };
  api.estimateFood.mockResolvedValue({ items: [row] });
  api.logFoodBatch.mockResolvedValue({ id: "person-1", idempotent_replay: true });
  await open("Estimate"); enter("Describe what you ate", "Synthetic oats"); fireEvent.click(button("Estimate"));
  fireEvent.click(await screen.findByRole("button", { name: "Save 1 item" }));
  await waitFor(() => expect(api.logFoodBatch).toHaveBeenCalledOnce());
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});


it.each([false, true].flatMap(replay => ["range", "day", "recents"].map(shape => [replay, shape] as const)))("refreshes the submitted day and keeps acknowledgement separate from a read failure (replay=%s, shape=%s)", async (replay, shape) => {
  const row = { name: "Synthetic oats", raw_text: "oats", quantity: 1, serving_unit: "g", nutrients: food, source: "text_estimate", confidence: 0.8 };
  api.estimateFood.mockResolvedValue({ items: [row] });
  api.logFoodBatch.mockResolvedValue({ id: "person-1", idempotent_replay: true });
  api.logFoodBatch.mockResolvedValue(replay ? { id: "person-1", idempotent_replay: true } : [{ ...row, id: "new-row", member_id: "person-1", logged_on: "2026-10-01" }]);
  const client = await open("Estimate");
  const unrelated = ["nutrition", "family-1", "person-1", "2026-10-02", "2026-10-02"];
  client.setQueryData(unrelated, []);
  const key = ["nutrition", "family-1", "person-1", ...(shape === "day" ? ["day", "2026-10-01"] : shape === "recents" ? ["recents", "2026-09-18", "2026-10-01"] : ["2026-09-18", "2026-10-01"])];
  client.setQueryData(key, [{ id: "original" }]);
  const read = vi.fn().mockRejectedValue(new Error("read unavailable"));
  const observer = new QueryObserver(client, { queryKey: key, queryFn: read, staleTime: Infinity, retry: false });
  const stop = observer.subscribe(() => {});
  try {
    enter("Describe what you ate", "Synthetic oats"); fireEvent.click(button("Estimate"));
    fireEvent.click(await screen.findByRole("button", { name: "Save 1 item" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(read).toHaveBeenCalledOnce());
    expect(client.getQueryState(key)?.status).toBe("error");
    expect(client.getQueryData(key)).toEqual(replay ? [{ id: "original" }] : [expect.objectContaining({ id: "new-row" }), { id: "original" }]);
    expect(client.getQueryData(unrelated)).toEqual([]);
    expect(api.logFoodBatch).toHaveBeenCalledOnce();
  } finally { stop(); client.clear(); }
});

// The photo's uploader hasn't agreed to external AI; the caller's consent prompt can't fix that.
it("shows the uploader-consent sentence and never the consent prompt", async () => {
  api.estimateFood.mockRejectedValue(new ApiError(409, "ai_photo_uploader_consent_required"));
  await open("Estimate"); enter("Describe what you ate", "Synthetic oats"); fireEvent.click(button("Estimate"));
  expect(await screen.findByText("The person who added this photo hasn't agreed to send photos to the AI service. They can turn it on in their own settings, or describe the meal instead.")).toBeTruthy();
  expect(screen.queryByText(/Send this photo to/)).toBeNull();
});
