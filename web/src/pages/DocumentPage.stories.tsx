import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { DocumentPage } from "./DocumentPage";

// DocumentPage reads a required /documents/:documentId route param (useParams). withApp's
// routePath mounts the story through a matching <Route> so useParams resolves to "doc_1". We
// seed that document (keyed exactly as the page's useQuery) so it renders populated — the page
// unconditionally reads d.linked_record_ids after the doc loads; without the seed it would sit
// on the loading screen. members/records queries stay guarded (?. / ?? []) so a minimal seed
// suffices.
const meta = {
  title: "Pages/Document",
  component: DocumentPage,
  parameters: pageParameters,
  decorators: [
    withApp(
      (qc) => {
        qc.setQueryData(["document", "fam_demo", "doc_1"], {
          id: "doc_1",
          member_id: "mem_self",
          collection_id: null,
          filename: "lab-report.pdf",
          content_type: "application/pdf",
          size_bytes: 245760,
          document_type: "lab_report",
          document_date: "2026-01-15",
          exclude_from_processing: false,
          parse_status: "parsed",
          extracted_count: 0,
          // An unknown scan status is unavailable: the share control needs a clean, present file.
          scan_status: "clean",
          file_available: true,
          created_at: "2026-01-15T00:00:00Z",
          linked_record_ids: [],
          tags: [],
        });
        qc.setQueryData(["members", "fam_demo"], demoMembers);
        qc.setQueryData(["records", "fam_demo", "complete", "all"], []);
      },
      { route: "/documents/doc_1", routePath: "/documents/:documentId" },
    ),
  ],
} satisfies Meta<typeof DocumentPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Open the share dialog from the document's action bar and change its one choice.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    // Open the share-link dialog (ghost icon button in the action bar).
    await userEvent.click(within(canvasElement).getByRole("button", { name: /share lab-report/i }));
    const dialog = within(await within(document.body).findByRole("dialog"));

    // The device seals the file with a password unless the person turns it off.
    expect(dialog.getByRole("button", { name: /create link/i })).toBeEnabled();
    const password = dialog.getByRole("switch");
    expect(password).toBeChecked();
    await userEvent.click(password);
    expect(password).not.toBeChecked();
  },
};
