import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { demoMembers, withApp, pageParameters } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { addDays } from "@/lib/workouts";
import { today } from "@/lib/utils";
import type {
  ExerciseCatalogItem,
  WorkoutGoal,
  WorkoutRoutine,
  WorkoutSession,
  WorkoutSet,
} from "@/lib/types";
import { ExercisePage } from "./ExercisePage";
import { completeHistoryOf } from "@/lib/historyPage";

// ExercisePage reads the globally-selected person via useMemberRoute → useActiveMember, which
// throws outside an ActiveMemberProvider. We render the *Strength* sub-view (the overview-only
// TrainingCalendarCard walks a date range with a non-monotonic addDays() loop that OOMs under a
// UTC+ test env; Strength skips it and renders the same shell safely).
function ExercisePageStory() {
  return (
    <ActiveMemberProvider>
      <ExercisePage view="strength" />
    </ActiveMemberProvider>
  );
}

// ── A realistic 5-week training history so the page renders POPULATED (like the design mockups):
//    the acute:chronic gauge (needs >20 days of history), weekly muscle-set landmarks, the volume
//    trend, per-exercise progression and the planning rail all light up.
function cat(name: string, primary: string[], secondary: string[]): ExerciseCatalogItem {
  return {
    id: `cat_${name.replace(/\s+/g, "_").toLowerCase()}`,
    name,
    measurement_type: "weight_reps",
    category: "strength",
    primary_muscles: primary,
    secondary_muscles: secondary,
    equipment: null,
    mechanic: null,
    force: null,
    met: 6,
    default_unit: null,
    is_distance_based: false,
    verified: true,
    is_custom: false,
  };
}

const CATALOG: ExerciseCatalogItem[] = [
  cat("Bench press", ["chest"], ["triceps", "shoulders"]),
  cat("Overhead press", ["shoulders"], ["triceps"]),
  cat("Triceps pushdown", ["triceps"], []),
  cat("Barbell row", ["back"], ["biceps", "lats"]),
  cat("Lat pulldown", ["lats"], ["biceps"]),
  cat("Biceps curl", ["biceps"], []),
  cat("Back squat", ["quadriceps"], ["glutes"]),
  cat("Leg press", ["quadriceps"], ["glutes"]),
];

const TEMPLATES: Record<string, [string, [number, number][]][]> = {
  "Push day": [
    ["Bench press", [[60, 8], [62.5, 6], [60, 8]]],
    ["Overhead press", [[40, 8], [40, 7]]],
    ["Triceps pushdown", [[25, 12], [25, 12]]],
  ],
  "Pull day": [
    ["Barbell row", [[70, 8], [72.5, 8], [70, 8]]],
    ["Lat pulldown", [[55, 10], [55, 10]]],
    ["Biceps curl", [[15, 12], [15, 10]]],
  ],
  "Leg day": [
    ["Back squat", [[100, 5], [102.5, 5], [100, 5]]],
    ["Leg press", [[160, 10], [160, 10]]],
  ],
  "Upper day": [
    ["Bench press", [[57.5, 8], [57.5, 8]]],
    ["Barbell row", [[65, 10], [65, 10]]],
    ["Biceps curl", [[14, 12], [14, 12]]],
  ],
};

function buildSessions(): WorkoutSession[] {
  const week: [string, number][] = [
    ["Push day", 0],
    ["Pull day", 2],
    ["Leg day", 4],
    ["Upper day", 6],
  ];
  const out: WorkoutSession[] = [];
  let n = 0;
  for (let w = 0; w < 5; w += 1) {
    for (const [title, dow] of week) {
      n += 1;
      const on = addDays(today(), -(w * 7 + dow));
      out.push({
        id: `wk_${n}`,
        member_id: "mem_self",
        performed_on: on,
        activity_type: "strength_training",
        status: "completed",
        started_at: `${on}T18:00:00Z`,
        ended_at: `${on}T18:54:00Z`,
        source: "manual",
        position: 0,
        title,
        // Non-null on purpose: with every optional field null, the Undo payload assertion
        // in DeleteOffersUndo could not tell `notes: s.notes` from a hard-coded `notes: null`.
        notes: "felt strong",
        exercises: TEMPLATES[title].map(([name, sets], ei) => ({
          id: `we_${n}_${ei}`,
          catalog_item_id: null,
          name,
          measurement_type: "weight_reps",
          superset_group: null,
          rest_seconds: 90,
          note: null,
          sets: sets.map(([weight, reps], si) => ({
            id: `ws_${n}_${ei}_${si}`,
            set_type: "working",
            completed: true,
            weight,
            reps,
            distance_m: null,
            duration_seconds: null,
            rpe: 8,
            rir: 2,
            note: null,
          })),
        })),
      });
    }
  }
  return out;
}

const GOAL: WorkoutGoal = {
  member_id: "mem_self",
  weekly_sessions_target: 4,
  weekly_active_minutes_target: 150,
  weekly_sets_target: 20,
  weekly_distance_m_target: null,
  max_hr_override: null,
  resting_hr: 52,
};

const ROUTINES: WorkoutRoutine[] = [
  { id: "rt_push", name: "Push A", activity_type: "strength_training", member_id: "mem_self", notes: null, exercises: [], shared: false },
  { id: "rt_pull", name: "Pull B", activity_type: "strength_training", member_id: "mem_self", notes: null, exercises: [], shared: false },
  { id: "rt_legs", name: "Legs", activity_type: "strength_training", member_id: "mem_self", notes: null, exercises: [], shared: false },
];

// A GPS-tracked run logged today. Deleting it drops the route blob server-side, so Undo can't
// put the track back — the case the delete confirm has to be honest about. It's a cardio-family
// activity, so it only shows on the Cardio view (the Strength stories never see it).
const ROUTED_RUN: WorkoutSession = {
  id: "wk_route",
  member_id: "mem_self",
  performed_on: today(),
  activity_type: "running",
  status: "completed",
  started_at: `${today()}T07:00:00Z`,
  ended_at: `${today()}T07:41:00Z`,
  source: "device", // what an imported GPX/TCX/FIT route is stamped with
  position: 0,
  title: "Riverside loop",
  notes: null,
  exercises: [],
  has_route: true,
  total_distance_m: 8200,
  elevation_gain_m: 64,
  elevation_loss_m: 61,
  moving_seconds: 2460,
  break_count: 0,
};

// Seeded per-STORY rather than on meta: decorators compose rather than replace, so a story
// that needs a different history can't just add a second `withApp` (that would nest a
// MemoryRouter inside another, which React Router refuses).
const decorate = (sessions: WorkoutSession[]): Decorator =>
  withApp((qc) => {
    const day = today();
    const windowStart = addDays(day, -29); // trendDays (30) − 1
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(["workouts", "fam_demo", "mem_self", windowStart, day], completeHistoryOf(sessions));
    qc.setQueryData(["workouts", "fam_demo", "mem_self", "all-time"], completeHistoryOf(sessions));
    qc.setQueryData(["exercise-catalog", "fam_demo", "browse", "muscles"], CATALOG);
    qc.setQueryData(["workout-goal", "fam_demo", "mem_self"], GOAL);
    qc.setQueryData(["routines", "fam_demo"], ROUTINES);
    qc.setQueryData(["connections", "fam_demo"], []);
    qc.setQueryData(["plans", "fam_demo"], []);
    // The run's track, empty — the map isn't what these stories are about, and a seeded key
    // keeps RouteCard off the network.
    qc.setQueryData(["workout-route", "fam_demo", ROUTED_RUN.id], { points: [] });
    // No device readings, so the wearables / HR-zone cards stay out of the Cardio view.
    qc.setQueryData(["measurements", "fam_demo", "mem_self"], []);
  });

// The 5-week history every story but the PR-width one runs on.
const SESSIONS: WorkoutSession[] = [...buildSessions(), ROUTED_RUN];

const meta = {
  title: "Pages/Exercise",
  component: ExercisePageStory,
  parameters: pageParameters,
} satisfies Meta<typeof ExercisePageStory>;

export default meta;
type Story = StoryObj<typeof meta>;

// The mocked api records every mutation's submitted body (.storybook/vitest.setup.ts), which is
// the only way to see what a page actually SENT: the mock echoes any body back as the created
// entity, and the list refetch fails in the network-less harness, so neither the toast nor the
// DOM can tell a complete payload from a lossy one — or a fired DELETE from a cancelled one.
type MutationCall = { method: string; body?: Record<string, unknown> };
const sent = (method: string): MutationCall[] =>
  ((globalThis as { __storyMutations?: MutationCall[] }).__storyMutations ?? []).filter(
    (c) => c.method === method,
  );

// The desktop workspace grid declared only `lg:grid-cols-[minmax(0,1fr)_340px]`, so below
// `lg` its single implicit track was `auto` — max-content — and the analytics column pushed the
// page to a 535px layout viewport on a 390px phone, which the browser answered by rendering
// everything ~27% smaller (no scrollbar, so nothing looked wrong). The base `grid-cols-1` is
// `repeat(1, minmax(0,1fr))`, the clamp that was missing.
//
// This sweeps the WHOLE rendered page rather than the one grid that was reported, because the
// first fix left an identical unclamped sibling two hundred lines up (the Exercise-progress /
// 1RM two-up) and the page still overflowed a 390px phone by 18px with a green test beside it.
// A breakpoint-only `grid-cols-*` is the bug; the base declaration is the fix. jsdom does no
// layout (scrollWidth/clientWidth are always 0), so the guard is on the declarations.
const expectEveryGridDeclaresABaseTrack = async (canvasElement: HTMLElement) => {
  const unclamped = Array.from(canvasElement.querySelectorAll('[class*="grid-cols-"]'))
    .map((el) => el.getAttribute("class") ?? "")
    .filter(
      (cls) =>
        /(^|\s)(sm|md|lg|xl):grid-cols-/.test(cls) && !/(^|\s)grid-cols-[\w[]/.test(cls),
    );
  await expect(unclamped).toEqual([]);
};

export const Default: Story = {
  decorators: [decorate(SESSIONS)],
  // The seeded "Push day" strength session renders in the day's SessionCard.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const session = await canvas.findAllByText(/push day/i);
    await expect(session.length).toBeGreaterThan(0);

    await expectEveryGridDeclaresABaseTrack(canvasElement);
  },
};

// Multi-step: the demo role is "owner" so the WriteGate hero buttons render. Clicking the outline
// "Log" button opens the shared AddWorkoutDialog (a Radix dialog in a portal) — OPEN-only.
export const Interactive: Story = {
  decorators: [decorate(SESSIONS)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /^log$/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(await within(dialog).findByText(/log a workout/i)).toBeVisible();
  },
};

// A workout is every set, load, RPE and note of a session, and the trash icon sits a row above
// the next card's identical one. Android and iOS always confirmed; web fired the DELETE straight
// off the click.
export const DeleteAsksFirst: Story = {
  decorators: [decorate(SESSIONS)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const body = within(document.body);
    const deletesSent = sent("deleteWorkout").length;
    const deletes = await canvas.findAllByRole("button", { name: /^delete workout$/i });
    await userEvent.click(deletes[0]);

    const dialog = within(await body.findByRole("dialog"));
    await expect(dialog.getByRole("heading", { name: /^delete workout$/i })).toBeVisible();
    // The confirm names the session, so it's checkable before it's irreversible.
    await expect(dialog.getByText(/^Delete “Push day”\?$/)).toBeVisible();

    await userEvent.click(dialog.getByRole("button", { name: /^cancel$/i }));
    // Backing out leaves the session card exactly where it was...
    await expect(
      (await canvas.findAllByRole("button", { name: /^delete workout$/i })).length,
    ).toBe(deletes.length);
    await expect((await canvas.findAllByText(/push day/i)).length).toBeGreaterThan(0);
    // ...and, the part the card can't show: no DELETE was ever sent. Confirm keeps the dialog up
    // until the mutation settles, so once it's gone a mis-wired Cancel would already have fired.
    await waitFor(() => expect(body.queryByRole("dialog")).toBeNull());
    await expect(sent("deleteWorkout").length).toBe(deletesSent);
  },
};

// Confirming still removes real data, so the toast carries the way back: Undo re-POSTs the
// session that was captured before the DELETE.
export const DeleteOffersUndo: Story = {
  decorators: [decorate(SESSIONS)],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const body = within(document.body);
    await userEvent.click((await canvas.findAllByRole("button", { name: /^delete workout$/i }))[0]);

    const dialog = within(await body.findByRole("dialog"));
    // A strength session has no GPS track, so this one really is recoverable — no warning.
    await expect(dialog.queryByText(/gps track/i)).toBeNull();
    await userEvent.click(dialog.getByRole("button", { name: /^delete$/i }));

    await userEvent.click(await body.findByRole("button", { name: /^undo$/i }));
    await expect(await body.findByText(/workout restored/i)).toBeVisible();

    // "Restored" has to mean the whole workout, so assert the re-POST itself: every field the
    // create endpoint takes, down to each set's load, reps and RPE. A dropped `exercises` mapping
    // (or a quietly dropped note) still toasts, and is still a total loss of the session.
    const day = today();
    await expect(sent("logWorkout").slice(-1)[0]?.body).toEqual({
      member_id: "mem_self",
      performed_on: day,
      activity_type: "strength_training",
      status: "completed",
      started_at: `${day}T18:00:00Z`,
      ended_at: `${day}T18:54:00Z`,
      source: "manual",
      title: "Push day",
      notes: "felt strong",
      class_name: null,
      studio: null,
      instructor: null,
      duration_min: null,
      exercises: TEMPLATES["Push day"].map(([name, sets]) => ({
        catalog_item_id: null,
        name,
        measurement_type: "weight_reps",
        superset_group: null,
        rest_seconds: 90,
        note: null,
        sets: sets.map(([weight, reps]) => ({
          set_type: "working",
          completed: true,
          weight,
          reps,
          distance_m: null,
          duration_seconds: null,
          rpe: 8,
          rir: 2,
          note: null,
        })),
      })),
    });
  },
};

// The one thing Undo can't put back: DELETE drops the route blob server-side, so a routed
// session says so up front instead of promising a recovery that won't happen.
export const RoutedDeleteWarnsAboutTheTrack: Story = {
  decorators: [decorate(SESSIONS)],
  render: () => (
    <ActiveMemberProvider>
      <ExercisePage view="cardio" />
    </ActiveMemberProvider>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click((await canvas.findAllByRole("button", { name: /^delete workout$/i }))[0]);

    const dialog = within(await within(document.body).findByRole("dialog"));
    await expect(
      dialog.getByText(
        /^Delete “Riverside loop”\? Its GPS track is deleted with it and can't be restored\.$/,
      ),
    ).toBeVisible();
  },
};

// ── Progress-tile fixture. `exercisePRs` reports the LARGEST single-session volume, so pinning the
//    acceptance numbers exactly — 148,750 kg best volume AND 122.5 kg best e1RM — takes one
//    deliberately synthetic block (17 × 100 reps at 87.5 kg): any load big enough to reach a
//    six-figure session volume in few sets would also drag the e1RM far past 122.5. Nobody
//    trains like this; the point is that the widest values the four tiles can ever carry are
//    the ones on screen.
const HEAVY_PR: WorkoutSession = {
  id: "wk_heavy",
  member_id: "mem_self",
  performed_on: addDays(today(), -10), // outside this week, so it can't collide with the hero
  activity_type: "strength_training",
  status: "completed",
  started_at: null,
  ended_at: null,
  source: "manual",
  position: 0,
  title: "Volume block",
  notes: null,
  exercises: [
    {
      id: "we_heavy",
      catalog_item_id: null,
      name: "Leg press",
      measurement_type: "weight_reps",
      superset_group: null,
      rest_seconds: null,
      note: null,
      sets: Array.from(
        { length: 17 },
        (_, i): WorkoutSet => ({
          id: `ws_heavy_${i}`,
          set_type: "working",
          completed: true,
          weight: 87.5,
          reps: 100,
          distance_m: null,
          duration_seconds: null,
          rpe: null,
          rir: null,
          note: null,
        }),
      ),
    },
  ],
};

// The Exercise progress card, and nothing else that could own the same numbers.
function progressCard(canvasElement: HTMLElement): HTMLElement {
  const label = within(canvasElement).getByText("Exercise progress");
  // SectionCard: Card > header div > SectionLabel <p>.
  return label.parentElement?.parentElement as HTMLElement;
}

// The value <p> of one stat tile, found via its eyebrow so the assertion never depends on
// the host's number formatting.
function tileValue(card: HTMLElement, label: string): HTMLElement {
  return within(card).getByText(label).nextElementSibling as HTMLElement;
}

// The four Exercise-progress tiles put a 24px numeral in a `truncate`d <p> inside a
// `sm:grid-cols-4` grid whose breakpoint keys off the VIEWPORT, not the ~320px card it sits
// in — so on the desktop default every four-digit volume rendered as "1,5...", with no
// tooltip and no way to read it. jsdom does no layout (scrollWidth/clientWidth are always 0),
// so the guard is on the two declarations that CAUSED the clip: the value must not be
// truncated, and the tiles must not go four-up on a viewport breakpoint.
export const StatTilesNeverClip: Story = {
  decorators: [decorate([HEAVY_PR])],
  play: async ({ canvasElement }) => {
    await within(canvasElement).findByText("Exercise progress");
    const card = progressCard(canvasElement);

    const volume = tileValue(card, "Best volume");
    // The whole number is there, separator and unit included (host locale may vary).
    await expect(volume.textContent).toMatch(/^148\D?750 kg$/);
    // …and nothing is hiding the tail of it.
    await expect(volume.className.split(/\s+/)).not.toContain("truncate");
    await expect(volume.className).toMatch(/overflow-wrap:anywhere/);

    // The tile grid stays two-up: `sm:` is the viewport, and the viewport is not this card.
    const grid = volume.parentElement?.parentElement as HTMLElement;
    await expect(grid.className.split(/\s+/)).toContain("grid-cols-2");
    await expect(grid.className).not.toMatch(/grid-cols-4/);

    // The e1RM tile carries a decimal, so it is the next-widest — same guarantee.
    const e1rm = tileValue(card, "Best e1RM");
    await expect(e1rm.textContent).toBe("122.5 kg");
    await expect(e1rm.className.split(/\s+/)).not.toContain("truncate");

    // Second half: a native <select> is as wide as its longest <option>, and an exercise
    // name may be 160 chars (WorkoutExerciseIn.name), so this control overflowed a 390px page.
    // It must be free to SHRINK (min-w-0) and must not be clamped by a VIEWPORT-keyed max-width —
    // A viewport-keyed sm max-width was the first fix and it overflowed the 288px header at 1366,
    // repeating the very anti-pattern the tile grid above exists to condemn.
    const picker = card.querySelector("select") as HTMLSelectElement;
    await expect(picker).not.toBeNull();
    await expect(picker.className.split(/\s+/)).toContain("min-w-0");
    await expect(picker.className).not.toMatch(/(?:^|\s)(?:sm|md|lg|xl):max-w-/);
  },
};

// Duplication: `Latest route` features the newest routed session at the top of Cardio,
// and that same session's day card sat right below it — two maps and two per-kilometre splits
// tables for one ride, which on a 131 km import made an 11,361px page. The day card now
// collapses the repeat; every other routed session keeps its route inline.
export const FeaturedRouteIsNotRenderedTwice: Story = {
  decorators: [decorate(SESSIONS)],
  render: () => (
    <ActiveMemberProvider>
      <ExercisePage view="cardio" />
    </ActiveMemberProvider>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("region", { name: /latest route/i })).toBeVisible();
    // The Cardio view renders a different set of cards, so sweep its grids too.
    await expectEveryGridDeclaresABaseTrack(canvasElement);
    // The same session's day card is on screen too (its Delete button proves it rendered)…
    await canvas.findByRole("button", { name: /^delete workout$/i });
    // …but it no longer mounts a second copy of the route. "Avg pace" is one of RouteCard's
    // four summary stats, so it counts mounted route cards.
    await expect(canvas.getAllByText("Avg pace").length).toBe(1);

    // Collapsed, not dropped: the day card can still open the same route on demand.
    await userEvent.click(await canvas.findByRole("button", { name: /route detail/i }));
    await waitFor(() => expect(canvas.getAllByText("Avg pace").length).toBe(2));
  },
};
