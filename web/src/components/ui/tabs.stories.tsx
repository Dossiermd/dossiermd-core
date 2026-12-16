import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./tabs";

const meta = {
  title: "UI/Tabs",
  component: Tabs,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
  decorators: [
    (Story) => (
      <div className="w-96">
        <Story />
      </div>
    ),
  ],
} satisfies Meta<typeof Tabs>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The person-page pattern: a segmented tab bar switching between health domains.
 * Content is inline (not portaled), so it's queried from the story canvas. */
export const Default: Story = {
  render: () => (
    <Tabs defaultValue="records">
      <TabsList>
        <TabsTrigger value="records">Records</TabsTrigger>
        <TabsTrigger value="measurements">Measurements</TabsTrigger>
        <TabsTrigger value="documents">Documents</TabsTrigger>
      </TabsList>
      <TabsContent value="records">
        <p className="text-sm text-muted-foreground">
          Diagnoses, procedures, and visits for this person.
        </p>
      </TabsContent>
      <TabsContent value="measurements">
        <p className="text-sm text-muted-foreground">
          Weight, blood pressure, and glucose readings over time.
        </p>
      </TabsContent>
      <TabsContent value="documents">
        <p className="text-sm text-muted-foreground">
          Uploaded reports, scans, and lab PDFs.
        </p>
      </TabsContent>
    </Tabs>
  ),
};

/** Two tabs, minimal — the simplest real usage. */
export const TwoTabs: Story = {
  render: () => (
    <Tabs defaultValue="upcoming">
      <TabsList>
        <TabsTrigger value="upcoming">Upcoming</TabsTrigger>
        <TabsTrigger value="past">Past</TabsTrigger>
      </TabsList>
      <TabsContent value="upcoming">
        <p className="text-sm text-muted-foreground">Appointments and tests still to come.</p>
      </TabsContent>
      <TabsContent value="past">
        <p className="text-sm text-muted-foreground">Completed, cancelled, or missed events.</p>
      </TabsContent>
    </Tabs>
  ),
};

/** Interaction test: clicking the second tab reveals its panel (inline, so within canvas). */
export const SwitchesTab: Story = {
  render: Default.render,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText(/diagnoses, procedures/i)).toBeVisible();
    await userEvent.click(canvas.getByRole("tab", { name: /measurements/i }));
    await expect(canvas.getByText(/glucose readings over time/i)).toBeVisible();
  },
};
