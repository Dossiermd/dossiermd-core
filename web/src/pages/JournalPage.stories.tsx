import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { localDaysAgo } from "@/lib/utils";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { JournalPage } from "./JournalPage";

// The daily journal: seeded members + two recent entries for the self person, plus an
// empty events list (the reminder card shows its setup form). The editor defaults to
// today (unseeded), so it renders the blank "Today's entry" state.
// JournalPage is member-scoped (useMemberRoute → useActiveMember), so nest ActiveMemberProvider
// INSIDE withApp's providers so the hook resolves (mirrors AllergiesPage).
const base = withApp(
  (qc) => {
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    // The self person's records — the linkable conditions + how a linked id resolves to a name.
    qc.setQueryData(
      ["records", "fam_demo", "complete", "mem_self"],
      { rows: [
        { id: "r_migraine", member_id: "mem_self", record_type: "condition", title: "Migraine", occurred_on: null, occurred_on_approximate: false, ended_on: null, body: null, exclude_from_processing: false, is_hereditary: false, inheritance_pattern: null, code_system: null, code: null, code_display: null, details: null },
      ], privateLeftOut: false },
    );
    // The entries query key includes the browse-window start (default "90d" → localDaysAgo(90)),
    // so seed that exact 4-element key or the query misses the cache and refetches (→ empty).
    // It is a useInfiniteQuery, so the seed must carry the {pages, pageParams} envelope — a
    // bare array makes getNextPageParam read `.length` off undefined at mount.
    // A mix of migraine days (low mood) and clear days (higher mood) so the on-device mood
    // insights ("Harder days: Migraine") clear the min-n floor and render.
    qc.setQueryData(["journal", "fam_demo", "mem_self", localDaysAgo(90)], {
      pages: [
        [
          { id: "j1", member_id: "mem_self", entry_date: "2026-01-09", text: "Slept badly, mild headache in the afternoon. Skipped the run.", mood: 2, tags: ["headache", "poor sleep"], record_ids: ["r_migraine"] },
          { id: "j2", member_id: "mem_self", entry_date: "2026-01-08", text: "Good day — long walk, no symptoms.", mood: 4, tags: ["exercise"], record_ids: [] },
          { id: "j3", member_id: "mem_self", entry_date: "2026-01-07", text: "Migraine hit mid-morning.", mood: 1, tags: ["headache"], record_ids: ["r_migraine"] },
          { id: "j4", member_id: "mem_self", entry_date: "2026-01-06", text: "Relaxed evening, felt clear.", mood: 4, tags: [], record_ids: [] },
          { id: "j5", member_id: "mem_self", entry_date: "2026-01-05", text: "Another migraine day, light-sensitive.", mood: 2, tags: ["headache"], record_ids: ["r_migraine"] },
          { id: "j6", member_id: "mem_self", entry_date: "2026-01-04", text: "Productive, good energy.", mood: 5, tags: ["exercise"], record_ids: [] },
        ],
      ],
      pageParams: [undefined],
    });
    qc.setQueryData(["events", "fam_demo", "mem_self", "with-off"], []);
  },
  { route: "/journal", routePath: "/journal/:memberId?" },
);
const withAppAndActiveMember: Decorator = (Story, ctx) =>
  base(
    () => (
      <ActiveMemberProvider>
        <Story />
      </ActiveMemberProvider>
    ),
    ctx,
  );

const meta = {
  title: "Pages/Journal",
  component: JournalPage,
  parameters: pageParameters,
  decorators: [withAppAndActiveMember],
} satisfies Meta<typeof JournalPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/mild headache/)).toBeVisible();
    // "#headache" shows both as the entry's tag chip and as a browse-filter chip, so assert all.
    const tagChips = canvas.getAllByText("#headache");
    expect(tagChips.length).toBeGreaterThanOrEqual(1);
    tagChips.forEach((el) => expect(el).toBeVisible());
    // The reminder card offers daily setup when no reminder exists.
    await expect(canvas.getByRole("button", { name: /remind me daily/i })).toBeVisible();
    // Privacy stance is stated on the page itself.
    await expect(canvas.getByText(/never appears in reports/i)).toBeVisible();
  },
};
