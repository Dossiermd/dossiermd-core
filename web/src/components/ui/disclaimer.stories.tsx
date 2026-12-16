import type { Meta, StoryObj } from "@storybook/react";
import { LAB_DISCLAIMER } from "@/lib/labs";
import { MedicalDisclaimer } from "./disclaimer";

const meta = {
  title: "UI/MedicalDisclaimer",
  component: MedicalDisclaimer,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
  decorators: [
    (Story) => (
      <div className="max-w-md">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof MedicalDisclaimer>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Default: the canonical one-liner reused on every interpretive surface (lab flags,
 * BP/BMI categories, hereditary risk, analytics). Never hand-roll a disclaimer line. */
export const Default: Story = {};

/** Surface-specific copy via children — e.g. under a lab result flag. */
export const CustomCopy: Story = {
  args: {
    children: LAB_DISCLAIMER,
  },
};

/** In context: an interpretive card that ends with the shared notice. */
export const InContext: Story = {
  render: (args) => (
    <div className="rounded-lg border p-4">
      <p className="text-sm font-medium">Blood pressure: Stage 1 hypertension</p>
      <p className="text-sm text-muted-foreground">
        128/82 mmHg — above the normal range on the ACC/AHA scale.
      </p>
      <MedicalDisclaimer {...args} />
    </div>
  ),
};
