import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { AssistantPage } from "./AssistantPage";

// AssistantPage reads the active unit (useUnit, supplied by withApp) — no route param and no
// useActiveMember, so no routePath / ActiveMemberProvider needed. With familyId "fam_demo" the
// status/threads/members queries are enabled, so we seed all three (status object, [] threads,
// demoMembers) to render the empty-chat state without any mount-time network call. Every other
// data access on the page is guarded (?. / ??).
const meta = {
  title: "Pages/Assistant",
  component: AssistantPage,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["assistant-status", "fam_demo"], {
        configured: true,
        reachable: true,
        chat_provider: "extractive",
        embed_model: null,
      });
      qc.setQueryData(["assistant-threads", "fam_demo"], []);
      qc.setQueryData(["members", "fam_demo"], demoMembers);
    }),
  ],
} satisfies Meta<typeof AssistantPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Safe multi-step interaction: type a question into the "Ask about your records" textarea
// across two edits and assert the input reflects it. Never submits (submit only fires on
// Enter / the Send button), so nothing hits the dead api.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const input = await canvas.findByLabelText(/ask about your records/i);
    await userEvent.type(input, "What medications");
    await expect(input).toHaveValue("What medications");
    await userEvent.type(input, " am I taking?");
    await expect(input).toHaveValue("What medications am I taking?");
  },
};
