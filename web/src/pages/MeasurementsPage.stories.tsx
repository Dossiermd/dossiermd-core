import type { Meta, StoryObj, Decorator } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoFeatureFlags, demoMeasurements, demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { measurementReadsKey } from "@/lib/tileSeries";
import { measurementContains, measurementFetchBounds, rangeFetchBounds } from "@/lib/timeRange";
import { rawSeriesQuery } from "@/lib/useMeasurementSeries";
import { effectiveTimeZone } from "@/lib/utils";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { MeasurementsPage } from "./MeasurementsPage";

// MeasurementsPage resolves the globally-selected person via useMemberRoute → useActiveMember,
// which throws unless an ActiveMemberProvider is present (it is NOT part of withApp). The
// provider depends on the Auth/Unit/Query contexts, so it renders INSIDE them: innermost (first)
// decorator, withApp outermost (last). Populated: seeding members makes the active person resolve
// to mem_self, and seeding that person's weight series renders the chart + sparklines.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

const meta = {
  title: "Pages/Measurements",
  component: MeasurementsPage,
  parameters: pageParameters,
  decorators: [
    withActiveMember,
    withApp((qc) => {
      const range = { preset: "14d" };
      const window = measurementFetchBounds(range, effectiveTimeZone());
      qc.setQueryData(["feature-flags"], { ...demoFeatureFlags, medications: true, supplements: true });
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(measurementReadsKey("fam_demo", "mem_self", true), { days: [], latest: null, raw: demoMeasurements });
      qc.setQueryData(["measurements", "fam_demo", "mem_self", "recent", "weight", ""], demoMeasurements);
      qc.setQueryData(
        rawSeriesQuery("fam_demo", "mem_self", "weight", null, window).queryKey,
        demoMeasurements.filter((m) => measurementContains(Date.parse(m.measured_at), window)),
      );
      qc.setQueryData(
        ["measurements", "fam_demo", "mem_self", "summary", "weight", "", window.start, window.end, window.tz],
        [],
      );
      qc.setQueryData(["metric-ranges", "fam_demo", "mem_self"], []);
      qc.setQueryData(["measurement-annotations", "fam_demo", "mem_self"], []);
      const regimenWindow = rangeFetchBounds(range);
      for (const source of ["regimen-intakes", "regimen-doses", "regimen-episodes"]) {
        qc.setQueryData([source, "fam_demo", "mem_self", regimenWindow.start, regimenWindow.end ?? ""], []);
      }
      // Regimen overlay source data. Seeded for every story because the overlay's queries
      // are DISABLED until the toggle is on — an unseeded key would escape to the network
      // the moment a story turns it on, and the page would fall into its error branch.
      qc.setQueryData(
        ["regimen-supplements", "fam_demo", "mem_self"],
        [
          {
            id: "sup1",
            member_id: "mem_self",
            kind: "medication",
            active: true,
            frequency: "daily",
            is_course: false,
            course_complete: false,
            days_remaining: null,
            started_on: "2020-01-01",
            ended_on: null,
            spans: [{ started_on: "2020-01-01", ended_on: null }],
            name: "Lisinopril",
            dose: 10,
            dose_unit: "mg",
            exclude_from_processing: false,
          },
        ],
      );
    }),
  ],
} satisfies Meta<typeof MeasurementsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  // The seeded weight series surfaces as a labelled metric (sparkline tile / chart / picker).
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const weight = await canvas.findAllByText(/weight/i);
    await expect(weight.length).toBeGreaterThan(0);
  },
};

export const Interactive: Story = {
  // Open the primary "Log measurement" add-dialog (WriteGate renders it for the owner demo role)
  // and assert the Radix dialog appeared — it portals to document.body. Opening only; no submit.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /log measurement/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(await within(dialog).findByText(/record a measurement/i)).toBeVisible();
  },
};

/**
 * The regimen overlay, driven the way a user drives it: the toggle starts off (so the four
 * decrypt-and-audit queries never fire for someone who does not want it), and turning it on
 * reveals one chip per regimen item plus the lane strip under the chart.
 *
 * The overlay queries are seeded for the window the "14d" default resolves to; storyTests
 * clears localStorage between stories, so the toggle always starts from the CODE default.
 */
export const RegimenOverlay: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const toggle = await canvas.findByRole("button", { name: /regimen/i });
    await expect(toggle).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(toggle);
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
    // Turning it on fetches the regimen and offers one chip per lane, each individually
    // toggleable. That is the full page wiring: hook → feature-flag filter → selection.
    //
    // The lane STRIP itself is asserted in MeasurementChart.stories.tsx (WithRegimenLanes).
    // Seed the chart and recent-reading probe too: a failed read replaces the overlay
    // with LoadError, so a populated overlay story needs successful measurement reads.
    const chip = await canvas.findByRole("button", { name: /Lisinopril 10 mg/ });
    await expect(chip).toHaveAttribute("aria-pressed", "true");

    // Deselecting the LAST remaining lane means "off", not "on and showing nothing" — the
    // chip row collapses back to the bare toggle.
    await userEvent.click(chip);
    await expect(canvas.queryByRole("button", { name: /Lisinopril 10 mg/ })).toBeNull();
    await expect(toggle).toHaveAttribute("aria-pressed", "false");
  },
};
