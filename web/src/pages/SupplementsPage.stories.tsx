import type { QueryClient } from "@tanstack/react-query";
import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMe, demoMembers, demoSupplements, pageParameters, withApp } from "../../.storybook/withApp";
import { defaultSchedule } from "@/lib/doseSchedule";
import { today } from "@/lib/utils";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { SupplementsPage } from "./SupplementsPage";

// SupplementsPage reads the globally-selected person via useMemberRoute → useActiveMember,
// which throws outside an ActiveMemberProvider, and its only prop (`kind`) is optional. A
// no-prop wrapper embeds the provider AND gives Meta a clean ({}) args type (the optional-object
// props otherwise infer as `Props | undefined`, which withApp's decorator arg type can't
// satisfy). Seeding members resolves the active person to mem_self; seeding that person's
// supplement stack (a daily "Vitamin D3") renders the populated regimen + intake-history card.
// Decorators are per-story (not meta-level) because the empty stories need a different signed-in
// user (their onboarding state) — withApp mounts a router, so two can't nest.
function SupplementsPageStory() {
  return (
    <ActiveMemberProvider>
      <SupplementsPage />
    </ActiveMemberProvider>
  );
}

function MedicationsPageStory() {
  return (
    <ActiveMemberProvider>
      <SupplementsPage kind="medication" />
    </ActiveMemberProvider>
  );
}

const populated = withApp((qc) => {
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["supplements", "fam_demo", "mem_self", "supplement"], demoSupplements);
  qc.setQueryData(["supplements", "fam_demo", "today-intakes", "mem_self", today()], []);
  qc.setQueryData(["supplements", "fam_demo", "intakes", "supp_1"], []);
});

// An empty medications list for mem_self.
function seedNoMedications(qc: QueryClient) {
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["supplements", "fam_demo", "mem_self", "medication"], []);
  qc.setQueryData(["supplements", "fam_demo", "today-intakes", "mem_self", today()], []);
}

// A brand-new DAILY regimen the server declined to score: `compute_adherence`'s
// minimum-history floors leave `adherence_30d` null. See the TooNewToScore story below.
const tooNewToScore = {
  ...demoSupplements[0],
  id: "supp_new",
  kind: "medication",
  name: "Magnesium glycinate",
  brand: null,
  started_on: today(),
  adherence_30d: null,
};

// The medications stack holding only that regimen.
function seedTooNewToScore(qc: QueryClient) {
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["supplements", "fam_demo", "mem_self", "medication"], [tooNewToScore]);
  qc.setQueryData(["supplements", "fam_demo", "today-intakes", "mem_self", today()], []);
  qc.setQueryData(["supplements", "fam_demo", "intakes", "supp_new"], []);
}

const meta = {
  title: "Pages/Supplements",
  component: SupplementsPageStory,
  parameters: pageParameters,
} satisfies Meta<typeof SupplementsPageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  decorators: [populated],
  // The seeded daily regimen renders its name in the stack card + the intake-history label.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const supp = await canvas.findAllByText(/vitamin d3/i);
    await expect(supp.length).toBeGreaterThan(0);
  },
};

export const TooNewToScore: Story = {
  // The regression this pins: `adherence_30d` is null for a regimen the server
  // declined to score, and that used to fall through the same branch as `as_needed` — so a
  // DAILY medication added today was labelled "As needed", a claim about the schedule made
  // out of an absence of evidence.
  render: () => <MedicationsPageStory />,
  decorators: [withApp(seedTooNewToScore)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // A short "Building history" pill, its reason listed once below the list.
    await expect((await canvas.findAllByText("Building history"))[0]).toBeVisible();
    await expect(canvas.getByRole("list", { name: "Why some adherence figures are not shown yet" })).toBeVisible();
    // Everything in this seeded stack is `frequency: "daily"` — nothing may claim otherwise.
    await expect(canvas.queryByText("As needed")).toBeNull();
  },
};

export const Interactive: Story = {
  decorators: [populated],
  // Multi-step, no-write: click the header "Add supplement" button (WriteGate renders it for
  // the demo owner role) and assert the add-regimen dialog opens. Radix portals it to
  // document.body, so query there. Nothing is submitted.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /add supplement/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(await within(dialog).findByText(/add supplement/i)).toBeVisible();
  },
};

// First visit with no medications: the one-time setup layer, with "Skip for now". Skipping
// writes onboarding through the (dead) api, so the play test only asserts it is offered.
export const EmptyFirstRun: Story = {
  render: () => <MedicationsPageStory />,
  decorators: [withApp(seedNoMedications)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("heading", { name: "Add your current medications" }),
    ).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Skip for now" })).toBeVisible();
  },
};

// After "Skip for now": the compact empty state — no second blurred overlay, no second Add
// button (the header's is the only one).
export const EmptyAfterSkip: Story = {
  render: () => <MedicationsPageStory />,
  decorators: [
    withApp(seedNoMedications, {
      user: { ...demoMe, onboarding: { ...demoMe.onboarding, medications: "skipped" } },
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("heading", { name: "No medications yet" })).toBeVisible();
    await expect(canvas.queryByRole("button", { name: "Skip for now" })).toBeNull();
    await expect(canvas.getAllByRole("button", { name: /^add medication$/i })).toHaveLength(1);
  },
};


export const LongTwelveSlotMedication: Story = {
  render: () => <MedicationsPageStory />,
  decorators: [withApp(qc => {
    const row = {...demoSupplements[0], kind: "medication", name: "FictionalLongUnbreakableMedicationName".repeat(4),
      schedule: {...defaultSchedule("Europe/London"), pattern: "weekdays", weekdays: [0], anchor_date: "2026-09-07",
        slots: Array.from({length: 12}, (_, i) => ({time: `${String(i + 8).padStart(2, "0")}:00`, label: null}))}};
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(["supplements", "fam_demo", "mem_self", "medication"], [row]);
    qc.setQueryData(["supplements", "fam_demo", "today-intakes", "mem_self", today()], []);
    qc.setQueryData(["supplements", "fam_demo", "intakes", row.id], []);
  }, {user: {...demoMe, onboarding: {...demoMe.onboarding, medications: "done"}}})],
  play: async ({canvasElement}) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("FictionalLongUnbreakableMedicationName".repeat(4))).toBeVisible();
    await expect(canvas.getByText(/12 times a day/)).toBeVisible();
    await expect(canvas.getByRole("button", {name: "Medication actions"})).toBeVisible();
  },
};
