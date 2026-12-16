import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { NutrientGrid } from "./NutrientGrid";
import { emptyNutrients, MICRONUTRIENT_KEYS, SECONDARY_MACRO_KEYS } from "@/lib/nutrition";
import type { NutrientTargets } from "@/lib/nutrition";
import type { Nutrients } from "@/lib/types";

const targets: NutrientTargets = {
  saturated_fat_g: 20,
  fiber_g: 30,
  sugar_g: 50,
  sodium_mg: 2300,
  cholesterol_mg: 300,
  potassium_mg: 3500,
  vitamin_a_ug: 900,
  vitamin_c_mg: 90,
  vitamin_d_iu: 600,
  vitamin_b12_ug: 2.4,
  folate_ug: 400,
  iron_mg: 18,
  calcium_mg: 1000,
  magnesium_mg: 400,
  zinc_mg: 11,
};

// A day exercising every status colour at once: two limit macros pass (saturated fat,
// cholesterol), one blows past its limit (sugar); fibre is low, potassium partial; two
// micronutrients happen to be declared (vitamin A near target, vitamin C partial) while the
// rest sit untracked, same as most days on this catalog.
const mixedDeclaredKeys = new Set<keyof Nutrients>([
  "saturated_fat_g",
  "fiber_g",
  "sugar_g",
  "sodium_mg",
  "cholesterol_mg",
  "potassium_mg",
  "vitamin_a_ug",
  "vitamin_c_mg",
]);
const mixedValues: Nutrients = {
  ...emptyNutrients(),
  saturated_fat_g: 14, // under the limit -> met
  fiber_g: 12, // 40% of target -> low
  sugar_g: 62, // over the limit -> over
  sodium_mg: 1900, // under the limit -> met
  cholesterol_mg: 210, // under the limit -> met
  potassium_mg: 2100, // 60% of target -> partial
  vitamin_a_ug: 820, // 91% of target -> met
  vitamin_c_mg: 60, // 67% of target -> partial
};
const mixedDeclared = (k: keyof Nutrients) => mixedDeclaredKeys.has(k);

const meta = {
  title: "Nutrition/NutrientGrid",
  component: NutrientGrid,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
  args: {
    view: "cards",
    values: mixedValues,
    targets,
    declared: mixedDeclared,
  },
  decorators: [
    (Story) => (
      <div className="max-w-lg">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof NutrientGrid>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The default rendering: a tile grid, over/met/partial/low/untracked all represented. */
export const Cards: Story = {};

/** The same day as a compact row list — what PersonPage pins, and what a user can switch to
 *  from the Nutrients card's own toggle. */
export const List: Story = {
  args: { view: "list" },
};

/** The fresh-install default: the food catalog carries NO micronutrient data until an
 *  operator runs a USDA import, so every vitamin/mineral renders "Not tracked" while the
 *  secondary macros (which the catalog always has) show real numbers. This must read as
 *  deliberate, not broken. */
export const NoMicroData: Story = {
  args: {
    values: {
      ...emptyNutrients(),
      saturated_fat_g: 16,
      fiber_g: 22,
      sugar_g: 38,
      sodium_mg: 2100,
      cholesterol_mg: 180,
      potassium_mg: 2800,
    },
    declared: (k) => SECONDARY_MACRO_KEYS.includes(k),
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // Every one of the 9 vitamins/minerals reads "Not tracked" — none are silently 0%.
    const untracked = await canvas.findAllByText("Not tracked");
    expect(untracked).toHaveLength(MICRONUTRIENT_KEYS.length);
  },
};
