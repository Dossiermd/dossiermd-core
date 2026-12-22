import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, demoTree, pageParameters, withApp } from "../../.storybook/withApp";
import type { Member, TreeResponse } from "@/lib/types";
import { PeoplePage } from "./PeoplePage";

// Populated: seed the members list + the family tree so both the generational tree and the
// Directory render. connected-tree is seeded with a single-unit tree so isConnectedTree() is
// false (needs ≥2 units) — the single-family tree shows and no request hits the network. Every
// member name (Jane/John/Robin Doe) renders in the Directory rows regardless of the lazy graph.
// Decorators are per-story (not meta-level): BlendedFamily seeds a different family, and nesting
// a second withApp inside a meta-level one would mount a router inside a router.
const meta = {
  title: "Pages/People",
  component: PeoplePage,
  parameters: pageParameters,
} satisfies Meta<typeof PeoplePage>;

export default meta;
type Story = StoryObj<typeof meta>;

const demoFamily = withApp((qc) => {
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["tree", "fam_demo"], demoTree);
  qc.setQueryData(["connected-tree", "fam_demo"], { units: [], nodes: [], edges: [] });
});

export const Default: Story = {
  decorators: [demoFamily],
  // The child "Robin Doe" renders as a Directory row (and in the generational tree graph).
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const rows = await canvas.findAllByText(/robin/i);
    await expect(rows.length).toBeGreaterThan(0);
  },
};

// Multi-step, no-submit: open the header "Add person" dialog (demo role is owner → WriteGate
// renders it), then pick a relationship and assert the conditional "Biological relative" section
// reveals. The Radix dialog portals to document.body, so it's queried there.
export const Interactive: Story = {
  decorators: [demoFamily],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole("button", { name: /add person/i }));
    const dialog = await within(document.body).findByRole("dialog");
    await expect(dialog).toBeVisible();
    // Choosing a relation surfaces the biological/adoptive toggle (revealed content).
    await userEvent.selectOptions(
      await within(dialog).findByRole("combobox", { name: "Relationship" }),
      "Father",
    );
    await expect(await within(dialog).findByText(/biological relative/i)).toBeVisible();
    // Nobody is preselected as "Of" — the person picks who they're related to.
    await expect(within(dialog).getByRole("combobox", { name: "Of" })).toHaveValue("");
  },
};

// The audit's blended family, rooted at Jamie (the signed-in demo user): Nora is Jamie's mother
// with only a birth YEAR; Alex is Jamie's partner; Robin is Jamie's child and Taylor is Alex's
// child only; Iris is Alex's mother, born 1938 and died 2020; Casey has no relationship yet.
const person = (id: string, name: string, over: Partial<Member> = {}): Member => ({
  id,
  display_name: name,
  relationship_label: null,
  sex: null,
  birth_year: null,
  birth_date: null,
  is_deceased: false,
  deceased_on: null,
  deceased_on_approximate: false,
  blood_type: null,
  is_self: false,
  user_id: null,
  has_photo: false,
  linked_unit_name: null,
  ...over,
});

const blendedMembers: Member[] = [
  person("mem_jamie", "Jamie Rivera", {
    is_self: true,
    user_id: "usr_1",
    birth_year: 1988,
    birth_date: "1988-04-02",
  }),
  person("mem_nora", "Nora Rivera", { sex: "female", birth_year: 1949 }),
  person("mem_alex", "Alex Vale", { sex: "male", birth_year: 1986 }),
  person("mem_robin", "Robin Rivera", { sex: "male", birth_year: 2016, birth_date: "2016-09-01" }),
  person("mem_taylor", "Taylor Vale", { relationship_label: "Child of Alex Vale", birth_year: 2012 }),
  person("mem_iris", "Iris Vale", {
    sex: "female",
    birth_year: 1938,
    is_deceased: true,
    deceased_on: "2020-05-01",
  }),
  person("mem_casey", "Casey Morgan"),
];

const place: Record<string, [number | null, number | null, string | null]> = {
  mem_jamie: [0, 0, null],
  mem_nora: [1, -1, "Mother"],
  mem_alex: [null, 0, "Partner"],
  mem_robin: [1, 1, "Son"],
  mem_taylor: [null, 1, null],
  mem_iris: [null, -1, "Mother-in-law"],
  mem_casey: [null, null, null],
};

const blendedTree: TreeResponse = {
  root_member_id: "mem_jamie",
  nodes: blendedMembers.map((m) => {
    const [degree, generation, relation] = place[m.id];
    return { ...m, degree, generation, relation };
  }),
  edges: [
    { from_member_id: "mem_nora", to_member_id: "mem_jamie", relation_type: "parent" },
    { from_member_id: "mem_jamie", to_member_id: "mem_alex", relation_type: "partner" },
    { from_member_id: "mem_jamie", to_member_id: "mem_robin", relation_type: "parent" },
    { from_member_id: "mem_alex", to_member_id: "mem_taylor", relation_type: "parent" },
    { from_member_id: "mem_iris", to_member_id: "mem_alex", relation_type: "parent" },
  ],
};

// a deceased person's directory row reads as a lifespan, never a running age; a
// year-only age says "about"; the tree's view switch is a NAMED tablist in a toolbar that wraps;
// and the List files the partner under "Other family".
export const BlendedFamily: Story = {
  decorators: [
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], blendedMembers);
      qc.setQueryData(["tree", "fam_demo"], blendedTree);
      qc.setQueryData(["connected-tree", "fam_demo"], { units: [], nodes: [], edges: [] });
    }),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // Directory rows are buttons (the graph's cards are links), so these queries stay in the
    // Directory.
    const iris = await canvas.findByRole("button", { name: /Iris Vale/ });
    await expect(iris).toHaveTextContent("Mother-in-law · 1938–2020");
    // The avatar beside the visible name is decorative, so the row reads the name once.
    await expect(iris).toHaveAccessibleName(/^(?!.*Iris Vale.*Iris Vale)/);
    for (const row of canvas.getAllByRole("button")) {
      await expect(row.textContent ?? "").not.toMatch(/Mother-in-law · \d+$/);
    }
    await expect(canvas.getByRole("button", { name: /Nora Rivera/ })).toHaveTextContent(
      /Mother · about \d+/,
    );

    const views = canvas.getByRole("tablist", { name: "Tree view" });
    // The toolbar (Pedigree + view switch) wraps instead of widening the page at 320px.
    await expect(views.parentElement).toHaveClass("flex-wrap");
    await userEvent.click(within(views).getByRole("tab", { name: /List/ }));
    const family = await canvas.findByRole("region", { name: "Other family" });
    await expect(within(family).getByRole("link", { name: /^Alex Vale/ })).toBeInTheDocument();
  },
};
