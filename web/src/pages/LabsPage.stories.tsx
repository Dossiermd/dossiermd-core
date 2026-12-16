import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoLabPanels, demoMembers, withApp, pageParameters } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import type { LabPanel, LabResult } from "@/lib/types";
import { addDaysIso, today } from "@/lib/utils";
import { LabsPage } from "./LabsPage";
import { completeHistoryOf } from "@/lib/historyPage";

// LabsPage is member-scoped: it calls useMemberRoute -> useActiveMember, which throws unless an
// ActiveMemberProvider sits above it. withApp supplies Router + Auth/Unit context but NOT that
// provider, so we add it as the INNER decorator — it reads Auth/Unit, so it must nest inside
// withApp (the last decorator in the array is the outermost wrapper). Populated: the page follows
// the global active person (the header switcher, defaulting to self = "mem_self"), so its panels
// come from ["lab-panels","fam_demo","mem_self"]; seeding that renders the PanelBlock.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

// Decorators are PER-STORY (not meta-level): the verdict band + "out of range now" strip need
// different panel sets to exercise their branches (out-of-range / all-normal / first run), and
// nesting a second withApp inside a meta-level one would mount a router inside a router — the
// same reason CyclePage.stories.tsx seeds per story.
const populated = withApp((qc) => {
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["lab-panels", "fam_demo", "mem_self"], completeHistoryOf(demoLabPanels));
});

const result = (
  id: string,
  analyte: string,
  value: number,
  unit: string,
  ref_low: number | null,
  ref_high: number | null,
  flag: LabResult["flag"],
): LabResult => ({
  id,
  analyte,
  value,
  value_text: null,
  unit,
  ref_low,
  ref_high,
  ref_text: null,
  flag,
  notes: null,
});

const panel = (
  id: string,
  panel_type: string,
  panel_name: string,
  daysAgo: number,
  results: LabResult[],
): LabPanel => ({
  id,
  member_id: "mem_self",
  document_id: null,
  panel_type,
  panel_name,
  collected_on: addDaysIso(today(), -daysAgo),
  fasting: false,
  source: "lab_import",
  lab_name: "City Lab",
  notes: null,
  exclude_from_processing: false,
  results,
  created_at: `${today()}T00:00:00Z`,
});

// Three draws, newest first (the order the API returns). Haemoglobin has recovered into range;
// ferritin is still low but climbing (9 → 12 → 14 against a 15–150 floor), which is exactly the
// "is my anaemia improving?" question the ten stacked tables couldn't answer. Haemoglobin is
// listed FIRST in the newest panel precisely so the chart's default is NOT simply "first analyte
// of the newest panel" — the chart leads with the SALIENT one (ferritin), see
// FocusAnalyteFromStrip.
const anaemiaPanels: LabPanel[] = [
  panel("fbc_3", "full_blood_count", "Full blood count", 10, [
    result("r31", "Haemoglobin", 124, "g/L", 120, 160, "normal"),
    result("r32", "Ferritin", 14, "µg/L", 15, 150, "low"),
  ]),
  panel("fbc_2", "full_blood_count", "Full blood count", 60, [
    result("r21", "Haemoglobin", 121, "g/L", 120, 160, "normal"),
    result("r22", "Ferritin", 12, "µg/L", 15, 150, "low"),
  ]),
  panel("fbc_1", "full_blood_count", "Full blood count", 120, [
    result("r11", "Haemoglobin", 118, "g/L", 120, 160, "low"),
    result("r12", "Ferritin", 9, "µg/L", 15, 150, "low"),
  ]),
];

const anaemia = withApp((qc) => {
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["lab-panels", "fam_demo", "mem_self"], completeHistoryOf(anaemiaPanels));
});

// Two panels, three analytes, nothing flagged — the "good" verdict + the calm strip.
const allNormal = withApp((qc) => {
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(
    ["lab-panels", "fam_demo", "mem_self"],
    completeHistoryOf([
      panel("ok_2", "lipid_panel", "Lipid panel", 15, [
        result("n21", "Total cholesterol", 180, "mg/dL", 0, 200, "normal"),
        result("n22", "HDL", 62, "mg/dL", 40, null, "normal"),
      ]),
      panel("ok_1", "thyroid", "Thyroid panel", 90, [
        result("n11", "TSH", 2.1, "mIU/L", 0.4, 4, "normal"),
      ]),
    ] satisfies LabPanel[]),
  );
});

// No panels at all: the BlurredPreview first-run state owns the page, and the verdict band
// deliberately stays away rather than saying "nothing recorded yet" twice.
const firstRun = withApp((qc) => {
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["lab-panels", "fam_demo", "mem_self"], completeHistoryOf([]));
});

const meta = {
  title: "Pages/Labs",
  component: LabsPage,
  parameters: pageParameters,
} satisfies Meta<typeof LabsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  decorators: [withActiveMember, populated],
  // The seeded lipid panel renders as a PanelBlock with its name as the header, and its
  // out-of-range LDL leads the page: a verdict sentence naming it, then its strip row.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const panels = await canvas.findAllByText(/lipid panel/i);
    await expect(panels.length).toBeGreaterThan(0);
    await expect(await canvas.findByText(/everything in range except LDL/i)).toBeVisible();
    await expect(await canvas.findByRole("button", { name: /LDL/i })).toBeVisible();
  },
};

export const Interactive: Story = {
  decorators: [withActiveMember, populated],
  // No add-dialog is reachable in this seeded state: the "Add results" button only renders
  // once a person is selected AND the lab catalog is loaded, and switching person refetches an
  // unseeded ["lab-panels", fam, memberId] key against the dead api. So drive the page's safe
  // client-side filters instead — toggle "Abnormal only", then narrow by panel type — and
  // assert the seeded panel (which has an abnormal LDL result) survives both filters.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const abnormalToggle = await canvas.findByRole("button", { name: /abnormal only/i });
    await userEvent.click(abnormalToggle);
    await expect(abnormalToggle).toHaveAttribute("aria-pressed", "true");
    await userEvent.selectOptions(canvas.getByLabelText(/filter by panel type/i), "lipid_panel");
    await expect((await canvas.findAllByText(/lipid panel/i)).length).toBeGreaterThan(0);
  },
};

// The synthesis the audit asked for: one analyte still out of range, but moving back toward it.
export const OutOfRange: Story = {
  decorators: [withActiveMember, anaemia],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // The verdict states the finding as a sentence, including the movement.
    await expect(
      await canvas.findByText(/everything in range except ferritin — low, but rising since/i),
    ).toBeVisible();
    // ...and the strip leads with that analyte: a real button carrying value, range and
    // direction as TEXT (not colour alone).
    const row = await canvas.findByRole("button", { name: /ferritin/i });
    await expect(row).toBeVisible();
    await expect(within(row).getByText(/improving/i)).toBeVisible();
    await expect(within(row).getByText(/^Low$/)).toBeVisible();
    // Haemoglobin recovered, so it is NOT in the strip — only the abnormal row is a button.
    await expect(canvas.queryByRole("button", { name: /haemoglobin/i })).toBeNull();
  },
};

export const FocusAnalyteFromStrip: Story = {
  decorators: [withActiveMember, anaemia],
  // Two things at once. (1) The chart OPENS on the most clinically salient analyte — ferritin,
  // the only one out of range — not on whichever analyte happens to sit first in the newest
  // panel; a page led by an abnormal result opening its chart on a normal one was the defect.
  // (2) Clicking a strip row drives that EXISTING chart rather than drawing a second one, which
  // is only observable once the chart has been moved somewhere else first.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const picker = await canvas.findByLabelText(/analyte to chart/i);
    await expect(picker).toHaveValue("Ferritin");

    // Move the chart off ferritin by hand, so the strip click below has somewhere to bring
    // it back FROM.
    await userEvent.selectOptions(picker, "Haemoglobin");
    await expect(await canvas.findByLabelText(/analyte to chart/i)).toHaveValue("Haemoglobin");

    await userEvent.click(await canvas.findByRole("button", { name: /ferritin/i }));
    await expect(await canvas.findByLabelText(/analyte to chart/i)).toHaveValue("Ferritin");
    // The focused row says so in words, not just styling.
    await expect(await canvas.findByText(/in chart/i)).toBeVisible();
  },
};

// A panel holding a QUALITATIVE result (no number) plus a per-result note — the shape the edit
// dialog used to destroy. It read only value/unit/ref_low/ref_high out of a panel, so this row
// hydrated with an empty value, the save path filtered it out, and PATCH (which replaces results
// wholesale) deleted it. Opening the editor must show it.
const serologyPanel: LabPanel = {
  id: "sero_1",
  member_id: "mem_self",
  document_id: null,
  panel_type: "custom",
  panel_name: "Serology",
  collected_on: addDaysIso(today(), -6),
  fasting: false,
  source: "lab_import",
  lab_name: "City Lab",
  notes: null,
  exclude_from_processing: false,
  results: [
    {
      id: "sero_r1",
      analyte: "hep_c_ab",
      value: null,
      value_text: "REACTIVE",
      unit: null,
      ref_low: null,
      ref_high: null,
      ref_text: "Non-reactive",
      flag: "abnormal",
      notes: "confirm with PCR",
    },
  ],
  created_at: `${today()}T00:00:00Z`,
};

const serology = withApp((qc) => {
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["lab-panels", "fam_demo", "mem_self"], completeHistoryOf([serologyPanel]));
  // The editor only mounts once the analyte catalog has loaded, so a story that opens it has
  // to seed one. `hep_c_ab` is deliberately absent from it — a qualitative result is always a
  // custom analyte, which is the path that has to survive the round-trip.
  qc.setQueryData(["lab-catalog", "fam_demo"], {
    analytes: [],
    panels: [{ key: "custom", label: "Custom / other", analytes: [] }],
  });
});

export const EditingKeepsAQualitativeResult: Story = {
  decorators: [withActiveMember, serology],
  // Regression: the editor silently deleted qualitative results and per-result notes on save.
  // Hydration was the root cause — what the dialog never reads, the wholesale PATCH destroys.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /edit panel/i }));
    // The dialog is portalled, so it lives outside canvasElement.
    const dialog = within(await within(document.body).findByRole("dialog"));
    // The text result is loaded into an editable field, not dropped on the floor...
    await expect(await dialog.findByLabelText(/hep c ab result/i)).toHaveValue("REACTIVE");
    // ...along with what it is compared against.
    await expect(await dialog.findByLabelText(/hep c ab expected result/i)).toHaveValue(
      "Non-reactive",
    );
  },
};

export const AllInRange: Story = {
  decorators: [withActiveMember, allNormal],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByText(/all 3 analytes in range across 2 panels/i),
    ).toBeVisible();
    // The calm state — a one-liner, not an empty box, and not a scary heading.
    await expect(
      await canvas.findByText(/most recent result is inside its reference range/i),
    ).toBeVisible();
  },
};

export const FirstRun: Story = {
  decorators: [withActiveMember, firstRun],
  // With nothing recorded the first-run BlurredPreview owns the page; the verdict band must
  // not double up on it.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText(/no test results yet/i)).toBeVisible();
    await expect(canvas.queryByText(/no test results recorded yet/i)).toBeNull();
    await expect(canvas.queryByText(/out of range now/i)).toBeNull();
  },
};
