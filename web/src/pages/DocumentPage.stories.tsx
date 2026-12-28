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

// Drive the "share with a physician" flow end-to-end: open the share dialog from the
// document's action bar, type a recipient email, and submit "Create link". The api
// mutation is mocked (echoes the body), so the create succeeds and the dialog flips into
// its post-create confirmation panel — we assert that result state.
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const body = within(document.body);

    // Open the share-link dialog (ghost icon button in the action bar).
    await userEvent.click(canvas.getByRole("button", { name: /share lab-report/i }));
    const dialog = await body.findByRole("dialog");

    // Fill the recipient email field, and confirm it took.
    const email = within(dialog).getByLabelText(/email to recipient/i);
    await userEvent.type(email, "doctor@clinic.example");
    expect(email).toHaveValue("doctor@clinic.example");

    // Submit — the mocked mutation resolves and onSuccess switches to the created panel.
    await userEvent.click(within(dialog).getByRole("button", { name: /create link/i }));

    // Result: the dialog now shows the confirmation with a "Create another" affordance. Scope to
    // the dialog — the success toast (now rendered via withApp's <Toaster>) also says "Link created".
    expect(await within(dialog).findByText(/link created/i)).toBeInTheDocument();
    await within(dialog).findByRole("button", { name: /create another/i });
  },
};
