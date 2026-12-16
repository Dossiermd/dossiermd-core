import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import type { Report } from "@/lib/types";
import { effectiveTimeZone } from "@/lib/utils";
import { ReportsPage } from "./ReportsPage";

// The Reports builder (Data → Reports). We seed the members list, one saved template,
// one schedule, and the live-preview report query for the default selection (self,
// ALL sections, default windows → windowDays null). Sections in the seeded report are
// scoped to what carries fixture data, so the preview renders real blocks.
const previewReport: Report = {
  member_name: "Jane Doe",
  generated_at: "2026-01-10T09:00:00Z",
  expires_at: "2026-01-10T09:00:00Z",
  sections: ["profile", "records", "nutrition", "sleep", "assessments"],
  window_days: null,
  profile: {
    name: "Jane Doe",
    sex: "female",
    birth_year: 1990,
    is_deceased: false,
    deceased_on: null,
    deceased_on_approximate: false,
    blood_type: null,
  },
  records: [],
  measurements: [],
  labs: [],
  immunizations: [],
  hereditary: [],
  supplements: [],
  treatments: [],
  lifestyle: null,
  nutrition: [
    {
      day: "2026-01-09",
      entries: [
        {
          meal: "breakfast",
          name: "Porridge",
          calories: 350,
          protein_g: 12,
          carbs_g: 60,
          fat_g: 7,
          source: "catalog",
          estimated: false,
        },
        // One estimated row, so the story exercises the "approx" marker and the legend.
        {
          meal: "lunch",
          name: "Chicken salad bowl",
          calories: 480,
          protein_g: 30,
          carbs_g: 20,
          fat_g: 26,
          source: "photo_estimate",
          estimated: true,
        },
      ],
      // 480 of 830 kcal came from the estimated row.
      estimated_share: 0.578,
      total_calories: 830,
      total_protein_g: 42,
      total_carbs_g: 80,
      total_fat_g: 33,
    },
  ],
  exercise: [],
  sleep: {
    nights_logged: 1,
    eligible_nights: 1,
    in_bed_nights: 0,
    avg_in_bed_min: null,
    avg_duration_min: 450,
    avg_quality: 4,
    nights: [{ night_of: "2026-01-09", duration_basis: "reported", in_bed_min: null, legacy_duration_min: null, duration_min: 450, quality: 4, awakenings: 1 }],
  },
  assessments: [
    {
      questionnaire_key: "phq9",
      label: "PHQ-9 depression screen",
      taken_on: "2026-01-05",
      score: 4,
      max_score: 27,
      severity: "none",
      interpretation: "Minimal depression",
    },
  ],
  documents: [],
  cycle: null,
  triggers: [],
  nutrition_note:
    "Some entries below were estimated from a photo or a written description rather than measured or looked up, and are marked \u201capprox\u201d. Treat them as rough.",
};

// The preview query key is the SELECTED sections joined in REPORT_SECTIONS order. A fresh report
// holds only the SAFE sections (no relatives, food diary, assessments, cycle or triggers),
// so the default key is the safe list and ticking Food diary + Assessment scores moves to the
// second key — both are seeded so the story renders either selection. Only sections the demo
// flags allow are sent, and the demo has no `treatments` flag, so that section is not in the key.
const SAFE_SECTIONS = "profile,records,measurements,labs,supplements,lifestyle,exercise,sleep,documents";
const WITH_DIARY_AND_SCORES =
  "profile,records,measurements,labs,supplements,lifestyle,nutrition,exercise,sleep,assessments,documents";

const meta = {
  title: "Pages/Reports",
  component: ReportsPage,
  parameters: pageParameters,
  decorators: [
    withApp(
      (qc) => {
        qc.setQueryData(["members", "fam_demo"], demoMembers);
        qc.setQueryData(
          ["report-templates", "fam_demo"],
          [
            {
              id: "tpl_1",
              member_id: "mem_self",
              name: "GP visit pack",
              sections: ["profile", "records", "measurements"],
              window_days: 30,
              created_at: "2026-01-01T00:00:00Z",
            },
          ],
        );
        qc.setQueryData(
          ["report-schedules", "fam_demo"],
          [
            {
              id: "sch_1",
              template_id: "tpl_1",
              member_id: "mem_self",
              template_name: "GP visit pack",
              recipient_email: "gp@clinic.example",
              cadence: "weekly",
              active: true,
              password_set: true,
              next_run_at: "2026-01-17T09:00:00Z",
              last_run_at: null,
              last_status: "",
              created_at: "2026-01-01T00:00:00Z",
            },
          ],
        );
        // The builder starts with every section selected + default windows.
        const tz = effectiveTimeZone() || "UTC";
        qc.setQueryData(
          ["report-preview", "fam_demo", "mem_self", SAFE_SECTIONS, null, tz],
          { ...previewReport, sections: SAFE_SECTIONS.split(","), nutrition: [], assessments: [] },
        );
        qc.setQueryData(
          ["report-preview", "fam_demo", "mem_self", WITH_DIARY_AND_SCORES, null, tz],
          { ...previewReport, sections: WITH_DIARY_AND_SCORES.split(",") },
        );
      },
      { route: "/reports", routePath: "/reports" },
    ),
  ],
} satisfies Meta<typeof ReportsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // Saved template + schedule rows render — the schedule shows the same template name, so
    // "GP visit pack" appears twice (assert both, not findByText which throws on duplicates).
    const gpRows = await canvas.findAllByText("GP visit pack");
    expect(gpRows.length).toBeGreaterThanOrEqual(2);
    gpRows.forEach((el) => expect(el).toBeVisible());
    await expect(canvas.getByText(/gp@clinic\.example/)).toBeVisible();
    // The live preview rendered the seeded report (diary section + assessments).
    await expect(await canvas.findByRole("heading", { name: "Jane Doe" })).toBeVisible();
    // The food diary and assessment scores are off until ticked; ticking them selects the second seed.
    await userEvent.click(canvas.getByRole("checkbox", { name: "Food diary" }));
    await userEvent.click(canvas.getByRole("checkbox", { name: "Assessment scores" }));
    await expect(await canvas.findByText("Porridge")).toBeVisible();
    await expect(canvas.getByText("PHQ-9 depression screen")).toBeVisible();
  },
};
