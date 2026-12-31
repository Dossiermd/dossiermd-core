import type { Meta, StoryObj } from "@storybook/react";
import { expect, screen, userEvent, within } from "storybook/test";
import { demoMembers, withApp, pageParameters } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import type { SleepEntry } from "@/lib/types";
import { addDaysIso, today, zonedHhmm } from "@/lib/utils";
import { SleepPage } from "./SleepPage";

// SleepPage is member-scoped: it resolves the active person through useMemberRoute →
// useActiveMember, which throws outside an ActiveMemberProvider (withApp only supplies
// Query/Auth/Unit/Router). The no-prop wrapper supplies it, rendering inside withApp's contexts.
//
// Decorators are PER-STORY, not meta-level: the populated / sparse / empty stories need different
// seeds, and nesting a second withApp inside a meta-level one would mount a router inside a router
// (same reason CyclePage.stories.tsx does it this way).
function SleepPageStory() {
  return (
    <ActiveMemberProvider>
      <SleepPage />
    </ActiveMemberProvider>
  );
}

const meta = {
  title: "Pages/Sleep",
  component: SleepPageStory,
  parameters: pageParameters,
} satisfies Meta<typeof SleepPageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

// ── Fixtures ─────────────────────────────────────────────────────────────────────────────────
// A manually-logged night (source "manual", so the wearable-gated holistic-quality card and its
// overnight HR/SpO2 queries stay out of the picture — nothing hits the network). 452 minutes is
// 7h 32m, squarely inside the 7–9h band, with a bedtime that only jitters by ten minutes, so the
// verdict ladder lands on its "Consistent sleeper" rung.
function night(daysAgo: number, over: Partial<SleepEntry> = {}): SleepEntry {
  const wokeOn = addDaysIso(today(), -daysAgo);
  const bedMinute = 10 + (daysAgo % 3) * 5; // 23:10 / 23:15 / 23:20 — "very consistent"
  return {
    id: `sleep_${daysAgo}`,
    member_id: "mem_self",
    night_of: wokeOn,
    duration_min: 452,
    duration_basis: "reported",
    quality: 4,
    latency_min: 12,
    awakenings: 1,
    nocturia: 0,
    journal: null,
    source: "manual",
    // Local-time (no Z) so the schedule's clock maths is stable whatever TZ the runner is in.
    sleep_start: `${addDaysIso(wokeOn, -1)}T23:${String(bedMinute).padStart(2, "0")}:00`,
    sleep_end: `${wokeOn}T07:00:00`,
    stages: null,
    ...over,
  };
}

/** Nearly a month of steady nights — enough for every rung of the verdict ladder to be in play. */
const STEADY_NIGHTS: SleepEntry[] = Array.from({ length: 26 }, (_, i) => night(i));

/** Three nights: real data, but below the page's minimum-n for calling a pattern. */
const SPARSE_NIGHTS: SleepEntry[] = Array.from({ length: 3 }, (_, i) => night(i));

// The page keys its sleep query by the active range preset, so a story that clicks a different
// window chip needs that window seeded too — otherwise the refetch escapes to the network and the
// page falls back to its empty state mid-interaction.
const seeded = (entries: SleepEntry[], presets: string[] = ["30d"]) =>
  withApp((qc) => {
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    for (const preset of presets) {
      qc.setQueryData(["sleep", "fam_demo", "mem_self", preset, undefined, undefined], entries);
    }
    // The "Remind me to log sleep" card lists this person's events.
    qc.setQueryData(["events", "fam_demo", "mem_self", "with-off"], []);
  });

// ── Stories ──────────────────────────────────────────────────────────────────────────────────

// No fixtures at all: the active person resolves to "", the sleep query stays disabled, and the
// page renders its first-run BlurredPreview. The verdict band must NOT appear above an empty
// state — it has nothing to conclude and would fight the "log your first night" prompt.
export const Default: Story = {
  decorators: [withApp()],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("heading", { name: /^sleep$/i })).toBeVisible();
    await expect(await canvas.findByText(/no sleep logged yet/i)).toBeVisible();
    // The band's window eyebrow is unique to it — its absence proves no verdict is being
    // asserted over the first-run state.
    await expect(canvas.queryByText(/^last 30 nights$/i)).toBeNull();
  },
};

// The headline finding, stated as a sentence, ahead of any tile.
export const Populated: Story = {
  decorators: [seeded(STEADY_NIGHTS)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The verdict is an h2 under the page title — a summary OF the page, not a rival title.
    const verdict = await canvas.findByRole("heading", { level: 2, name: /consistent sleeper/i });
    await expect(verdict).toBeVisible();
    await expect(verdict).toHaveTextContent(/7h 32m/);
    // …and it names the landmark, so a screen reader announces the finding on entry.
    await expect(canvas.getByRole("region", { name: /consistent sleeper/i })).toBeInTheDocument();
    // The evidence sits under it, so the verdict is checkable rather than asserted. The clock
    // renders in the account's 12/24-hour preference — the same one the reminder's time input
    // uses — so the format isn't pinned here; `formatClockMinutes` owns that (utils.test.ts).
    await expect(
      canvas.getByText(/bedtime averages \d{1,2}:\d{2}(\s?[AP]M)? and wake/i),
    ).toBeVisible();
    // The eyebrow names the window the verdict is true over (30D is the default chip).
    await expect(canvas.getByText(/^last 30 nights$/i)).toBeVisible();
  },
};

// Multi-step: the verdict has to track the summary-window selector, not just the initial render.
// Clicking the 7D chip re-scopes the page and the band's eyebrow follows it.
export const Interactive: Story = {
  decorators: [seeded(STEADY_NIGHTS, ["30d", "7d"])],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/^last 30 nights$/i)).toBeVisible();
    await userEvent.click(canvas.getByRole("tab", { name: "7D" }));
    await expect(await canvas.findByText(/^last 7 nights$/i)).toBeVisible();
    // Still the same finding — a week of the same nights reads the same way.
    await expect(
      await canvas.findByRole("heading", { level: 2, name: /consistent sleeper/i }),
    ).toBeVisible();
  },
};

// All five metric tabs must be reachable. The strip used to share a flex row with the card
// title, where its default min-width:auto stopped it shrinking — so `overflow-x-auto` never
// engaged and the last one rendered outside the card, invisible and unclickable, with no tab
// showing selected while it was the active metric.
export const EveryMetricTabIsReachable: Story = {
  decorators: [seeded(STEADY_NIGHTS)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await canvas.findByRole("heading", { level: 2, name: /consistent sleeper/i });
    for (const label of ["Asleep time", "Time in bed", "Quality", "Awakenings", "Times up to pee", "Time to fall asleep"]) {
      await expect(canvas.getByRole("tab", { name: label })).toBeVisible();
    }
    // The one that used to be unreachable: selecting it re-titles the card.
    await userEvent.click(canvas.getByRole("tab", { name: "Time to fall asleep" }));
    await expect(await canvas.findByText(/time to fall asleep per night/i)).toBeVisible();
  },
};

// Deleting a night destroys its encrypted note, which exists nowhere else. Android and iOS
// always confirmed; web fired the DELETE straight off the icon click.
export const DeleteAsksFirst: Story = {
  decorators: [seeded(STEADY_NIGHTS)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const deletes = await canvas.findAllByRole("button", { name: /^delete the night of/i });
    await userEvent.click(deletes[0]);

    const dialog = within(await screen.findByRole("dialog"));
    await expect(dialog.getByText(/delete sleep entry\?/i)).toBeVisible();
    // The confirm names the night, so it's checkable before it's irreversible.
    await expect(dialog.getByText(/this will remove the night logged for/i)).toBeVisible();

    await userEvent.click(dialog.getByRole("button", { name: /cancel/i }));
    // Backing out leaves every night where it was.
    await expect(
      (await canvas.findAllByRole("button", { name: /^delete the night of/i })).length,
    ).toBe(deletes.length);
  },
};

// A logged night can be corrected in place. Before the PATCH endpoint existed the only repair
// was delete-and-retype, which threw away the note and minted a new entry.
export const EditingANightOpensPrefilled: Story = {
  decorators: [seeded(STEADY_NIGHTS)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const edits = await canvas.findAllByRole("button", { name: /^edit the night of/i });
    await userEvent.click(edits[0]);

    const dialog = within(await screen.findByRole("dialog"));
    await expect(dialog.getByText(/edit this night/i)).toBeVisible();
    // Prefilled from the night being edited, not from today's defaults. The fixture's times are
    // zone-less (parsed in the runner's zone) while the harness displays in Europe/London, so the
    // expected clock goes through the same formatter the dialog uses — a literal "23:10" only held
    // on a machine whose zone happened to match London's.
    await expect(dialog.getByLabelText(/^bedtime$/i)).toHaveValue(zonedHhmm(STEADY_NIGHTS[0].sleep_start));
    await expect(dialog.getByLabelText(/^wake time$/i)).toHaveValue(zonedHhmm(STEADY_NIGHTS[0].sleep_end));
    // The scale is announced as a labelled radio group, not five bare digits.
    await expect(dialog.getByRole("radiogroup", { name: /quality/i })).toBeInTheDocument();
    await expect(dialog.getByRole("radio", { name: /4 — good/i })).toBeChecked();
    // And it can be abandoned without saving.
    await expect(dialog.getByRole("button", { name: /^cancel$/i })).toBeVisible();
  },
};

// A night can be opened. `sleep_start`/`sleep_end`, latency, nocturia and the hypnogram are
// all stored per night and were only ever averaged into the schedule card or buried in a
// collapsed weekly accordion — this is where a single night is actually readable.
export const OpeningANight: Story = {
  decorators: [seeded(STEADY_NIGHTS)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const rows = await canvas.findAllByRole("button", { name: /12 min to sleep/i });
    await userEvent.click(rows[0]);

    const dialog = within(await screen.findByRole("dialog"));
    // The night's OWN clock times, not the window's average bedtime.
    await expect(dialog.getByText(/^In bed .*–.*\.$/)).toBeVisible();
    await expect(dialog.getByText("7h 32m")).toBeVisible();
    await expect(dialog.getByText(/quality 4\/5/i)).toBeVisible();
    // Per-night figures the page never showed anywhere else.
    await expect(dialog.getByText(/time to fall asleep/i)).toBeVisible();
    await expect(dialog.getByText("Reported asleep")).toBeVisible();
    await expect(dialog.getByText("Sleep efficiency unavailable — awake time wasn't measured.")).toBeVisible();
    // Both actions live here, so the row doesn't need to carry the whole night.
    await expect(dialog.getByRole("button", { name: /^edit$/i })).toBeVisible();
    await expect(dialog.getByRole("button", { name: /^delete$/i })).toBeVisible();
  },
};

// A failed fetch is not an empty account. Queries don't retry, so one 500 used to tell someone
// with years of history that they had never logged a night — and offer to onboard them.
export const FetchFailure: Story = {
  decorators: [
    withApp((qc) => {
      // Members resolve (so the sleep query is enabled) but no sleep is seeded, so the real
      // fetch runs and fails in jsdom — exactly the shape of a dropped request.
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["events", "fam_demo", "mem_self", "with-off"], []);
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/couldn't load your sleep/i)).toBeVisible();
    await expect(canvas.getByRole("button", { name: /try again/i })).toBeVisible();
    // The first-run prompt must NOT be what a broken request looks like.
    await expect(canvas.queryByText(/no sleep logged yet/i)).toBeNull();
  },
};

// Three nights is data, but it isn't a pattern: the band says so in `neutral` rather than
// manufacturing a verdict out of a handful of readings.
export const SparseData: Story = {
  decorators: [seeded(SPARSE_NIGHTS)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("heading", { level: 2, name: /not enough nights logged yet/i }),
    ).toBeVisible();
    await expect(canvas.getByText(/3 logged nights in this window/i)).toBeVisible();
    // No verdict is asserted off three nights.
    await expect(canvas.queryByText(/consistent sleeper/i)).toBeNull();
  },
};
