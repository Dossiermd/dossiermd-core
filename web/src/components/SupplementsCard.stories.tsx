import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { demoMembers, demoSupplements, withApp } from "../../.storybook/withApp";
import { SupplementsCard } from "@/components/SupplementsCard";
import { defaultSchedule } from "@/lib/doseSchedule";
import { today } from "@/lib/utils";

// The person-page stack card renders one of three things per row, and two of them look alike
// but say different things: a percentage, "As needed" (there is no schedule to miss), and
// why there is no figure yet (there IS a schedule, but the server declined to score it because the
// regimen is too new — `compute_adherence`'s minimum-history floors). Collapsing
// the last two labelled a daily supplement added today as taken "as needed".
const SCORED = { ...demoSupplements[0], id: "s_scored", name: "Vitamin D3", adherence_30d: 0.8 };
// `started_on` is today as well as `adherence_30d` being null: the server only declines to
// score a daily regimen that has been active for under three days, so a 60-day-old row with a
// null adherence is a state it could never emit.
const TOO_NEW = {
  ...demoSupplements[0],
  id: "s_new",
  name: "Magnesium glycinate",
  brand: null,
  frequency: "daily",
  started_on: today(),
  adherence_30d: null,
};
const AS_NEEDED = {
  ...demoSupplements[0],
  id: "s_prn",
  name: "Ibuprofen",
  brand: null,
  frequency: "as_needed",
  adherence_30d: null,
};

const member = demoMembers[0];

const meta = {
  title: "Components/SupplementsCard",
  component: SupplementsCard,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(
        ["supplements", "fam_demo", member.id, "supplement"],
        [SCORED, TOO_NEW, AS_NEEDED],
      );
      qc.setQueryData(["supplements", "fam_demo", member.id, "medication"], [{...SCORED,
    kind: "medication", name: "FictionalLongUnbreakableMedicationName".repeat(4),
    schedule: {...defaultSchedule("Europe/London"), pattern: "weekdays", weekdays: [0], anchor_date: "2026-09-07",
      slots: Array.from({length: 12}, (_, i) => ({time: `${String(i + 8).padStart(2, "0")}:00`, label: null}))}}]);
    }),
  ],
} satisfies Meta<typeof SupplementsCard>;

export default meta;
type Story = StoryObj<typeof meta>;

export const AdherenceStates: Story = {
  args: { familyId: "fam_demo", member },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // A scored regimen shows its figure.
    await expect(await canvas.findByText("80%")).toBeVisible();
    // The other two are both figure-less, and must NOT say the same thing.
    await expect(canvas.getByText("As needed")).toBeVisible();
    // The card says why, in full (worked out locally for this cached-style row).
    await expect(canvas.getByText("Not enough history yet — adherence appears after 3 days")).toBeVisible();
    // Exactly one row claims "as needed" — the one whose frequency actually is.
    await expect(canvas.getAllByText("As needed")).toHaveLength(1);
  },
};


export const LongTwelveSlotMedication: Story = {
  args: { familyId: "fam_demo", member, kind: "medication" },
  play: async ({canvasElement}) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("FictionalLongUnbreakableMedicationName".repeat(4))).toBeVisible();
    await expect(canvas.getByText(/12 times a day/)).toBeVisible();
  },
};
