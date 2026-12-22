import type { Meta, StoryObj } from "@storybook/react";
import { expect, fn, userEvent, within } from "storybook/test";
import { HeartPulse } from "lucide-react";
import { Button } from "./button";
import { BlurredPreview, EmptyState, LoadError, LoadingScreen, PageSkeleton, Spinner } from "./feedback";

// The file exports several feedback primitives (Spinner, LoadingScreen, EmptyState,
// BlurredPreview). EmptyState is the richest / prop-typed one, so meta.component points at
// it; the other exports each get their own story via a custom `render`.
const meta = {
  title: "UI/Feedback",
  component: EmptyState,
  tags: ["autodocs"],
  parameters: { layout: "padded" },
  args: {
    title: "No measurements yet",
    description: "Readings you log for this person will show up here.",
  },
} satisfies Meta<typeof EmptyState>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Standalone spinner (announced) beside a decorative one (used next to its own label text). */
export const Loading: Story = {
  render: () => (
    <div className="flex items-center gap-6">
      <Spinner />
      <span className="flex items-center gap-2 text-sm text-muted-foreground">
        <Spinner decorative className="size-4" />
        Saving…
      </span>
    </div>
  ),
};

/** The full-section loading placeholder shown while a page's data is in flight. */
export const FullScreen: Story = {
  render: () => <LoadingScreen label="Loading your family…" />,
};

/** The empty-state card: icon + heading + description + a call-to-action button. */
export const Empty: Story = {
  args: {
    icon: <HeartPulse />,
    action: <Button onClick={fn()}>Log a reading</Button>,
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("heading", { name: /no measurements yet/i })).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: /log a reading/i }));
  },
};

/** A failed read: never the empty state. The panel replaces the content; the inline notice sits
 *  above content that loaded earlier. Both announce themselves and offer a retry. */
const retryRead = fn();
export const FailedRead: Story = {
  render: () => (
    <div className="space-y-6">
      <LoadError
        title="Couldn't load your family"
        description="Your relatives are safe. We just couldn't fetch them."
        onRetry={retryRead}
      />
      <LoadError variant="inline" title="Couldn't load linked people" onRetry={retryRead} retrying />
    </div>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getAllByRole("alert")).toHaveLength(2);
    retryRead.mockClear();
    await userEvent.click(canvas.getAllByRole("button")[0]);
    await expect(retryRead).toHaveBeenCalledTimes(1);
  },
};

/** Loading placeholders that mirror a page's real layout (shape, never fake data) — shown
 *  while the API call is in flight. `kind` picks the shape (list / cards / chart / table / form). */
export const Skeletons: Story = {
  render: () => (
    <div className="space-y-6">
      <PageSkeleton kind="list" rows={3} />
      <PageSkeleton kind="cards" rows={2} />
      <PageSkeleton kind="chart" />
    </div>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // Each PageSkeleton exposes a screen-reader "Loading" status.
    await expect(canvas.getAllByRole("status").length).toBeGreaterThan(0);
  },
};

/** First-run preview: a blurred, decorative sample chart sitting behind the prompt. */
export const FirstRun: Story = {
  render: () => (
    <BlurredPreview
      icon={<HeartPulse />}
      title="See your trends here"
      description="Log a few readings and this page fills with charts like the one behind this card."
      action={<Button>Get started</Button>}
      sample="chart"
    />
  ),
};
