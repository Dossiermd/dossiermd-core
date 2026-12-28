import type { Decorator, Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import {
  demoDocuments,
  demoMembers,
  demoRecords,
  pageParameters,
  withApp,
} from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { DocumentsPage } from "./DocumentsPage";

// DocumentsPage calls useMemberRoute() -> useActiveMember() unconditionally, which throws
// outside an ActiveMemberProvider (withApp doesn't supply that one). This inner decorator
// wraps the page in it; ordered FIRST so it renders INSIDE withApp's Auth/Unit/Query
// contexts (which ActiveMemberProvider consumes). Populated: seeding members + the loose
// documents list renders a real DocumentRow (and the records seed both feeds the row's
// link picker and surfaces the condition filter chip). The page follows the global active
// person (the header switcher, defaulting to self = "mem_self"), so the documents/collections
// keys carry memberId "mem_self" and the default type/year/sort.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

const meta = {
  title: "Pages/Documents",
  component: DocumentsPage,
  parameters: pageParameters,
  decorators: [
    withActiveMember,
    withApp((qc) => {
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["records", "fam_demo", "complete", "mem_self"], { rows: demoRecords, privateLeftOut: false });
      qc.setQueryData(
        ["documents", "fam_demo", { memberId: "mem_self", type: "", year: "", sortKey: "document_date:newest", ungrouped: true }],
        demoDocuments,
      );
      qc.setQueryData(["collections", "fam_demo", { memberId: "mem_self" }], []);
    }),
  ],
} satisfies Meta<typeof DocumentsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  // The seeded document surfaces as a DocumentRow whose filename button shows the name.
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const doc = await canvas.findAllByText(/lab report 2026\.pdf/i);
    await expect(doc.length).toBeGreaterThan(0);
    // The seeded doc has no linked records, so the link control reads as the action it is
    // ("Link a record") rather than a bare, count-less "Records" — see LinkRecordDialog.
    await expect(await canvas.findByRole("button", { name: /link a record/i })).toBeVisible();
  },
};

// Multi-step, no-write: open the "Upload document" dropdown (role="owner" so WriteGate
// renders it), pick the "Upload document" menu item, and assert the controlled
// UploadDocumentDialog opens. Radix menu + dialog both portal to document.body, so those
// queries use within(document.body). Only OPENS the dialog — it never touches the file
// input or submit, so no dead-api mutation fires.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const body = within(document.body);
    await userEvent.click(await canvas.findByRole("button", { name: /upload document/i }));
    await userEvent.click(await body.findByRole("menuitem", { name: /^upload document$/i }));
    const dialog = await body.findByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(await within(dialog).findByText(/upload a document/i)).toBeVisible();
  },
};
