import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { withApp, pageParameters } from "../../.storybook/withApp";
import { historyPageOf } from "@/lib/historyPage";
import { AuditPage } from "./AuditPage";

// AuditPage reads the active unit via useUnit() (supplied by withApp) — no route param and no
// active-person context, so no ActiveMemberProvider is needed. Its single ["audit", familyId, …]
// query is ENABLED (familyId resolves to "fam_demo"), so it would fire a network call on mount;
// we seed that exact initial key with an empty page so it renders the empty state instead of fetching. The
// only unconditional data access (log.data) is guarded with ?? [], so an empty page is a safe smoke render.
const meta = {
  title: "Pages/Audit",
  component: AuditPage,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(
        ["audit", "fam_demo", "log", {}],
        { pages: [historyPageOf([])], pageParams: [null] },
      );
    }),
  ],
} satisfies Meta<typeof AuditPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// The Activity log has no add-dialog; its signature control is the "Actor" segmented filter
// (Everyone / People / System). Clicking "System" is a safe, network-free interaction — the
// selection is pure client state, so it flips the tab AND surfaces the "Clear" reset affordance
// (hasFilters), without depending on any (un-seeded) refetch resolving against the dead api.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const systemTab = await canvas.findByRole("tab", { name: "System" });
    await userEvent.click(systemTab);
    await expect(systemTab).toHaveAttribute("aria-selected", "true");
    // Activating a filter reveals the "Clear" reset button (inline, not portaled).
    await expect(await canvas.findByRole("button", { name: /clear/i })).toBeVisible();
  },
};
