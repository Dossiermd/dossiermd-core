import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoUnit, withApp } from "../../.storybook/withApp";
import { NutrientSources } from "./NutrientSources";
import { emptyNutrients } from "@/lib/nutrition";
import type { NutrientTargets } from "@/lib/nutrition";
import type { Schemas } from "@/lib/schema";
import type { Nutrients } from "@/lib/types";

// Two micronutrients below target and declared (a food or supplement reported a non-zero
// amount for them) — the state that makes the section render at all: `lowNutrients` excludes
// anything untracked, so a fresh install with no micro data renders nothing here.
const targets: NutrientTargets = { calcium_mg: 1000, iron_mg: 18 };
const values: Nutrients = { ...emptyNutrients(), calcium_mg: 300, iron_mg: 4 };
const declared = (k: keyof Nutrients) => k === "calcium_mg" || k === "iron_mg";

// Seeds the food-source query for calcium at the exact key `FoodSources` reads, so clicking
// the chip resolves instantly from cache instead of hitting the network.
const decorate = (calciumSources: Schemas["NutrientSourceOut"][]): Decorator =>
  withApp((qc) => {
    qc.setQueryData(["nutrient-sources", demoUnit.id, "calcium_mg"], calciumSources);
  });

const meta = {
  title: "Nutrition/NutrientSources",
  component: NutrientSources,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
  args: {
    familyId: demoUnit.id,
    values,
    targets,
    declared,
  },
} satisfies Meta<typeof NutrientSources>;

export default meta;
type Story = StoryObj<typeof meta>;

/**
 * The default install: the food catalog carries no USDA food-source data (zero rows until an
 * operator runs `import-usda`), so clicking a gap chip reveals nothing beneath it — Tier 2
 * self-hides rather than rendering an empty panel or a spinner. The gap summary and chips
 * (Tier 1, pure client math over data already on screen) still render.
 */
export const GapSummaryOnly: Story = {
  decorators: [decorate([])],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText(/you're low on 2 nutrients/i)).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: /calcium/i }));
    // No USDA data for calcium -> no food-source panel appears at all.
    expect(canvas.queryByText(/foods commonly high in/i)).not.toBeInTheDocument();
  },
};

/** An operator has run `import-usda`: clicking a gap chip reveals foods that are a rich
 *  source of that nutrient, stated per 100 g — never framed as what to eat. */
export const WithFoodSources: Story = {
  decorators: [
    decorate([
      { name: "Parmesan cheese", per_100g: 1184 },
      { name: "Sardines, canned", per_100g: 382 },
      { name: "Collard greens, cooked", per_100g: 232 },
    ]),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: /calcium/i }));
    await expect(canvas.findByText(/foods commonly high in calcium/i)).resolves.toBeVisible();
    await expect(canvas.getByText("Parmesan cheese")).toBeVisible();
  },
};
