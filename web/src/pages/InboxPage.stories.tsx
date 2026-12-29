import type { Meta, StoryObj } from "@storybook/react";
import { expect, userEvent, waitFor, within } from "storybook/test";
import { demoMembers, pageParameters, withApp } from "../../.storybook/withApp";
import type { Schemas } from "@/lib/schema";
import type { InboxItemDetail } from "@/lib/inbox";
import { InboxPage } from "./InboxPage";
import { completeHistoryOf } from "@/lib/historyPage";

const EXPIRES = "2026-10-29T09:00:00Z";

const ready: InboxItemDetail = {
  id: "item_ready",
  status: "ready",
  sender_trust: "trusted",
  is_private: false,
  received_at: "2026-09-29T09:00:00Z",
  expires_at: EXPIRES,
  from_address: "jane@example.com",
  subject: "Fwd: Your blood results",
  attachment_count: 1,
  proposal_count: 1,
  lab_hint_count: 6,
  suggested_member_id: "mem_child",
  original_from: "results@lab.example",
  sent_at: "2026-09-28T16:20:00Z",
  body_text: "Please find Robin's results attached.",
  parts: [
    {
      part_id: "2",
      filename: "results.pdf",
      content_type: "application/pdf",
      size: 52_000,
      kind: "attachment",
      drop_reason: null,
      password_needed: false,
      infected: false,
      suggested_type: "lab_report",
      lab_hint: 6,
    },
    {
      part_id: "1.2",
      filename: "logo.png",
      content_type: "image/png",
      size: 3_000,
      kind: "dropped",
      drop_reason: "logo",
      password_needed: false,
      infected: false,
      suggested_type: null,
      lab_hint: 0,
    },
  ],
  suggestion_reason: "Name and date of birth match Robin",
  proposals: [
    {
      proposal_id: "txt:0",
      kind: "new",
      date: "2026-10-14",
      time: "10:40",
      end_time: null,
      tz: "Europe/London",
      title: null,
      clinician: "Dr Patel",
      location: "Outpatients B",
      confidence: 0.9,
      source: "text",
      match_event_id: null,
    },
  ],
  can_add: [],
};

// A server that takes every kind of record: "Add to your records" shows.
const forRecords: InboxItemDetail = {
  ...ready,
  id: "item_records",
  subject: "Fwd: Your hospital bill",
  can_add: ["appointment", "claim", "expense", "medication"],
};

const held: Schemas["InboxItemOut"] = {
  ...ready,
  id: "item_held",
  status: "held",
  sender_trust: "unknown",
  subject: "Appointment reminder",
  from_address: "noreply@portal.example",
  lab_hint_count: 0,
};

const seed = (qc: import("@tanstack/react-query").QueryClient) => {
  qc.setQueryData(["inbox", "fam_demo"], [ready, held]);
  qc.setQueryData(["inbox", "fam_demo", "item_ready"], ready);
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["usage", "fam_demo"], { default_private: false });
};

// Each story owns its ONE withApp decorator (it mounts a MemoryRouter; two nested routers throw),
// so the meta carries none.
const meta = {
  title: "Pages/Inbox",
  component: InboxPage,
  parameters: pageParameters,
} satisfies Meta<typeof InboxPage>;

export default meta;
type Story = StoryObj<typeof meta>;

export const List: Story = {
  decorators: [withApp(seed, { route: "/inbox", routePath: "/inbox" })],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("Ready to file")).toBeInTheDocument();
    await expect(canvas.getByText("From an unknown sender")).toBeInTheDocument();
  },
};

export const ReadyItem: Story = {
  decorators: [withApp(seed, { route: "/inbox/item_ready", routePath: "/inbox/:itemId" })],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByLabelText("File to")).toBeInTheDocument();
    await expect(canvas.getByRole("button", { name: "File" })).toBeInTheDocument();
    await expect(canvas.getByText("New appointment")).toBeInTheDocument();
  },
};

/** An email that cancels every visit of a repeating appointment: the series, or only this visit. */
export const CancelledSeries: Story = {
  decorators: [
    withApp(
      (qc) => {
        seed(qc);
        qc.setQueryData(["inbox", "fam_demo", "item_ready"], {
          ...ready,
          subject: "Fwd: Your appointments are cancelled",
          proposals: [
            { ...ready.proposals![0], kind: "cancel_series", title: "Asthma review", source: "ics", match_event_id: "ev_1" },
          ],
        } satisfies InboxItemDetail);
      },
      { route: "/inbox/item_ready", routePath: "/inbox/:itemId" },
    ),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const choice = await canvas.findByRole("combobox", { name: "Cancelled repeating appointment" });
    // The harness has no network, so the item starts private and offers only "Skip".
    const keepPrivate = canvas.getByLabelText("Keep private");
    await waitFor(() => expect(keepPrivate).toBeEnabled());
    await userEvent.click(keepPrivate);
    await expect(choice).toHaveDisplayValue("Cancel the whole series");
    await expect(within(choice).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Cancel the whole series",
      "Cancel only this visit",
      "Skip",
    ]);
  },
};

/** Adding a claim from the email: the canonical claim editor collects it, and a card holds it
 *  (linked to the attachment) until File. Nothing is saved before then. */
export const ReadyWithRecords: Story = {
  decorators: [
    withApp(
      (qc) => {
        seed(qc);
        qc.setQueryData(["inbox", "fam_demo"], [forRecords, held]);
        qc.setQueryData(["inbox", "fam_demo", "item_records"], forRecords);
        qc.setQueryData(["insurance", "fam_demo"], completeHistoryOf([]));
      },
      { route: "/inbox/item_records", routePath: "/inbox/:itemId" },
    ),
  ],
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    // Radix portals the menu and the editor onto document.body.
    const body = within(canvasElement.ownerDocument.body);
    await expect(await canvas.findByRole("heading", { name: "Add to your records" })).toBeInTheDocument();
    // The setting can't be read here, so the filing starts private; a private one adds no records.
    const keepPrivate = canvas.getByLabelText("Keep private");
    await waitFor(() => expect(keepPrivate).toBeEnabled());
    await userEvent.click(keepPrivate);
    await userEvent.click(canvas.getByRole("button", { name: "Add to your records" }));
    await userEvent.click(await body.findByRole("menuitem", { name: "New insurance claim" }));
    const dialog = await body.findByRole("dialog", { name: "Add a claim" });
    await userEvent.type(within(dialog).getByLabelText("Provider"), "City Hospital");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add claim" }));
    await expect(await canvas.findByText("New insurance claim")).toBeInTheDocument();
    await expect(canvas.getByLabelText("Linked file")).toHaveValue("2");
  },
};

export const Empty: Story = {
  decorators: [
    withApp((qc) => qc.setQueryData(["inbox", "fam_demo"], []), {
      route: "/inbox",
      routePath: "/inbox",
    }),
  ],
  play: async ({ canvasElement }) => {
    await expect(await within(canvasElement).findByText("Nothing to file")).toBeInTheDocument();
  },
};
