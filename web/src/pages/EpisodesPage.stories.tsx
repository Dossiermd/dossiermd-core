import type { Meta, StoryObj, Decorator } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, withApp, pageParameters } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { completeHistoryOf } from "@/lib/historyPage";
import { EpisodesPage } from "./EpisodesPage";

// EpisodesPage resolves the globally-selected person via useMemberRoute → useActiveMember,
// which throws unless an ActiveMemberProvider is present (it is NOT part of withApp). The
// provider depends on the Auth/Unit/Query contexts, so it must render INSIDE them: as the
// innermost (first) decorator, with withApp outermost (last). No seed — with no members the
// selfId is "" and activeMember resolves to "", so the member-scoped episode/sleep/measurement
// queries stay disabled and the page renders its "No episodes logged" empty state. All data
// access is guarded (?. / ?? []), so there is no unconditional access to crash on.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

const meta = {
  title: "Pages/Episodes",
  component: EpisodesPage,
  parameters: pageParameters,
} satisfies Meta<typeof EpisodesPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = { decorators: [withActiveMember, withApp()] };

// These two stories seed NO members, so selfId/activeMember (and thus `person`) resolve to ""
// and the page renders its "No episodes logged" empty state — which, with no `person`, exposes
// NO Add-episode trigger, no kind-filter chips, and no tabs. There is genuinely no safe
// multi-step interaction to drive without changing the shared meta to seed episodes (forbidden
// by this task). So Interactive re-asserts the Default empty-state surface. (userEvent is
// intentionally not imported — nothing to click.)
export const Interactive: Story = {
  decorators: [withActiveMember, withApp()],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("heading", { name: /no episodes logged/i }),
    ).toBeInTheDocument();
  },
};

const daysAgo = (days: number, minutes = 0) => new Date(Date.now() - days * 86_400_000 + minutes * 60_000).toISOString();
const demoEpisodes = [
  { id: "ep_1", kind: "hypo", severity: 5, started_at: daysAgo(2), ended_at: daysAgo(2, 20), notes: "Shaky after a long run. Took glucose tablets.", fields: null },
  { id: "ep_2", kind: "migraine", severity: 7, started_at: daysAgo(12), ended_at: daysAgo(12, 330), notes: null, fields: { aura: "yes" } },
  { id: "ep_3", kind: "migraine", severity: 4, started_at: daysAgo(40), ended_at: daysAgo(40, 120), notes: null, fields: null },
  { id: "ep_4", kind: "flu", severity: 6, started_at: daysAgo(75), ended_at: daysAgo(70), notes: null, fields: null },
].map((e) => ({ ...e, member_id: "mem_self" }));

/** Someone with episodes: a row opens its details, and Edit fills the form from it. */
export const WithEpisodes: Story = {
  decorators: [
    withActiveMember,
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["episodes", "fam_demo", "mem_self"], completeHistoryOf(demoEpisodes as never[]));
      qc.setQueryData(["sleep", "fam_demo", "mem_self"], []);
      qc.setQueryData(["measurements", "fam_demo", "mem_self"], []);
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /^Hypo.* · 5\/10/ }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(within(dialog).getByText("20 m")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Edit" }));
    await expect(await within(document.body).findByRole("button", { name: "Save changes" })).toBeInTheDocument();
  },
};
