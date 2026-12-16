import type { Meta, StoryObj } from "@storybook/react";
import { expect, fn, userEvent, within } from "storybook/test";
import { demoUnit, withApp } from "../../.storybook/withApp";
import { today } from "@/lib/utils";
import { emptySet } from "@/lib/workouts";
import type { WorkoutExercise } from "@/lib/types";
import { AddWorkoutDialog } from "./AddWorkoutDialog";

// The live session is the product's only full-SCREEN surface — the thing you stare at between
// sets, often one-handed. It shipped as a full-bleed single column: fields stretched the whole
// window (a ~340px box for a three-character rep count), DialogContent's grid distributed ~350px
// of vertical voids between the blocks, and the elapsed clock — the one number a full-screen mode
// is FOR — was 13px in a corner. jsdom has no layout, so these stories pin the layout CONTRACT
// (the constrained column, the capped fields, the promoted clock); the pixel check is the spec's
// screenshot pass at 1366×900 / 390×844.
const BENCH: WorkoutExercise = {
  catalog_item_id: null,
  name: "Bench press",
  measurement_type: "weight_reps",
  superset_group: null,
  rest_seconds: 90,
  note: null,
  // Live mode starts every set un-ticked — you tick as you go.
  sets: [{ ...emptySet(), completed: false }],
};

// A cardio row has no effort column, so capping every numeric field left it with nothing that
// grows: the tick/more/trash controls detached from the row's right edge (measured 195–365px
// short at 768 and 1366) while strength rows stayed flush.
const ROW: WorkoutExercise = {
  catalog_item_id: null,
  name: "Rowing machine",
  measurement_type: "distance_duration",
  superset_group: null,
  rest_seconds: null,
  note: null,
  sets: [{ ...emptySet(), completed: false }],
};

const meta = {
  title: "Shared/Add workout dialog",
  component: AddWorkoutDialog,
  args: {
    familyId: demoUnit.id,
    memberId: "mem_self",
    loggedOn: today(),
    open: true,
    onOpenChange: fn(),
  },
  decorators: [withApp()],
} satisfies Meta<typeof AddWorkoutDialog>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The full-screen live session, one exercise in. */
export const LiveSession: Story = {
  args: { live: true, initialExercises: [BENCH] },
  play: async () => {
    const body = within(document.body);
    const dialog = await body.findByRole("dialog");
    const view = within(dialog);
    await expect(view.getByText(/workout in progress/i)).toBeVisible();
    await expect(
      await view.findByRole("link", { name: /how ready are you today/i }),
    ).toHaveAttribute("href", "/assessments/mem_self?take=readiness_checkin");

    // The surface is full-screen; the FORM is one readable column, top-packed. The dialog's own
    // grid must hold exactly ONE row — a fixed `h-dvh` stretches auto rows, which is what opened
    // the voids between the blocks.
    const columns = dialog.querySelectorAll(":scope > div");
    await expect(columns.length).toBe(1);
    const column = columns[0] as HTMLElement;
    await expect(column.className).toContain("max-w-[720px]");
    await expect(column.className).toContain("mx-auto");
    await expect(column.className).toContain("flex-col");

    // The elapsed clock is the headline, not a footnote.
    const clock = view.getByRole("timer");
    await expect(clock).toHaveTextContent(/^\d+:\d\d$/);
    await expect(clock.className).toContain("text-2xl");

    // Set fields are sized to their content (three characters), never to the window. `flex-1`
    // stays so they still shrink into a 390px phone row. DecimalInput has an inner wrapper;
    // inspect the positioning wrapper that owns the field's width.
    for (const label of ["kg", "reps"]) {
      const field = view.getByLabelText(label).closest("div.relative") as HTMLElement;
      await expect(field.className).toContain("max-w-[6rem]");
      await expect(field.className).toContain("flex-1");
    }

    // Live mode keeps its ≥44px touch targets (the phone is the primary logging surface).
    await expect(view.getByRole("button", { name: /mark complete/i }).className).toContain(
      "size-11",
    );
  },
};

/** Cardio in live mode — the two layout contracts the capped fields + centred column broke. */
export const LiveCardioSession: Story = {
  args: { live: true, initialExercises: [ROW] },
  play: async () => {
    const body = within(document.body);
    const dialog = await body.findByRole("dialog");
    const view = within(dialog);

    // Cardio fields are capped like every other set field…
    const distance = view.getByLabelText("km").closest("div.relative") as HTMLElement;
    await expect(distance.className).toContain("max-w-[6rem]");
    const duration = view.getByLabelText(/duration \(mm:ss/i).parentElement as HTMLElement;
    await expect(duration.className).toContain("max-w-[6rem]");

    // …so the row needs exactly one grower to keep the tick/more/trash controls on the right
    // edge. A strength row gets it from the effort column; a cardio row has no effort column.
    const row = duration.parentElement as HTMLElement;
    const growers = [...row.children].filter((el) => el.className.includes("sm:flex-1"));
    await expect(growers.length).toBe(1);
    await expect(row.querySelector("[aria-label='RPE'], [aria-label='RIR']")).toBeNull();

    // Ticking the set starts rest. In LIVE mode the bar's parent is the centred 720px column, so
    // the bleed must be cancelled once that max-width actually narrows it (md+) — otherwise it
    // renders as a 768px strip floating ~300px shy of each screen edge. Below md the column IS
    // the screen, so the bleed has to survive: a sticky action bar inset by 24px on a phone reads
    // as broken. Both halves are pinned, because dropping the bleed outright was the first fix
    // and it silently regressed mobile.
    await userEvent.click(view.getByRole("button", { name: /mark complete/i }));
    const bar = (await view.findByText(/^Rest \d+:\d\d$/)).closest("div.sticky") as HTMLElement;
    await expect(bar.className).toContain("bottom-0");
    await expect(bar.className).toContain("-mx-6");
    await expect(bar.className).toContain("md:mx-0");
    await expect(bar.className).toContain("md:px-0");
  },
};

/**
 * The MODAL (non-live) counterpart of the rest bar. Its parent is the dialog itself, so the
 * bleed is correct at every width and must NOT carry the live column's md+ reset — without this
 * story, only one branch of `liveMode ? … : …` was pinned.
 */
export const ModalRestBarKeepsItsBleed: Story = {
  args: { initialExercises: [BENCH] },
  play: async () => {
    const dialog = await within(document.body).findByRole("dialog");
    const view = within(dialog);
    // The modal starts its sets ticked, so the control reads "Mark incomplete" here — untick it
    // and tick it again to run the same completion chain the live story exercises.
    const tick = view.getByRole("button", { name: /mark (in)?complete/i });
    if (/incomplete/i.test(tick.getAttribute("aria-label") ?? "")) await userEvent.click(tick);
    await userEvent.click(view.getByRole("button", { name: /mark complete/i }));
    const bar = (await view.findByText(/^Rest \d+:\d\d$/)).closest("div.sticky") as HTMLElement;
    await expect(bar.className).toContain("-mx-6");
    await expect(bar.className).toContain("px-6");
    await expect(bar.className).not.toContain("md:mx-0");
  },
};
