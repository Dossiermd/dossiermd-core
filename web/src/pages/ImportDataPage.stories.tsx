import type { Decorator, Meta, StoryObj } from "@storybook/react";
import type { QueryClient } from "@tanstack/react-query";
import { expect, userEvent, within } from "storybook/test";
import { demoFeatureFlags, demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import type { ImportPreview, ImportRun } from "@/lib/types";
import {
  ImportDataPage,
  importRunsKey,
  importStagingKey,
  type ImportStaging,
} from "./ImportDataPage";

// ImportDataPage reads the global active person via useActiveMember, which throws unless an
// ActiveMemberProvider is present (it is NOT part of withApp). The provider itself depends on
// the Auth/Unit/Query contexts, so it must render INSIDE them: innermost (first) decorator,
// with withApp outermost (last).
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

const limits = { max_import_rows: 10000, max_parse_rows: 20000, max_upload_mb: 25 };

const run = (over: Partial<ImportRun> = {}): ImportRun => ({
  id: "run_1",
  member_id: "mem_self",
  format: "apple_health",
  filename: "apple_health_export.zip",
  status: "completed",
  rows: 4208,
  created: 4120,
  duplicates: 88,
  skipped: 0,
  truncated: 0,
  rejected_count: 0,
  source_id: "src_1",
  created_at: "2026-08-23T09:00:00Z",
  completed_at: "2026-08-23T09:00:04Z",
  ...over,
});

const preview = (over: Partial<ImportPreview> = {}): ImportPreview => ({
  run_id: "run_pending",
  member_id: "mem_self",
  format: "apple_health",
  detection: "certain",
  filename: "apple_health_export.zip",
  rows: 4208,
  staged: 4120,
  duplicates: 88,
  skipped: 0,
  truncated: 0,
  rejected: [],
  normalised_units: {},
  span_start: "2026-01-02T08:00:00Z",
  span_end: "2026-08-20T21:00:00Z",
  series: [
    {
      metric_type: "weight",
      custom_metric: null,
      label: "Weight",
      unit: "kg",
      count: 120,
      min_value: 70.2,
      max_value: 74.8,
      first_at: "2026-01-02T08:00:00Z",
      last_at: "2026-08-20T08:00:00Z",
    },
    {
      metric_type: "steps",
      custom_metric: null,
      label: "Steps",
      unit: "steps",
      count: 4000,
      min_value: 812,
      max_value: 19204,
      first_at: "2026-01-02T00:00:00Z",
      last_at: "2026-08-20T00:00:00Z",
    },
  ],
  warnings: [],
  errors: [],
  limits,
  expires_at: "2026-08-26T08:00:00Z",
  ...over,
});

const sources = [
  {
    id: "src_1",
    member_id: "mem_self",
    kind: "file_import" as const,
    label: "Apple Health · file import",
    external_id: "file_import:apple_health",
    reading_count: 4120,
    last_synced_at: "2026-08-23T09:00:04Z",
  },
  {
    id: "src_2",
    member_id: "mem_self",
    kind: "google_health" as const,
    label: "Pixel 9 · Health Connect",
    external_id: "hc:pixel9",
    reading_count: 12400,
    last_synced_at: "2026-08-25T06:12:00Z",
  },
];

/** Seed the three query keys the page reads, plus (optionally) a staged dry run. */
const seed =
  (opts: { runs?: ImportRun[]; staging?: ImportStaging } = {}) =>
  (qc: QueryClient) => {
    qc.setQueryData(["feature-flags"], { ...demoFeatureFlags, integration_file_import: true });
    qc.setQueryData(["members", "fam_demo"], demoMembers);
    qc.setQueryData(importRunsKey("fam_demo", 20), { runs: opts.runs ?? [], limits });
    qc.setQueryData(["health-sources", "fam_demo", "mem_self"], opts.runs?.length ? sources : []);
    if (opts.staging) qc.setQueryData(importStagingKey("fam_demo"), opts.staging);
  };

/** A staged run needs the picked File back, so changing the person can re-run the preview. */
const staged = (p: ImportPreview, committed: ImportRun | null = null): ImportStaging => ({
  file: new File(["stub"], p.filename),
  preview: p,
  run: committed,
});

// Decorators are PER-STORY, not meta-level: a meta-level withApp() plus a story-level withApp()
// would both apply (Storybook composes decorators from every level, it does not let a story
// override the meta's), mounting a second MemoryRouter inside the first and crashing every
// story that needs its own seed — same reason LabsPage.stories.tsx and CyclePage.stories.tsx
// seed per story instead of at meta level. So every story below, including Default, repeats
// both entries: its own withApp is the ONLY QueryClient (the one the page reads), and
// withActiveMember has to sit inside it (the provider reads Auth/Unit/Query context).
const meta = {
  title: "Pages/ImportData",
  component: ImportDataPage,
  parameters: pageParameters,
} satisfies Meta<typeof ImportDataPage>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Nothing imported yet: the hero leads, and its ceilings come from the server. */
export const Default: Story = {
  decorators: [withActiveMember, withApp(seed())],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByLabelText("Choose a health export file")).toBeTruthy();
    await expect(canvas.getByText(/up to 25 MB/)).toBeTruthy();
    await expect(canvas.getByText(/Nothing imported yet/)).toBeTruthy();
  },
};

/** A populated history plus the provenance inventory the commit path now fills in. */
export const PopulatedHistory: Story = {
  decorators: [
    withActiveMember,
    withApp(
      seed({
        runs: [
          run(),
          run({
            id: "run_2",
            filename: "Garmin_Weight.csv",
            format: "garmin",
            rows: 30,
            created: 0,
            duplicates: 30,
            created_at: "2026-08-20T11:00:00Z",
          }),
          run({
            // A realistic failed run: the parse succeeded (rows/skipped are real, non-zero
            // Tier-0 counts staged by the preview) and the COMMIT write raised — `rows: 0`
            // would make "the file couldn't be read" look plausible and is what hid this bug.
            id: "run_3",
            filename: "dexcom_clarity.csv",
            format: "dexcom",
            status: "failed",
            created: 0,
            duplicates: 0,
            skipped: 12,
            created_at: "2026-08-18T11:00:00Z",
          }),
          // The frozen completed-run invariant is `rows == created + duplicates + rejected_count`,
          // so this row's `rows` must be 900 + 88 + 0 = 988. It is the FOURTH run and only three
          // are shown until "View all", so nothing on screen would ever have caught the lie —
          // which is exactly why the fixture has to hold the contract on its own.
          run({
            id: "run_4",
            filename: "libre_glucose.csv",
            format: "libreview",
            rows: 988,
            created: 900,
          }),
        ],
      }),
    ),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("apple_health_export.zip")).toBeTruthy();
    await expect(canvas.getByText(/Import failed · 0 of 4,220 saved/)).toBeTruthy();
    await expect(canvas.getByText("Pixel 9 · Health Connect")).toBeTruthy();
    // Four runs, three shown — the View all affordance appears.
    await expect(canvas.getByRole("button", { name: "View all" })).toBeTruthy();
  },
};

/** The healthy dry run: the hero body becomes the preview, in place. */
export const PreviewReady: Story = {
  decorators: [withActiveMember, withApp(seed({ staging: staged(preview()) }))],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: /^Import [\d,.\s]*readings$/i }),
    ).toBeTruthy();
    await expect(canvas.getByLabelText("Person")).toBeTruthy();
    // The default preview() fixture carries duplicates: 88 (rows == staged + duplicates +
    // rejected.length == 4120 + 88 + 0 == 4208), so the dedup guarantee renders its
    // non-zero branch here — the zero-duplicate wording is covered by PreviewNothingNew below.
    await expect(
      canvas.getByText(/88 readings are already in your record and will be skipped\./),
    ).toBeTruthy();
  },
};

/** Degenerate 1 — everything in the file is already in the record. */
export const PreviewNothingNew: Story = {
  decorators: [
    withActiveMember,
    withApp(
      seed({
        staging: staged(
          preview({
            filename: "Garmin_Weight.csv",
            format: "garmin",
            rows: 30,
            staged: 0,
            duplicates: 30,
            series: [
              {
                metric_type: "weight",
                custom_metric: null,
                label: "Weight",
                unit: "kg",
                count: 30,
                min_value: 70.2,
                max_value: 74.8,
                first_at: "2026-06-02T08:00:00Z",
                last_at: "2026-08-20T08:00:00Z",
              },
            ],
          }),
        ),
      }),
    ),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Nothing new to import")).toBeTruthy();
    await expect(canvas.queryByRole("button", { name: /^Import [\d,.\s]*readings$/i })).toBeNull();
    await expect(canvas.getByRole("button", { name: "Choose another file" })).toBeTruthy();
  },
};

/** Degenerate 2 — the parser read nothing, and offers the confirming format tap. */
export const PreviewUnreadable: Story = {
  decorators: [
    withActiveMember,
    withApp(
      seed({
        staging: staged(
          preview({
            filename: "dexcom_clarity.csv",
            format: "csv",
            detection: "unknown",
            rows: 0,
            staged: 0,
            duplicates: 0,
            skipped: 812,
            span_start: null,
            span_end: null,
            series: [],
            errors: [
              "row 2: unrecognised date/time '13/45/2026'",
              "row 3: unrecognised date/time '13/46/2026'",
            ],
            warnings: ["not a Dexcom Clarity export (no Timestamp / Glucose Value columns found)"],
          }),
        ),
      }),
    ),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("We couldn’t read this file")).toBeTruthy();
    await expect(canvas.getByLabelText("Read as")).toBeTruthy();
  },
};

/** Degenerate 3 — a partial parse: capped, some rows unreadable, some refused, units tidied. */
export const PreviewPartial: Story = {
  decorators: [
    withActiveMember,
    withApp(
      seed({
        staging: staged(
          preview({
            filename: "big_export.csv",
            format: "csv",
            detection: "ask",
            // truncated > 0 forces staged === the cap (10000): the server stages exactly
            // max_import_rows and reports the remainder via `truncated`, never a
            // partial-of-the-cap count alongside a nonzero truncated (measurement_import.py
            // plan_import). rows = staged + duplicates + len(rejected) = 10000 + 200 + 2.
            rows: 10202,
            staged: 10000,
            duplicates: 200,
            skipped: 140,
            truncated: 4200,
            normalised_units: { Kilogrammes: "kg" },
            rejected: [
              {
                metric: "weight",
                value: 940,
                unit: "kg",
                measured_at: "2026-03-04T07:00:00Z",
                reason: "implausible weight",
              },
              {
                metric: "heart_rate",
                value: 0,
                unit: "bpm",
                measured_at: null,
                reason: "implausible heart rate",
              },
            ],
            warnings: [
              "only the first 10000 new readings will be imported (4200 more are ready for a second import)",
              "stopped after 20000 readings (very large export)",
            ],
            errors: ["Row 41: enter blood pressure as two numbers, such as 128/82."],
            issues: [{
              row: 41, column: "Blood pressure", code: "invalid_bp", value: null,
              message: "Row 41: enter blood pressure as two numbers, such as 128/82.",
            }],
          }),
        ),
      }),
    ),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Refused as implausible")).toBeTruthy();
    await expect(canvas.getByText(/Units tidied:/)).toBeTruthy();
    await expect(
      canvas.getByText(
        "only the first 10000 new readings will be imported (4200 more are ready for a second import)",
      ),
    ).toBeTruthy();
    await expect(canvas.getByRole("button", { name: /rows we couldn’t read/i })).toBeTruthy();
    await userEvent.click(canvas.getByRole("button", { name: /rows we couldn’t read/i }));
    await expect(canvas.getByText("Row 41: enter blood pressure as two numbers, such as 128/82.")).toBeTruthy();
  },
};
