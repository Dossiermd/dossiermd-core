import type { Meta, StoryObj, Decorator } from "@storybook/react";
import { expect, within } from "storybook/test";
import { withApp, pageParameters } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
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
  decorators: [withActiveMember, withApp()],
} satisfies Meta<typeof EpisodesPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// The shared meta seeds NO members, so selfId/activeMember (and thus `person`) resolve to ""
// and the page renders its "No episodes logged" empty state — which, with no `person`, exposes
// NO Add-episode trigger, no kind-filter chips, and no tabs. There is genuinely no safe
// multi-step interaction to drive without changing the shared meta to seed episodes (forbidden
// by this task). So Interactive re-asserts the Default empty-state surface. (userEvent is
// intentionally not imported — nothing to click.)
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("heading", { name: /no episodes logged/i }),
    ).toBeInTheDocument();
  },
};
