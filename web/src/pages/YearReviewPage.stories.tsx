import type { Meta, StoryObj, Decorator } from "@storybook/react";
import { expect, within } from "storybook/test";
import {
  demoMembers,
  demoSupplements,
  demoWorkouts,
  pageParameters,
  withApp,
} from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { localDaysAgo } from "@/lib/utils";
import { YearReviewPage } from "./YearReviewPage";
import { completeHistoryOf } from "@/lib/historyPage";

// The page windows workouts to the last 365 days, so `since` rides the query key; the story
// runs on the same clock, so it computes the identical value to seed the matching key.
const since = localDaysAgo(365);

// YearReviewPage resolves the globally-selected person via useMemberRoute → useActiveMember,
// which throws unless an ActiveMemberProvider is present (it is NOT part of withApp). The
// provider depends on the Auth/Unit/Query contexts, so it must render INSIDE them: as the
// innermost (first) decorator, with withApp outermost (last). Populated: seeding members makes
// the active person resolve to mem_self; the page then reads six member-scoped lists. The four
// that gate the loading spinner (workouts/episodes/events/sleep) are all seeded so the summary
// renders — demoWorkouts (855 kg volume) + demoSupplements (0.8 adherence) drive the Highlights.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

const meta = {
  title: "Pages/Year in Review",
  component: YearReviewPage,
  parameters: pageParameters,
  decorators: [
    withActiveMember,
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["workouts", "fam_demo", "mem_self", since], completeHistoryOf(demoWorkouts));
      qc.setQueryData(["episodes", "fam_demo", "mem_self", "year", since], completeHistoryOf([]));
      qc.setQueryData(["events", "fam_demo", "mem_self"], []);
      qc.setQueryData(["sleep", "fam_demo", "mem_self"], []);
      qc.setQueryData(["assessments", "fam_demo", "mem_self"], []);
      qc.setQueryData(["supplements", "fam_demo", "mem_self"], demoSupplements);
    }),
  ],
} satisfies Meta<typeof YearReviewPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  // The seeded workout (855 kg of counted volume) surfaces as a Highlights line that only
  // renders once the summary has data — proving the populated render, not the empty state.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const volume = await canvas.findAllByText(/total volume lifted/i);
    await expect(volume.length).toBeGreaterThan(0);
  },
};

// This page is a read-only annual summary — its ONLY interactive control is the "Print"
// button, which calls window.print() (a native browser dialog that would hang/block the
// harness). There is no add-dialog, tab/view toggle, filter <select>, or Disclosure to
// drive. So — per the "no safe multi-step interaction" fallback — this story re-asserts
// the populated summary render (a stat tile + a data-driven Highlights line) rather than
// forcing the unsafe Print action. `userEvent` is intentionally not imported (unused).
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The six stat tiles render (Tier-0 overview)...
    await canvas.findByText("Workouts");
    // ...and the seeded workout (855 kg) drives a Highlights line, proving the summary
    // composed from decrypted data rather than the empty state.
    const volume = await canvas.findAllByText(/total volume lifted/i);
    await expect(volume.length).toBeGreaterThan(0);
  },
};
