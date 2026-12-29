import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, demoRecords, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { completeHistoryOf } from "@/lib/historyPage";
import { PersonPage } from "./PersonPage";

// PersonPage reads a required /people/:memberId route param (useParams) and the global active
// person (useActiveMember). withApp's routePath mounts the story through a matching <Route> so
// useParams resolves to "mem_self"; the no-prop wrapper supplies ActiveMemberProvider. We seed
// the members list + that member's detail plus this person's records (a hereditary "Type 2
// diabetes" condition + a "Penicillin" allergy) so the page renders populated — the condition
// surfaces in both the Records card (allergies are filtered out there) and the Hereditary
// conditions section. The remaining top-level queries are seeded empty so nothing hits the
// network; the rest of the cards' internal queries stay guarded (?. / ?? []).
function PersonPageStory() {
  return (
    <ActiveMemberProvider>
      <PersonPage />
    </ActiveMemberProvider>
  );
}

const meta = {
  title: "Pages/Person",
  component: PersonPageStory,
  parameters: pageParameters,
  decorators: [
    withApp(
      (qc) => {
        qc.setQueryData(["members", "fam_demo"], demoMembers);
        qc.setQueryData(["member", "fam_demo", "mem_self"], demoMembers[0]);
        qc.setQueryData(["records", "fam_demo", "complete", "mem_self"], { rows: demoRecords, privateLeftOut: false });
        qc.setQueryData(["documents", "fam_demo", "mem_self", { ungrouped: true }], []);
        qc.setQueryData(["collections", "fam_demo", "mem_self"], []);
        qc.setQueryData(["family-history", "fam_demo"], { entries: [] });
        qc.setQueryData(["hereditary-risk", "fam_demo", "mem_self"], []);
        // IntakeCard (person page) fetches the pending review queue on mount for admins.
        qc.setQueryData(["intake-submissions", "fam_demo", "mem_self", "pending"], completeHistoryOf([]));
      },
      { route: "/people/mem_self", routePath: "/people/:memberId" },
    ),
  ],
} satisfies Meta<typeof PersonPageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  // The seeded hereditary condition renders in the Records card AND the Hereditary
  // conditions section, so match all occurrences.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const condition = await canvas.findAllByText(/type 2 diabetes/i);
    await expect(condition.length).toBeGreaterThan(0);
  },
};

// The profile leads with this person's situation (timeline, records, allergies, vitals,
// medications) and parks the lower-priority domains behind the shared Disclosure, so the page
// opens as a summary instead of a dozen screens of stacked cards. Nothing is removed: the sticky
// section rail puts every section one click away, and a chip EXPANDS a collapsed target on the
// way there. Relationships is the poster child — it used to sit below literally everything.
export const SectionNav: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const nav = await canvas.findByRole("navigation", { name: /sections on this page/i });
    // Records starts expanded and can be collapsed like the other sections.
    await expect(canvas.getByRole("region", { name: "Records" })).toBeInTheDocument();
    // Relationships opens collapsed. Its Disclosure trigger is the section's first button, and
    // Radix exposes the collapsed state so a screen reader knows there's more behind it.
    const collapsed = within(canvas.getByRole("region", { name: "Relationships" })).getAllByRole(
      "button",
    )[0];
    await expect(collapsed).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(within(nav).getByRole("link", { name: "Relationships" }));
    const expanded = within(canvas.getByRole("region", { name: "Relationships" })).getAllByRole(
      "button",
    )[0];
    await expect(expanded).toHaveAttribute("aria-expanded", "true");
    // The rail reflects the target in the URL hash; reset it so it can't leak into a later story.
    window.history.replaceState(null, "", window.location.pathname);
  },
};

// Multi-step: the demo unit role is "owner", so the hero's WriteGate renders the
// "Add record" trigger (mem_self is not a linked person). Clicking it OPENS the
// AddRecordDialog (a Radix dialog portaled to document.body) — an open-only
// interaction that never submits the form. Assert the dialog surfaced.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /add record/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(within(dialog).getByText(/add a record for jane doe/i)).toBeVisible();
  },
};

export const MoreActions: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: "More" }));
    await userEvent.click(await within(document.body).findByRole("menuitem", { name: "Edit details" }));
    const dialog = await within(document.body).findByRole("dialog", { name: "Edit details" });
    await expect(dialog).toBeVisible();
  },
};
