import type { Meta, StoryObj, Decorator } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import {
  demoDocuments,
  demoEvents,
  demoMembers,
  demoRecords,
  pageParameters,
  withApp,
} from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import type { EpisodeItem } from "@/lib/episodes";
import { addDaysIso, today } from "@/lib/utils";
import { MedicalHistoryPage } from "./MedicalHistoryPage";
import { completeHistoryOf } from "@/lib/historyPage";

// A bounded bout of illness for mem_self. Episodes are dated medical history too — without
// them a week of flu leaves the history looking empty — so the timeline reads them like the
// records/events/documents around it (title = the kind's label, meta = its duration).
const demoEpisodes: EpisodeItem[] = [
  {
    id: "epi_flu",
    member_id: "mem_self",
    started_at: `${addDaysIso(today(), -60)}T08:00:00Z`,
    ended_at: `${addDaysIso(today(), -60)}T11:30:00Z`,
    kind: "flu",
    severity: 3,
    notes: null,
    fields: null,
  },
];

// MedicalHistoryPage resolves the globally-selected person via useMemberRoute → useActiveMember,
// which throws unless an ActiveMemberProvider is present (it is NOT part of withApp). The
// provider depends on the Auth/Unit/Query contexts, so it must render INSIDE them: as the
// innermost (first) decorator, with withApp outermost (last). Populated: seeding members makes
// the active person resolve to mem_self, and seeding that person's records/events/documents (the
// keys PersonTimeline reads) renders the year-grouped timeline of entries.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

const meta = {
  title: "Pages/Medical history",
  component: MedicalHistoryPage,
  parameters: pageParameters,
  decorators: [
    withActiveMember,
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["records", "fam_demo", "complete", "mem_self"], { rows: demoRecords, privateLeftOut: false });
      // PersonTimeline reads a lifetime window, so its events key carries the "timeline"
      // suffix — seeding the plain key silently rendered no appointments at all.
      qc.setQueryData(["events", "fam_demo", "mem_self", "timeline"], demoEvents);
      qc.setQueryData(["lab-panels", "fam_demo", "mem_self"], completeHistoryOf([]));
      qc.setQueryData(["documents", "fam_demo", "mem_self", { ungrouped: true }], demoDocuments);
      qc.setQueryData(["collections", "fam_demo", "mem_self"], []);
      qc.setQueryData(["episodes", "fam_demo", "mem_self"], completeHistoryOf(demoEpisodes));
    }),
  ],
} satisfies Meta<typeof MedicalHistoryPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  // The seeded hereditary condition surfaces both in the pinned summary and as a timeline
  // entry, and each year has its own <section aria-label="Entries from YYYY"> — regression
  // for the sticky year headers introduced when the timeline was made scannable by year.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const hits = await canvas.findAllByText(/type 2 diabetes/i);
    await expect(hits.length).toBeGreaterThan(0);
    // The seeded records/events/documents span multiple calendar years; expect at
    // least two per-year <section>s, each labelled "Entries from YYYY".
    const yearSections = await canvas.findAllByRole("region", { name: /^Entries from \d{4}$/ });
    await expect(yearSections.length).toBeGreaterThanOrEqual(2);

    // The page must OPEN on conditions & diagnoses, not on the chronological stream — the
    // stream is everything dated, so on a real account routine appointments swamp it and
    // push the actual diagnoses to the bottom. Regression: the pinned problem list exists,
    // carries the person's condition with its clinical status, and precedes the timeline.
    const pinned = await canvas.findByRole("region", { name: "Conditions and diagnoses" });
    // Exact match — the row's coded-term subtitle also contains "Type 2 diabetes mellitus".
    await expect(within(pinned).getByText("Type 2 diabetes")).toBeVisible();
    await expect(within(pinned).getByText("Ongoing")).toBeVisible();
    const timeline = await canvas.findByRole("region", { name: "Full timeline" });
    // Node.DOCUMENT_POSITION_FOLLOWING (4) — the timeline comes after the pinned summary.
    await expect(pinned.compareDocumentPosition(timeline) & 4).toBeTruthy();

    // …and NOTHING is hidden to achieve that: the timeline's category chips keep their
    // current behaviour, every category still defaulting to on (aria-pressed="true").
    // The seeded appointment event means the Appointments chip is rendered.
    await expect(canvas.getByRole("button", { name: "Appointments" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    // Episodes ride the timeline like any other dated item: the seeded flu renders as an
    // entry titled by its kind, trailing its duration, linking to the member's Episodes
    // diary (there is no episode detail dialog), and it gets its own filter chip.
    const episode = within(timeline).getByRole("link", { name: /^Flu/ });
    await expect(episode).toHaveAttribute("href", "/episodes/mem_self");
    await expect(within(episode).getByText(/3 h 30 m/)).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Episodes" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  },
};

// Clicking a pinned condition opens its read-only detail dialog (a safe open — no write).
// The problem-list rows are the shared ListRow primitive wired to the canonical
// RecordDetailDialog (a Radix portal dialog on document.body) — the same dialog the
// timeline entries below open, so there is one record detail surface, not two.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const pinned = await canvas.findByRole("region", { name: "Conditions and diagnoses" });
    await userEvent.click(await within(pinned).findByRole("button", { name: /type 2 diabetes/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    // "Multifactorial" (the record's inheritance pattern) renders only inside the dialog.
    await expect(within(dialog).getByText(/multifactorial/i)).toBeVisible();
  },
};
