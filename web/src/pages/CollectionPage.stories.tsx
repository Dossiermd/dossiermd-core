import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, within } from "storybook/test";
import { pageParameters, withApp } from "../../.storybook/withApp";
import { CollectionPage } from "./CollectionPage";

// CollectionPage reads a required /collections/:collectionId route param (useParams) and the
// active unit (useUnit, supplied by withApp). withApp's routePath mounts the story through a
// matching <Route> so useParams resolves to "col_1". We seed that collection's detail query
// (keyed exactly as the page's useQuery, with familyId "fam_demo") with an empty `documents`
// array — the page reads c.documents.length / c.documents.map unconditionally. The members
// query stays empty (guarded with ?.).
const meta = {
  title: "Pages/Collection",
  component: CollectionPage,
  parameters: pageParameters,
  decorators: [
    withApp(
      (qc) => {
        qc.setQueryData(["collection", "fam_demo", "col_1"], {
          id: "col_1",
          member_id: "mem_self",
          name: "Chest CT",
          document_type: "imaging",
          collection_date: "2026-01-01",
          document_count: 1,
          size_bytes: 1024,
          created_at: "2026-01-01T00:00:00Z",
          linked_record_ids: [],
          // One clean slice: with no readable scan status the collection counts as "checking" and hides Share.
          documents: [
            {
              id: "doc_slice_1",
              member_id: "mem_self",
              collection_id: "col_1",
              filename: "slice-001.dcm",
              content_type: "application/dicom",
              size_bytes: 1024,
              document_type: "imaging",
              document_date: "2026-01-01",
              exclude_from_processing: false,
              parse_status: "skipped",
              extracted_count: 0,
              scan_status: "clean",
              file_available: true,
              created_at: "2026-01-01T00:00:00Z",
              linked_record_ids: [],
              tags: [],
            },
          ],
        });
      },
      { route: "/collections/col_1", routePath: "/collections/:collectionId" },
    ),
  ],
} satisfies Meta<typeof CollectionPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

// Opens the collection's "Share" dialog from the header: it names the files the link will hold and
// lets the password be turned off. The link itself is sealed on the device (ShareLinkDialog.test.tsx).
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    await userEvent.click(await within(canvasElement).findByRole("button", { name: "Share Chest CT" }));
    const dialog = within(await within(document.body).findByRole("dialog"));

    expect(dialog.getByTestId("sealed-collection-files")).toBeInTheDocument();
    const password = dialog.getByRole("switch");
    expect(password).toBeChecked();
    await userEvent.click(password);
    expect(password).not.toBeChecked();
  },
};
