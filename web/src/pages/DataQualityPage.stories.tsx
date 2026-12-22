import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import type { Schemas } from "@/lib/schema";
import { DataQualityPage } from "./DataQualityPage";

// DataQualityPage reads the active unit via useUnit() (supplied by withApp) — no route param and
// no ActiveMemberProvider. It shows LoadingScreen until BOTH the members list and the data-quality
// payload resolve, then unconditionally reads data.documents_* / data.members.map(...), so we seed
// both queries (keyed on "fam_demo") to render the populated console rather than just a spinner.
const quality: Schemas["DataQualityOut"] = {
  documents_failed: 1,
  documents_pending: 0,
  documents_skipped: 2,
  overdue_events: 3,
  members: [
    {
      member_id: "mem_self",
      is_deceased: false,
      missing_demographics: [],
      problems: [],
      domains: {
        measurements: { count: 42, last: "2026-07-01" },
        records: { count: 3, last: "2025-02-14" },
      },
    },
    {
      member_id: "mem_partner",
      is_deceased: false,
      missing_demographics: ["sex"],
      problems: [],
      domains: { documents: { count: 1, last: "2026-06-20" } },
    },
    {
      member_id: "mem_child",
      is_deceased: false,
      missing_demographics: [],
      problems: [],
      domains: {},
    },
  ],
};

const meta = {
  title: "Pages/Data quality",
  component: DataQualityPage,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["data-quality", "fam_demo"], quality);
    }),
  ],
} satisfies Meta<typeof DataQualityPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// This page is a pure read-only console: its only interactive elements are <Link>s (which would
// navigate away — forbidden in this harness) and it has no inputs, filters, selects, tabs, or
// disclosures to drive. So Interactive is a minimal multi-step re-assert of the populated render:
// the page heading, a seeded "Needs attention" issue, and a seeded person row.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const heading = await canvas.findByRole("heading", { name: /data quality/i });
    await expect(heading).toBeInTheDocument();
    // documents_failed: 1 → the "Needs attention" list surfaces this issue.
    await expect(await canvas.findByText(/1 document failed to parse/i)).toBeInTheDocument();
    await expect(
      canvas.getByRole("link", { name: /3 calendar events past due/i }),
    ).toHaveAttribute("href", "/calendar");
    // The freshness-by-person table renders the seeded member.
    await expect(await canvas.findByText("Jane Doe")).toBeInTheDocument();
  },
};
