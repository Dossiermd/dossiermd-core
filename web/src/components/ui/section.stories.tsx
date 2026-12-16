import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { useState } from "react";
import {
  ActionLink,
  DividedList,
  Dot,
  ListRow,
  SectionCard,
  Segmented,
  StatusPill,
} from "./section";

const meta = {
  title: "UI/SectionCard",
  component: SectionCard,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
  args: {
    label: "Today's medications",
    children: (
      <p className="text-sm text-muted-foreground">
        Metformin, Lisinopril and two supplements are due before this evening.
      </p>
    ),
  },
  decorators: [
    (Story) => (
      <div className="w-80">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof SectionCard>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The canonical content card: uppercase eyebrow label + body. */
export const Default: Story = {};

/** A card with a trailing text action (the design's "View all" pattern). */
export const WithAction: Story = {
  args: {
    label: "Recent readings",
    action: <ActionLink>View all</ActionLink>,
    children: (
      <p className="text-sm text-muted-foreground">
        Blood glucose 5.4 mmol/L · Blood pressure 118/76 · Weight 71.2 kg
      </p>
    ),
  },
};

/** StatusPill has no tone prop — the caller passes tinted utility classes, so one markup
 * serves every state ("Overdue", "Severe", "Up to date"). */
export const Pills: Story = {
  render: () => (
    <div className="flex flex-wrap items-center gap-2">
      <StatusPill className="bg-clay-tint text-clay">Overdue</StatusPill>
      <StatusPill className="bg-ochre-tint text-ochre">Due today</StatusPill>
      <StatusPill className="bg-sage-tint text-sage">Up to date</StatusPill>
      <StatusPill className="bg-muted text-muted-foreground">Inactive</StatusPill>
    </div>
  ),
};

/** ListRow items inside a DividedList — the shared hairline-separated list pattern. */
export const List: Story = {
  render: () => (
    <SectionCard label="Supplement stack">
      <DividedList>
        <ListRow
          leading={<Dot tone="teal" />}
          title="Vitamin D3"
          subtitle="2000 IU · with breakfast"
          trailing={<StatusPill className="bg-sage-tint text-sage">Taken</StatusPill>}
        />
        <ListRow
          leading={<Dot tone="ochre" />}
          title="Magnesium glycinate"
          subtitle="400 mg · bedtime"
          trailing={<StatusPill className="bg-ochre-tint text-ochre">Due</StatusPill>}
        />
        <ListRow
          leading={<Dot tone="clay" />}
          title="Omega-3"
          subtitle="1000 mg · with dinner"
          trailing={<StatusPill className="bg-clay-tint text-clay">Missed</StatusPill>}
        />
      </DividedList>
    </SectionCard>
  ),
};

/** A controlled Segmented (pill) control — the trend-window selector used across charts. */
export const SegmentedControl: Story = {
  render: () => {
    const [range, setRange] = useState<"Day" | "Week" | "Month">("Day");
    return (
      <div className="space-y-3">
        <Segmented
          options={[
            { value: "Day", label: "Day" },
            { value: "Week", label: "Week" },
            { value: "Month", label: "Month" },
          ]}
          value={range}
          onChange={setRange}
        />
        <p className="text-sm text-muted-foreground">Showing the last {range.toLowerCase()}.</p>
      </div>
    );
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const week = canvas.getByRole("tab", { name: "Week" });
    await expect(week).toHaveAttribute("aria-selected", "false");
    await userEvent.click(week);
    await expect(week).toHaveAttribute("aria-selected", "true");
    await expect(canvas.getByText(/last week/i)).toBeVisible();
  },
};
