import type { Meta, StoryObj } from "@storybook/react";
import { expect, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import type { TreeResponse } from "@/lib/types";
import { PedigreePage } from "./PedigreePage";

// PedigreePage reads the active unit via useUnit (supplied by withApp) — no route param and no
// ActiveMemberProvider. Both its useQuery hooks (["tree",…] and the hereditary-only
// ["records",…,{ is_hereditary: true }]) mount enabled because familyId is truthy, so we seed BOTH
// to keep their queryFns from firing a network call: a real 3-person tree (self + partner + child)
// drives buildLayout/PedigreeChart/CompletenessMeter through the same path production uses, and an
// empty (so complete) records list leaves every symbol unaffected with Print enabled.
const tree: TreeResponse = {
  root_member_id: "mem_self",
  nodes: [
    { ...demoMembers[0], degree: 0, generation: 0, relation: null },
    { ...demoMembers[1], degree: null, generation: 0, relation: "Partner" },
    { ...demoMembers[2], degree: 1, generation: 1, relation: "Daughter" },
  ],
  edges: [
    { from_member_id: "mem_self", to_member_id: "mem_partner", relation_type: "partner" },
    { from_member_id: "mem_self", to_member_id: "mem_child", relation_type: "parent" },
    { from_member_id: "mem_partner", to_member_id: "mem_child", relation_type: "parent" },
  ],
};

const meta = {
  title: "Pages/Pedigree",
  component: PedigreePage,
  parameters: pageParameters,
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["tree", "fam_demo"], tree);
      qc.setQueryData(["records", "fam_demo", { is_hereditary: true }], []);
    }),
  ],
} satisfies Meta<typeof PedigreePage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

export const Interactive: Story = {
  // NOTE (concern): PedigreePage is genuinely read-only — it renders an SVG pedigree chart
  // (non-interactive symbols) plus a static completeness meter (<dl>). There are NO inputs,
  // filters, search boxes, disclosures, tabs, or safe add-dialog triggers to drive; the only
  // control is the "Print" button, which fires window.print() and is a forbidden submit-ish
  // action. So rather than force an unsafe click, this is a multi-step read-only re-assert that
  // the seeded 3-person tree renders its heading, the labelled pedigree chart image, and the
  // completeness meter that summarises the tree shape.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByRole("heading", { name: /^pedigree$/i })).toBeVisible();
    await expect(await canvas.findByRole("img", { name: /pedigree chart/i })).toBeInTheDocument();
    await expect(await canvas.findByText(/how complete is your pedigree\?/i)).toBeVisible();
    // The seeded hereditary read is complete, so the chart is printable (an unseeded or
    // mis-keyed read would fail in the harness and keep Print off).
    await expect(canvas.getByRole("button", { name: /print/i })).toBeEnabled();
  },
};
