import { fireEvent, screen } from "@testing-library/react";
import { AddFoodDialog } from "@/components/AddFoodDialog";
import { emptyNutrients } from "@/lib/nutrition";
import { click, createRenderedCase, familyPath, input } from "./createRetrySupport";
import type { CreateRetryCase } from "./createRetryCases";

const group = "tracking" as const;
const day = "2026-10-16";
const nutrients = { ...emptyNutrients(), calories: 210, protein_g: 12, carbs_g: 20, fat_g: 9 };
const food = { id: "food-1", name: "Fictional oats", brand: "Fictional café 🌱", serving_qty: 100,
  serving_unit: "g", is_custom: true, ...nutrients };
const preset = { id: "meal-1", name: "Fictional breakfast", meal: "breakfast", items: "Fictional oats",
  nutrients, member_id: null };
const entry = { id: "saved-food", member_id: "m1", logged_on: day, meal: "lunch", name: food.name,
  brand: food.brand, quantity: 1.5, serving_unit: "serving", nutrients, source: "manual" };
const reads = { [`${familyPath}/food-catalog`]: [food], [`${familyPath}/meal-presets`]: [preset],
  [`${familyPath}/food-entries`]: [], [`${familyPath}/food-estimate/status`]: { photo: false, description: true },
  "/api/feature-flags": { food_estimate_photo: false } };
const view = (changed: boolean) => <AddFoodDialog familyId="f1" memberId="m1" loggedOn={day}
  defaultMeal={changed ? "dinner" : "lunch"} />;
async function tab(name: string) {
  await click("Add food");
  fireEvent.mouseDown(screen.getByRole("tab", { name }), { button: 0, ctrlKey: false });
  fireEvent.click(screen.getByRole("tab", { name }));
}

export const createRetryFoodCases: CreateRetryCase[] = [
  createRenderedCase({
    id: "web:web/src/components/AddFoodDialog.tsx:AddFoodDialog:logFood:1", group,
    path: `${familyPath}/food-entries`, fullReplay: false, reads, view,
    async fill() {
      await click("Add food");
      fireEvent.change(screen.getByPlaceholderText("Search foods (e.g. banana, chicken)…"), { target: { value: "Fictional oats" } });
      await click(/Fictional oats Fictional café/);
      input("Amount", "1.5");
    },
    submit: () => click("Add to diary"), result: (body) => ({ ...entry, ...body as object }),
  }),
  createRenderedCase({
    id: "web:web/src/components/AddFoodDialog.tsx:AddFoodDialog:logFoodBatch:1", group,
    path: `${familyPath}/food-entries/batch`, reads, view,
    responses: { [`POST ${familyPath}/food-estimate`]: { ai_disclosure: "Fictional estimate for review", items: [
      { raw_text: "oats", name: "Fictional oats", quantity: 1, serving_unit: "serving", nutrients, source: "estimate", confidence: 0.9 },
      { raw_text: "milk", name: "Fictional milk", quantity: 1, serving_unit: "serving", nutrients, source: "estimate", confidence: 0.8 },
    ] } },
    async fill() {
      await tab("Estimate");
      input("Describe what you ate", "Fictional oats and milk, café 🌱");
      await click("Estimate");
      await screen.findByRole("button", { name: "Save 2 items" });
    },
    submit: () => click("Save 2 items"),
    result: () => [{ ...entry, id: "saved-oats" }, { ...entry, id: "saved-milk", name: "Fictional milk" }],
    replayResult: () => ({ id: "m1", idempotent_replay: true }),
    replayStatus: 200,
    expectedSavedResources: 2,
    draft: () => screen.getAllByRole("listitem").map((row) => row.textContent),
  }),
  createRenderedCase({
    id: "web:web/src/components/AddFoodDialog.tsx:CustomTab:createCustomFood:1", group,
    path: `${familyPath}/food-catalog`, reads, view,
    // The actual current custom-tab continuation logs after a failed catalogue save. Serving
    // that second real write lets the regression expose the lost editor/inline recovery.
    responses: { [`POST ${familyPath}/food-entries`]: entry },
    expectedAuxiliaryWrites: { [`POST ${familyPath}/food-entries`]: 1 },
    async fill() {
      await tab("Custom");
      input("Food name", "Fictional café 🌱");
      input("Brand (optional)", "Fictional brand");
      input("Serving unit", "serving");
      input("Calories (kcal)", "210");
      input("Protein (g)", "12");
      input("Number of servings eaten", "1.5");
      fireEvent.click(screen.getByRole("checkbox", { name: "Save to my foods for next time" }));
    },
    submit: () => click("Add to diary"), result: (body) => ({ ...food, ...body as object, id: "saved-catalog-food" }),
  }),
  createRenderedCase({
    id: "web:web/src/components/AddFoodDialog.tsx:SavedMealsTab:logMealPreset:1", group,
    path: `${familyPath}/meal-presets/meal-1/log`, fullReplay: false, reads, view,
    async fill() { await tab("Saved"); await screen.findByText("Fictional breakfast"); },
    submit: () => click("Log"), result: () => entry,
    draft: () => screen.getByText("Fictional breakfast").closest("div")?.textContent,
  }),
  createRenderedCase({
    id: "web:web/src/components/AddFoodDialog.tsx:SaveMealForm:createMealPreset:1", group,
    path: `${familyPath}/meal-presets`, reads, view,
    async fill() {
      await tab("Saved");
      await click("Save a new meal");
      input("Meal name", "Fictional café 🌱");
      input("What's in it (optional)", "Fictional oats and milk");
      input("Calories (kcal)", "210");
      input("Protein (g)", "12");
      input("Default meal", "breakfast");
    },
    submit: () => click("Save meal"), result: (body) => ({ ...preset, ...body as object, id: "saved-meal" }),
  }),
];
