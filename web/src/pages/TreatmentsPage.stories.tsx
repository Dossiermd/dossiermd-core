import type { Meta, StoryObj, Decorator } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, demoTreatmentCycles, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { TreatmentsPage } from "./TreatmentsPage";

// TreatmentsPage resolves the globally-selected person via useMemberRoute → useActiveMember,
// which throws unless an ActiveMemberProvider is present (it is NOT part of withApp). The
// provider depends on the Auth/Unit/Query contexts, so it must render INSIDE them: as the
// innermost (first) decorator, with withApp outermost (last). Populated: seeding members makes
// the active person resolve to mem_self (selfId fallback), and seeding that person's treatment
// cycles renders the regimen list.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

const meta = {
  title: "Pages/Treatments",
  component: TreatmentsPage,
  parameters: pageParameters,
  decorators: [
    withActiveMember,
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["treatments", "fam_demo", "mem_self"], demoTreatmentCycles);
    }),
  ],
} satisfies Meta<typeof TreatmentsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  // The seeded active cycle surfaces its regimen name in the regimens list.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const regimen = await canvas.findAllByText(/folfox/i);
    await expect(regimen.length).toBeGreaterThan(0);
  },
};

/**
 * The audit's headline finding, pinned as a UI assertion: a regimen 116 days into 14-day
 * cycles must advertise its NEXT treatment day, and that day must never be described as
 * having already passed. The old page showed no next date at all and armed a reminder
 * series anchored four months in the past.
 */
export const ShowsNextTreatmentDay: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const lines = await canvas.findAllByText(/next treatment/i);
    await expect(lines.length).toBeGreaterThan(0);
    // "today" / "tomorrow" / "in N days" — never a past-tense or overdue phrasing.
    for (const line of lines) {
      await expect(line.textContent ?? "").toMatch(/next treatment (today|tomorrow|in \d+ days)/i);
      await expect(line.textContent ?? "").not.toMatch(/overdue|ago/i);
    }
  },
};

/**
 * The bell is a TOGGLE with visible state, on every status. Before the audit fix it was a
 * fire-and-forget button that forked a new recurring series on each press, and it was
 * hidden entirely once a treatment stopped — so its reminders could never be turned off.
 */
export const ReminderToggleReflectsState: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const on = await canvas.findByRole("button", { name: /turn off infusion reminders for r-chop/i });
    await expect(on).toHaveAttribute("aria-pressed", "true");
    const off = await canvas.findByRole("button", { name: /add infusion reminders for folfox/i });
    await expect(off).toHaveAttribute("aria-pressed", "false");
  },
};

/**
 * A finished course stays reachable instead of vanishing. It lives under a collapsed
 * "Finished" disclosure so it cannot outrank the regimen the person is actually on.
 */
export const FinishedCoursesAreKept: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/1 past regimen/i)).toBeVisible();
    await userEvent.click(canvas.getByText(/1 past regimen/i));
    await expect(await canvas.findByText(/denosumab/i)).toBeVisible();
  },
};

/** The cycle-by-cycle plan the offline viewer always had and the live page never did. */
export const CycleScheduleExpands: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const toggles = await canvas.findAllByText(/cycle schedule/i);
    await userEvent.click(toggles[0]);
    await expect(await canvas.findByText(/^Day 1$/)).toBeVisible();
    await expect(await canvas.findByText(/^Last day$/)).toBeVisible();
  },
};

// Multi-step: the owner-role header exposes an "Add treatment" WriteGate button; clicking it
// opens the CycleDialog (a Radix dialog rendered in a portal on document.body). We only OPEN
// the dialog and assert it appeared — no field is filled and the form is never submitted.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /add treatment/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(await within(dialog).findByText(/add a treatment/i)).toBeVisible();
    // The Tier-2 opt-out is reachable from the ordinary add flow, not buried in settings.
    await expect(await within(dialog).findByLabelText(/keep private/i)).toBeVisible();
  },
};
