import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import {
  demoCycleLogs,
  demoMembers,
  demoPregnancies,
  pageParameters,
  withApp,
} from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { CyclePage } from "./CyclePage";
import { completeHistoryOf } from "@/lib/historyPage";

// CyclePage is member-scoped: it resolves the active person via useMemberRoute → useActiveMember,
// which throws unless an ActiveMemberProvider is present (it is NOT part of withApp). The no-prop
// wrapper supplies it, rendering inside withApp's Auth/Unit/Query contexts. We seed the members
// list so the active person resolves to "mem_self", and seed that person's cycle log query with a
// couple of recent logs (a medium-flow day with "cramps" + a light-flow day) so the page renders
// POPULATED — the status ring, calendar, daily-reminder card and Recent entries list all appear.
// The reminder card queries the member's events, seeded empty so nothing hits the network. All
// data access is guarded (?. / ?? []).
function CyclePageStory() {
  return (
    <ActiveMemberProvider>
      <CyclePage />
    </ActiveMemberProvider>
  );
}

const meta = {
  title: "Pages/Cycle",
  component: CyclePageStory,
  parameters: pageParameters,
} satisfies Meta<typeof CyclePageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

// Decorators are per-story (not meta-level): the pregnancy/male-member stories need different
// seeds and routes, and nesting a second withApp inside a meta-level one would mount a router
// inside a router. `populated` is the shared has-data seed for Default + Interactive.
const populated = withApp((qc) => {
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["cycle", "fam_demo", "mem_self"], demoCycleLogs);
  qc.setQueryData(["pregnancies", "fam_demo", "mem_self"], completeHistoryOf([]));
  qc.setQueryData(["cycle-preference", "fam_demo", "mem_self"], {});
  qc.setQueryData(["events", "fam_demo", "mem_self", "with-off"], []);
});

export const Default: Story = {
  decorators: [populated],
  // The seeded log's "cramps" symptom surfaces in the Recent entries list, proving the
  // populated (has-data) render path.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const cramps = await canvas.findAllByText(/cramps/i);
    await expect(cramps.length).toBeGreaterThan(0);
  },
};

export const Interactive: Story = {
  decorators: [populated],
  // Multi-step: click the header "Log today" button (owner role → WriteGate renders it) to
  // OPEN the focused day-logger — a portalled Radix dialog rendered on document.body. We only
  // open + assert the dialog surfaced; we never touch the Save/Update/Clear write controls.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /log today/i }));
    await expect(await within(document.body).findByRole("dialog")).toBeVisible();
  },
};

// Pregnant with NO logged days: predictions are paused, so the page renders the real
// (unblurred) pregnancy status card — never the "start tracking" sample-data upsell.
export const PregnantNoLogs: Story = {
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["cycle", "fam_demo", "mem_self"], []);
      qc.setQueryData(["pregnancies", "fam_demo", "mem_self"], completeHistoryOf(demoPregnancies));
      qc.setQueryData(["cycle-preference", "fam_demo", "mem_self"], {});
      qc.setQueryData(["events", "fam_demo", "mem_self", "with-off"], []);
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/paused during pregnancy/i)).toBeVisible();
    await expect(canvas.queryByText(/log your first day/i)).toBeNull();
  },
};

// Deleting a day is destructive and irreversible, so it asks first. The trash icon is the only
// visible affordance on every Recent-entries row; a single stray click used to wipe that day's
// flow, symptoms, BBT, LH result, mucus and intercourse with no confirm and no undo.
export const DeleteAsksFirst: Story = {
  decorators: [populated],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const [firstDelete] = await canvas.findAllByRole("button", { name: /delete entry/i });
    await userEvent.click(firstDelete);
    const body = within(document.body);
    await expect(await body.findByText(/delete this day\?/i)).toBeVisible();
    // Backing out leaves the entry alone.
    await userEvent.click(await body.findByRole("button", { name: /^cancel$/i }));
    await expect(await canvas.findAllByText(/cramps/i)).toBeTruthy();
  },
};

// Selection state on the day-logger chips has to reach assistive tech, not just the eye.
// They were bare <button>s whose only selected cue was border+background colour.
export const ChipsExposeSelection: Story = {
  decorators: [populated],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /log today/i }));
    const dialog = within(await within(document.body).findByRole("dialog"));

    // Symptoms are multi-select → aria-pressed.
    const cramps = await dialog.findByRole("button", { name: /^cramps$/i });
    await expect(cramps).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(cramps);
    await expect(cramps).toHaveAttribute("aria-pressed", "true");

    // Flow is single-select → a radio group with a checked option.
    const heavy = await dialog.findByRole("radio", { name: /^heavy$/i });
    await userEvent.click(heavy);
    await expect(heavy).toHaveAttribute("aria-checked", "true");
  },
};

// A male member with no data gets a quiet empty state pointing at the person switcher —
// not the blurred cycle marketing upsell. routePath deep-links the page to mem_partner
// (John Doe, sex "male") the same way ImmunizationsPage routes to the child.
export const MaleMemberEmpty: Story = {
  decorators: [
    withApp(
      (qc) => {
        qc.setQueryData(["members", "fam_demo"], demoMembers);
        qc.setQueryData(["cycle", "fam_demo", "mem_partner"], []);
        qc.setQueryData(["pregnancies", "fam_demo", "mem_partner"], completeHistoryOf([]));
        qc.setQueryData(["events", "fam_demo", "mem_partner"], []);
      },
      { route: "/cycle/mem_partner", routePath: "/cycle/:memberId" },
    ),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/no cycle data for john/i)).toBeVisible();
    await expect(canvas.queryByText(/start tracking your cycle/i)).toBeNull();
  },
};
