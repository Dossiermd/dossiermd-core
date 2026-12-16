import type { Meta, StoryObj, Decorator } from "@storybook/react";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { demoFeatureFlags, demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { IntegrationsPage } from "./IntegrationsPage";

// IntegrationsPage scopes its data to the globally-selected person via useActiveMember, which
// throws unless an ActiveMemberProvider is present (NOT part of withApp). The provider depends on
// the Auth/Unit/Query contexts, so it must render INSIDE them: as the innermost (first) decorator,
// with withApp outermost (last). Seeding the members list makes the provider resolve the active
// person to "mem_self", which in turn enables the page's member-scoped health-sources query — so
// we seed both lists to keep the render network-free. There is deliberately no
// ["measurements", …] seed any more: the "Recent readings" card moved to the measurements
// surfaces, and the page issues no such query. Every data access is guarded (?? [] / ?.), so the
// empty state renders cleanly.
const withActiveMember: Decorator = (Story) => (
  <ActiveMemberProvider>
    <Story />
  </ActiveMemberProvider>
);

/**
 * A LibreView connection made back when the web app still had a server-side connect form.
 * Web no longer offers one (the pull belongs on the user's own device — see
 * tests/test_libreview_client_policy.py), but an existing connection MUST stay visible and
 * removable here: it is a live sync holding that person's LibreView credentials server-side,
 * and hiding the card outright would strand it behind a UI they can't reach.
 */
const legacyLibreConnection = {
  id: "int_libre_legacy",
  member_id: "mem_self",
  member_name: "Jane Doe",
  provider: "libreview",
  beta: false,
  status: "active",
  reading_count: 288,
  last_synced_at: "2026-08-25T09:00:00Z",
  last_error: null,
};

const meta = {
  title: "Pages/Integrations",
  component: IntegrationsPage,
  parameters: pageParameters,
  decorators: [
    withActiveMember,
    withApp((qc) => {
      qc.setQueryData(["feature-flags"], { ...demoFeatureFlags, integration_libreview: true });
      qc.setQueryData(["members", "fam_demo"], demoMembers);
      qc.setQueryData(["integrations", "fam_demo"], [legacyLibreConnection]);
      qc.setQueryData(["health-sources", "fam_demo", "mem_self"], []);
    }),
  ],
} satisfies Meta<typeof IntegrationsPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {};

/**
 * LibreView on web is app-only: no credential form, ever.
 *
 * The server-pull connector still exists as an API endpoint, but no web UI may collect the
 * password for it — the pull belongs on the user's own phone, from their own IP, with the
 * password sealed in the device keystore. What web keeps is a pointer to the app, management of
 * any connection made before the form was removed, and — now that file import has one home — a
 * pointer to /import-data for the CSV history rather than an importer of its own.
 */
export const LibreViewAppOnly: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);

    // The card is still here — it's how someone discovers Libre support at all — but its
    // subtitle now says where the sync actually runs.
    expect(canvas.getByText(/sync runs in the DossierMD/i)).toBeInTheDocument();

    // …but it asks for nothing. No email, no password, no "connect an account" form.
    expect(canvas.queryByLabelText(/LibreView email/i)).toBeNull();
    expect(canvas.queryByLabelText(/LibreView password/i)).toBeNull();
    expect(canvas.queryByText(/Connect a LibreView account/i)).toBeNull();

    // Instead it explains where the sync lives and why.
    expect(canvas.getByText(/never reaches this server/i)).toBeInTheDocument();

    // The credential-free CSV history import still exists — it just lives on /import-data now,
    // so this card links there instead of mounting a second importer.
    expect(canvas.queryByRole("button", { name: /Import LibreView history/i })).toBeNull();
    expect(canvas.getByRole("link", { name: "Import data" })).toBeInTheDocument();

    // A connection made before the form was removed stays visible AND removable, so nobody is
    // left with a server-side sync they can't switch off from the app they're looking at.
    expect(canvas.getByText("288 reading(s)")).toBeInTheDocument();
    expect(canvas.getByRole("button", { name: "Remove" })).toBeInTheDocument();
  },
};

/**
 * The /import-data split, plus the one multi-step reveal this page still owns.
 *
 * File import used to be driven from here (open the dialog, switch the source format); that flow
 * now lives in Pages/ImportData. What is left on /integrations is ongoing connections, so this
 * play asserts the split — no file-import entry point survives, and the reciprocal cross-link is
 * present — then drives the remove-confirmation open and back closed. Cancelling is write-free,
 * and ending closed leaves the DOM matching Default so the axe pass sees the same tree.
 */
export const Interactive: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const body = within(document.body);

    expect(canvas.queryByRole("button", { name: /choose file & import/i })).toBeNull();
    expect(canvas.queryByText("Import from a file")).toBeNull();
    expect(canvas.getByRole("link", { name: /go to import data/i })).toBeInTheDocument();

    // The only remaining reveal: the destructive-remove confirmation on the legacy connection.
    await userEvent.click(canvas.getByRole("button", { name: "Remove" }));

    const dialog = await body.findByRole("dialog");
    expect(within(dialog).getByText("Remove this integration?")).toBeInTheDocument();

    // Cancel, never confirm — confirming would fire the DELETE mutation against no server.
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(body.queryByRole("dialog")).toBeNull());
  },
};
