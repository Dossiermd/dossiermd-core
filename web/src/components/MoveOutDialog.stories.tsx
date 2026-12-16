import type { Meta, StoryObj } from "@storybook/react";
import { RetentionChooser } from "./RetentionChooser";

// The retention chooser is the reusable heart of MoveOutDialog's "what stays in this family?"
// step (and, from Stage 3, GraduateDialog's) — a controlled value/onChange pair with no
// providers/network, so we exercise it directly with each retention choice. Selecting a purge
// mode (placeholder / placeholder_hereditary) reveals a warning the default full_copy choice
// doesn't show.
const meta = {
  title: "Shared/Retention chooser",
  component: RetentionChooser,
  tags: ["autodocs"],
} satisfies Meta<typeof RetentionChooser>;

export default meta;
type Story = StoryObj<typeof meta>;

const noop = () => {};

/** Default choice — the old family keeps a full copy of everything, so no warning shows. */
export const FullCopy: Story = {
  args: {
    value: "full_copy",
    onChange: noop,
  },
};

/** Basic profile only — a purge mode, so the "medical data will be removed" warning shows. */
export const PlaceholderOnly: Story = {
  args: {
    value: "placeholder",
    onChange: noop,
  },
};

/** Basic profile + hereditary conditions — same warning, a different retained scope. */
export const PlaceholderHereditary: Story = {
  args: {
    value: "placeholder_hereditary",
    onChange: noop,
  },
};
