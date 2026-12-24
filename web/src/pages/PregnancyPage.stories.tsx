import type { Meta, StoryObj } from "@storybook/react";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, demoPregnancies, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { PregnancyPage } from "./PregnancyPage";
import { completeHistoryOf } from "@/lib/historyPage";

// PregnancyPage resolves the globally-selected person via useMemberRoute → useActiveMember,
// which throws unless an ActiveMemberProvider is present (it is NOT part of withApp); the
// no-prop wrapper supplies it. No route param is needed (basePath "/pregnancy", default "/").
// We seed the members list so a self person resolves ("mem_self"), and an ACTIVE ~17-week
// pregnancy for that person (demoPregnancies, id "preg_1") so the page lands on the populated
// dashboard — the trimester hero + week-by-week card render. The pregnancy's logs and the two
// measurement/event lookups are seeded empty so nothing hits the network; every other query is
// guarded with ?. / ?? [].
function PregnancyPageStory() {
  return (
    <ActiveMemberProvider>
      <PregnancyPage />
    </ActiveMemberProvider>
  );
}

const meta = {
  title: "Pages/Pregnancy",
  component: PregnancyPageStory,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["pregnancies", "fam_demo", "mem_self"], completeHistoryOf(demoPregnancies));
      qc.setQueryData(["pregnancy-logs", "fam_demo", "preg_1"], completeHistoryOf([]));
      // One key per "This pregnancy" metric, windowed to the pregnancy (as the card queries them).
      for (const metric of ["weight", "blood_pressure", "blood_glucose", "other"]) {
        qc.setQueryData(
          ["measurements", "fam_demo", "mem_self", "pregnancy-stats", metric, demoPregnancies[0].started_on],
          [],
        );
      }
      qc.setQueryData(["events", "fam_demo", "mem_self", "scheduled"], []);
    }),
  ],
} satisfies Meta<typeof PregnancyPageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  // The active ~17-week pregnancy renders the trimester hero (its label + gestational week) via
  // gestationalAge(); assert both surface so the populated dashboard is confirmed.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const trimester = await canvas.findAllByText(/second trimester/i);
    await expect(trimester.length).toBeGreaterThan(0);
    const week = await canvas.findAllByText(/week/i);
    await expect(week.length).toBeGreaterThan(0);
  },
};

// Safe multi-step interaction: the Kick counter starts INLINE (no dialog on this page). Clicking
// "Start & count first kick" swaps the card into its live-counter view (count + "Record a kick" +
// "Finish & save"), and tapping "Record a kick" increments the count. Both are purely local state
// (useState/useNow) — no network — since nothing is persisted until "Finish & save", which we never
// click. Content is inline, so we query within(canvasElement).
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: /start & count first kick/i }),
    );
    const recordKick = await canvas.findByRole("button", { name: /record a kick/i });
    await expect(recordKick).toBeInTheDocument();
    // The live-counter view is now showing (Finish & save appears alongside Record a kick).
    await expect(canvas.getByRole("button", { name: /finish & save/i })).toBeInTheDocument();
    // Record another kick — still purely local, and the counter stays in its live view.
    await userEvent.click(recordKick);
    await expect(
      await canvas.findByRole("button", { name: /record a kick/i }),
    ).toBeInTheDocument();
  },
};

// Nobody is tracked yet: the start form, with its "Keep private" switch.
export const NotTracking: Story = {
  decorators: [
    function NoPregnancies(Story) {
      const qc = useQueryClient();
      useState(() => {
        qc.setQueryData(["pregnancies", "fam_demo", "mem_self"], completeHistoryOf([]));
        qc.setQueryData(["cycle", "fam_demo", "mem_self"], []);
      });
      return <Story />;
    },
  ],
  play: async ({ canvasElement }) => {
    await expect(await within(canvasElement).findByRole("switch", { name: "Keep private" })).toBeInTheDocument();
  },
};
