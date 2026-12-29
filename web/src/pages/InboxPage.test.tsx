import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, matchRoutes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import { ApiError, NetworkError } from "@/lib/api";
import { applyFamilyEvent } from "@/lib/realtime";
import { getUserTimeZone, setUserTimeZone, formatClock } from "@/lib/utils";
import { UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";
import type { Schemas } from "@/lib/schema";
import type { InboxItemDetail } from "@/lib/inbox";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { InboxPage } from "./InboxPage";
import { APP_ROUTES } from "../App";
import { historyPageOf } from "@/lib/historyPage";

const api = vi.hoisted(() => ({
  listInbox: vi.fn(),
  getInboxItem: vi.fn(),
  listMembers: vi.fn(),
  unitUsage: vi.fn(),
  fileInboxItem: vi.fn(),
  acceptInboxItem: vi.fn(),
  discardInboxItem: vi.fn(),
  retryInboxItem: vi.fn(),
  downloadInboxPart: vi.fn(),
  createEvent: vi.fn(),
  updateEvent: vi.fn(),
  listInsurancePolicies: vi.fn(),
  listInsuranceClaims: vi.fn(),
  listMedicalExpenses: vi.fn(),
  listSupplements: vi.fn(),
  searchSupplementCatalog: vi.fn(),
  createInsuranceClaim: vi.fn(),
  updateInsuranceClaim: vi.fn(),
  updateMedicalExpense: vi.fn(),
  addSupplement: vi.fn(),
  updateSupplement: vi.fn(),
  featureFlags: vi.fn(),
  getInboundAddress: vi.fn(),
  updateInboundAddress: vi.fn(),
  listTrustedSenders: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), api }));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));

const EXPIRES = new Date(Date.now() + 5 * 86_400_000 - 60_000).toISOString(); // "Deletes in 5 days"

function item(over: Partial<InboxItemDetail>): InboxItemDetail {
  return {
    id: "item-1",
    status: "ready",
    sender_trust: "trusted",
    is_private: false,
    received_at: "2026-10-01T09:00:00Z",
    expires_at: EXPIRES,
    from_address: "jane@example.com",
    subject: "Fwd: Your blood results",
    attachment_count: 1,
    proposal_count: 1,
    lab_hint_count: 6,
    suggested_member_id: "mem_child",
    original_from: "results@lab.example",
    sent_at: "2026-09-30T16:20:00Z",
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
    ...over,
  };
}

function renderInbox(
  path: string,
  who: { user?: typeof demoMe; unit?: typeof demoUnit; cachedUsage?: { default_private: boolean } } = {},
) {
  const user = who.user ?? demoMe;
  const unit = who.unit ?? demoUnit;
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 15_000 } } }); // the app's own
  if (who.cachedUsage) qc.setQueryData(["usage", unit.id], who.cachedUsage);
  const view = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <AuthContext.Provider value={{ user } as never}>
          <UnitContext.Provider
            value={{ units: [unit], activeUnit: unit, setActiveUnitId: () => {} }}
          ><FeatureFlagProvider>
            <Routes>
              <Route path="/inbox" element={<InboxPage />} />
              <Route path="/inbox/:itemId" element={<InboxPage />} />
              <Route path="/settings" element={<p>settings page</p>} />
            </Routes>
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, qc };
}

const ALL_RECORDS: Schemas["InboxItemDetailOut"]["can_add"] = ["appointment", "claim", "expense", "medication"];

/** "Add to your records" → New insurance claim, collected by the canonical claim editor. */
async function addClaim(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "Add to your records" }));
  await user.click(await screen.findByRole("menuitem", { name: "New insurance claim" }));
  const dialog = await screen.findByRole("dialog", { name: "Add a claim" });
  await user.type(within(dialog).getByLabelText("Provider"), "City Hospital");
  await user.click(within(dialog).getByRole("button", { name: "Add claim" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
}

/** "Add to your records" → New medication "Amoxicillin", collected by the canonical editor. */
async function addAmoxicillin(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "Add to your records" }));
  await user.click(await screen.findByRole("menuitem", { name: "New medication" }));
  const dialog = await screen.findByRole("dialog", { name: "Add medication" });
  await user.click(within(dialog).getByRole("tab", { name: "Custom" }));
  await user.type(within(dialog).getByLabelText("Name"), "Amoxicillin");
  await user.click(within(dialog).getByRole("checkbox", { name: "Dose not known" }));
  await user.click(within(dialog).getByRole("button", { name: "Add medication" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
}

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  toast.success.mockReset();
  toast.error.mockReset();
  api.listMembers.mockResolvedValue(demoMembers);
  api.unitUsage.mockResolvedValue({ default_private: false });
  api.featureFlags.mockResolvedValue({ email_in: true, insurance: true, medications: true });
  api.getInboundAddress.mockResolvedValue({ enabled: false, address: null, setup_available: true, consent_required: true, consent_current: false, processor_policy: {"version": "2026-10-19-postmark-us-r7-v1", "processor": "postmark", "processing_region": "us", "retention_days": 7, "disclosure": "Email-in uses Postmark in the United States. Emails and attachments you forward are received and processed there before reaching your DossierMD region. Postmark retains a separate copy for 7 days. Turning Email-in off here does not remove that copy.", "privacy_url": "https://dossiermd.com/privacy#email-in-processor", "fingerprint": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"} });
  api.listTrustedSenders.mockResolvedValue([]);
  api.listInsurancePolicies.mockResolvedValue(historyPageOf([]));
  api.listInsuranceClaims.mockResolvedValue(historyPageOf([]));
  api.listMedicalExpenses.mockResolvedValue(historyPageOf([]));
  api.listSupplements.mockResolvedValue([]);
  api.searchSupplementCatalog.mockResolvedValue({ items: [], scope: "full" as const });
});
afterEach(cleanup);

describe("InboxPage — the list", () => {
  it("groups items into sections in order, with the expiry line", async () => {
    api.listInbox.mockResolvedValue([
      item({ id: "p", status: "processing", subject: "Processing one" }),
      item({ id: "h", status: "held", subject: "Held one", sender_trust: "unknown" }),
      item({ id: "r", status: "ready", subject: "Ready one" }),
    ]);
    renderInbox("/inbox");
    const headings = await screen.findAllByRole("heading", { level: 2 });
    expect(headings.map((h) => h.textContent)).toEqual([
      "Ready to file",
      "From an unknown sender",
      "Reading…",
    ]);
    expect(screen.getAllByText(/Deletes in 5 days/).length).toBe(3);
    expect(screen.getAllByText("About 6 lab values found").length).toBeGreaterThan(0);
  });

  it("turns email in on from the empty Inbox itself, without sending you to Settings", async () => {
    api.listInbox.mockResolvedValue([]);
    api.updateInboundAddress.mockResolvedValue({ enabled: true, address: "u-abc@in.test", address_id: "a", setup_available: true, consent_current: true, consent_required: false, processor_policy: {"version": "2026-10-19-postmark-us-r7-v1", "processor": "postmark", "processing_region": "us", "retention_days": 7, "disclosure": "Email-in uses Postmark in the United States. Emails and attachments you forward are received and processed there before reaching your DossierMD region. Postmark retains a separate copy for 7 days. Turning Email-in off here does not remove that copy.", "privacy_url": "https://dossiermd.com/privacy#email-in-processor", "fingerprint": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"} });
    renderInbox("/inbox");
    expect(await screen.findByText("Nothing to file")).toBeTruthy();
    expect(
      screen.getByText(
        "Forward results, letters or appointment emails to your DossierMD address and they'll appear here.",
      ),
    ).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Set up email in" })).toBeNull();

    fireEvent.click(await screen.findByRole("checkbox", { name: "I agree to this US processing of emails I choose to forward, including health information." }));
    fireEvent.click(screen.getByRole("button", { name: "Agree and turn on Email-in" }));
    await waitFor(() => expect(api.updateInboundAddress).toHaveBeenCalledWith({ action: "enable", processor_consent: { accepted: true, version: "2026-10-19-postmark-us-r7-v1", fingerprint: "a".repeat(64) } }));
    // The address to forward to appears right here; nothing navigated away.
    expect(await screen.findByText("u-abc@in.test")).toBeTruthy();
    expect(screen.queryByText("settings page")).toBeNull();
  });
});

describe("InboxPage — the read-only demo visitor", () => {
  const demoViewer = {
    user: { ...demoMe, is_demo: true },
    unit: { ...demoUnit, role: "viewer" as const },
  };

  it("reads the seeded Inbox, with every action visible but disabled", async () => {
    api.listInbox.mockResolvedValue([
      item({ id: "r", status: "ready", subject: "Ready one" }),
      item({ id: "h", status: "held", subject: "Held one", sender_trust: "unverified" }),
    ]);
    api.getInboxItem.mockImplementation(async (_f: string, id: string) =>
      id === "r"
        ? item({ id: "r", status: "ready", subject: "Ready one" })
        : item({ id: "h", status: "held", subject: "Held one", sender_trust: "unverified" }),
    );
    renderInbox("/inbox/r", demoViewer);
    const file = await screen.findByRole("button", { name: "File" });
    expect(file.closest("[aria-disabled='true']")).toBeTruthy();
    cleanup();
    renderInbox("/inbox/h", demoViewer);
    const accept = await screen.findByRole("button", { name: "Accept" });
    expect(accept.closest("[aria-disabled='true']")).toBeTruthy();
    expect(api.acceptInboxItem).not.toHaveBeenCalled();
  });

  it("sends nothing whatever key is pressed: submit is a no-op and every action is disabled", async () => {
    const ready = item({ id: "r", status: "ready", subject: "Ready one" });
    api.listInbox.mockResolvedValue([ready]);
    api.getInboxItem.mockResolvedValue(ready);
    const { container } = renderInbox("/inbox/r", demoViewer);
    const file = await screen.findByRole("button", { name: "File" });
    expect((file as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Discard" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.submit(container.querySelector("form")!); // Enter in an input
    await act(async () => { await Promise.resolve(); });
    expect(api.fileInboxItem).not.toHaveBeenCalled();
    cleanup();

    const held = item({ id: "h", status: "held", subject: "Held one", sender_trust: "unverified" });
    api.getInboxItem.mockResolvedValue(held);
    renderInbox("/inbox/h", demoViewer);
    for (const name of ["Accept", "Always accept from this sender", "Discard"]) {
      expect(((await screen.findByRole("button", { name })) as HTMLButtonElement).disabled).toBe(true);
    }
    cleanup();

    const failed = item({ id: "f", status: "failed", subject: "Failed one" });
    api.getInboxItem.mockResolvedValue(failed);
    renderInbox("/inbox/f", demoViewer);
    expect(((await screen.findByRole("button", { name: "Try again" })) as HTMLButtonElement).disabled).toBe(true);
  });

  it("never polls the list or an item for the demo, even while something reads", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const reading = item({ id: "p", status: "processing", subject: "Reading one" });
      api.listInbox.mockResolvedValue([reading]);
      api.getInboxItem.mockResolvedValue(reading);
      renderInbox("/inbox/p", demoViewer);
      await screen.findByText("Reading this email…");
      await act(async () => { await vi.advanceTimersByTimeAsync(16_000); });
      expect(api.listInbox).toHaveBeenCalledTimes(1);
      expect(api.getInboxItem).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("a real viewer still gets no Inbox read", async () => {
    renderInbox("/inbox", { unit: demoViewer.unit });
    expect(await screen.findByText("View-only access")).toBeTruthy();
    expect(api.listInbox).not.toHaveBeenCalled();
  });
});

describe("InboxPage — no default person", () => {
  it("preselects nobody when there is no suggestion and no own person — File waits for a choice", async () => {
    api.listMembers.mockResolvedValue(demoMembers.map((m) => ({ ...m, user_id: null })));
    const orphan = item({ suggested_member_id: null, suggestion_reason: null });
    api.listInbox.mockResolvedValue([orphan]);
    api.getInboxItem.mockResolvedValue(orphan);
    renderInbox("/inbox/item-1");

    const picker = (await screen.findByLabelText("File to")) as HTMLSelectElement;
    expect(picker.value).toBe("");
    expect(screen.getByRole("option", { name: "Choose a person" })).toBeTruthy();
    const file = screen.getByRole("button", { name: "File" }) as HTMLButtonElement;
    expect(file.disabled).toBe(true);

    fireEvent.change(picker, { target: { value: demoMembers[0].id } });
    await waitFor(() => expect(file.disabled).toBe(false));
  });
});

describe("InboxPage — filing a ready item", () => {
  it("files to the suggested person with the chosen parts and appointment", async () => {
    api.listInbox.mockResolvedValue([item({})]);
    api.getInboxItem.mockResolvedValue(item({}));
    api.fileInboxItem.mockResolvedValue({ collection_id: "c1", document_ids: ["d1"], event_ids: ["e1"] });
    renderInbox("/inbox/item-1");

    const picker = (await screen.findByLabelText("File to")) as HTMLSelectElement;
    await waitFor(() => expect(picker.value).toBe("mem_child"));
    expect(screen.getByText("Name and date of birth match Robin")).toBeTruthy();
    expect(screen.getByText("Logo or signature image", { exact: false })).toBeTruthy();
    expect(screen.getByText("New appointment")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Type for results.pdf"), {
      target: { value: "letter" },
    });
    fireEvent.click(screen.getByRole("button", { name: "File" }));

    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledTimes(1));
    expect(api.fileInboxItem).toHaveBeenCalledWith("fam_demo", "item-1", {
      member_id: "mem_child",
      keep_email: true,
      parts: [{ part_id: "2", include: true, document_type: "letter" }],
      appointments: [{ proposal_id: "txt:0", action: "add", event_id: null }],
      new_appointments: [],
      claims: [],
      expenses: [],
      medications: [],
    });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Filed to Robin Doe"));
  });

  it("skipping every part, the email and the appointment disables File", async () => {
    api.listInbox.mockResolvedValue([item({})]);
    api.getInboxItem.mockResolvedValue(item({}));
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    fireEvent.click(screen.getByLabelText("Keep the email itself"));
    fireEvent.click(screen.getByLabelText("Include results.pdf"));
    fireEvent.change(screen.getByLabelText("New appointment"), { target: { value: "skip" } });
    expect((screen.getByRole("button", { name: "File" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("InboxPage — held, failed, discard", () => {
  it("warns on an unverified sender and accepts (once or always)", async () => {
    const held = item({
      status: "held",
      sender_trust: "unverified",
      body_text: "",
      proposals: [],
      from_address: "maya@example.com",
    });
    api.listInbox.mockResolvedValue([held]);
    api.getInboxItem.mockResolvedValue(held);
    api.acceptInboxItem.mockResolvedValue({ ...held, status: "received" });
    renderInbox("/inbox/item-1");
    expect(
      await screen.findByText(
        "We couldn't confirm this came from maya@example.com. Only accept it if you expected it.",
      ),
    ).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    await waitFor(() => expect(api.acceptInboxItem).toHaveBeenCalledWith("fam_demo", "item-1", false));
    fireEvent.click(screen.getByRole("button", { name: "Always accept from this sender" }));
    await waitFor(() => expect(api.acceptInboxItem).toHaveBeenCalledWith("fam_demo", "item-1", true));
  });

  it("offers Try again on a failed item", async () => {
    const failed = item({ status: "failed", body_text: "", proposals: [], parts: [] });
    api.listInbox.mockResolvedValue([failed]);
    api.getInboxItem.mockResolvedValue(failed);
    api.retryInboxItem.mockResolvedValue({ ...failed, status: "received" });
    renderInbox("/inbox/item-1");
    expect(await screen.findByText("We couldn't read this email.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(api.retryInboxItem).toHaveBeenCalledWith("fam_demo", "item-1"));
  });

  it("asks before discarding, then discards", async () => {
    api.listInbox.mockResolvedValue([item({})]);
    api.getInboxItem.mockResolvedValue(item({}));
    api.discardInboxItem.mockResolvedValue(undefined);
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Discard this email?")).toBeTruthy();
    expect(
      within(dialog).getByText("It will be deleted from DossierMD. The original stays in your mailbox."),
    ).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Discard" }));
    await waitFor(() => expect(api.discardInboxItem).toHaveBeenCalledWith("fam_demo", "item-1"));
  });

  it("says so when a deep-linked item is gone", async () => {
    api.listInbox.mockResolvedValue([]);
    api.getInboxItem.mockRejectedValue(new ApiError(404, "gone"));
    renderInbox("/inbox/gone");
    expect(await screen.findByText("This email is no longer in your Inbox.")).toBeTruthy();
  });
});

describe("Inbox failures keep the house semantics", () => {
  it.each([new NetworkError(), new ApiError(503, "synthetic outage"), new Error("404")])(
    "offers a retry for an unavailable detail instead of declaring it gone (%s)", async (error) => {
      api.listInbox.mockResolvedValue([]);
      api.getInboxItem.mockRejectedValueOnce(error).mockResolvedValueOnce(item({}));
      renderInbox("/inbox/item-1");
      expect(await screen.findByText("Couldn't load your Inbox.")).toBeTruthy();
      expect(screen.queryByText("This email is no longer in your Inbox.")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      expect(await screen.findByLabelText("File to")).toBeTruthy();
    },
  );

  it("does not turn a list failure into an empty Inbox", async () => {
    api.listInbox.mockRejectedValueOnce(new NetworkError()).mockResolvedValueOnce([]);
    renderInbox("/inbox");
    expect(await screen.findByText("Couldn't load your Inbox.")).toBeTruthy();
    expect(screen.queryByText("Nothing to file")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Nothing to file")).toBeTruthy();
  });

  it.each(["file", "accept", "retry", "discard"])(
    "keeps uncertain outcome guidance after a lost %s response", async (action) => {
      const current = item({ status: action === "accept" ? "held" : action === "retry" ? "failed" : "ready" });
      api.listInbox.mockResolvedValue([current]);
      api.getInboxItem.mockResolvedValue(current);
      const mutation = { file: api.fileInboxItem, accept: api.acceptInboxItem, retry: api.retryInboxItem, discard: api.discardInboxItem }[action]!;
      mutation.mockRejectedValue(new NetworkError());
      renderInbox("/inbox/item-1");
      const label = { file: "File", accept: "Accept", retry: "Try again", discard: "Discard" }[action]!;
      const button = await screen.findByRole("button", { name: label });
      await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
      fireEvent.click(button);
      if (action === "discard") {
        const dialog = await screen.findByRole("dialog");
        fireEvent.click(within(dialog).getByRole("button", { name: "Discard" }));
      }
      await waitFor(() => expect(toast.error).toHaveBeenCalledWith(UNCONFIRMED_WRITE_MESSAGE));
      expect(mutation).toHaveBeenCalledTimes(1);
    },
  );

  it("holds File, private, until the family's setting is read afresh, whatever was cached", async () => {
    api.listInbox.mockResolvedValue([item({})]);
    api.getInboxItem.mockResolvedValue(item({}));
    let answer!: (usage: { default_private: boolean }) => void;
    api.unitUsage.mockReturnValue(new Promise((ok) => { answer = ok; }));
    renderInbox("/inbox/item-1", { cachedUsage: { default_private: false } });
    const toggle = await screen.findByLabelText("Keep private") as HTMLButtonElement;
    const file = screen.getByRole("button", { name: "File" }) as HTMLButtonElement;
    expect([toggle.getAttribute("aria-checked"), toggle.disabled, file.disabled]).toEqual(["true", true, true]);
    await act(async () => answer({ default_private: true }));
    await waitFor(() => expect(file.disabled).toBe(false));
    expect(toggle.getAttribute("aria-checked")).toBe("true");
  });

  it("stays private when the family's setting can't be read", async () => {
    api.listInbox.mockResolvedValue([item({})]);
    api.getInboxItem.mockResolvedValue(item({}));
    api.unitUsage.mockRejectedValue(new NetworkError());
    renderInbox("/inbox/item-1");
    const file = await screen.findByRole("button", { name: "File" }) as HTMLButtonElement;
    await waitFor(() => expect(file.disabled).toBe(false));
    expect(screen.getByLabelText("Keep private").getAttribute("aria-checked")).toBe("true");
  });

  it("shows the family's setting after a refusal, when it was turned on meanwhile", async () => {
    api.listInbox.mockResolvedValue([item({})]);
    api.getInboxItem.mockResolvedValue(item({}));
    renderInbox("/inbox/item-1", { cachedUsage: { default_private: false } });
    const file = await screen.findByRole("button", { name: "File" }) as HTMLButtonElement;
    await waitFor(() => expect(file.disabled).toBe(false));
    api.unitUsage.mockResolvedValue({ default_private: true });
    api.fileInboxItem.mockRejectedValueOnce(new ApiError(422, "A private item can't add or change appointments."));
    fireEvent.click(file);
    await waitFor(() => expect(screen.getByLabelText("Keep private").getAttribute("aria-checked")).toBe("true"));
    await waitFor(() => expect(file.disabled).toBe(false));
    fireEvent.click(file);
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledTimes(2));
    expect(api.fileInboxItem.mock.calls[1][2]).toMatchObject({ private: true });
  });
});

describe("Inbox filing details", () => {
  it("sends cleared appointment fields as explicit nulls without saving an event separately", async () => {
    api.listInbox.mockResolvedValue([item({})]);
    api.getInboxItem.mockResolvedValue(item({}));
    api.fileInboxItem.mockResolvedValue({ document_ids: [], event_ids: [] });
    renderInbox("/inbox/item-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit event" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Time"), { target: { value: "" } });
    fireEvent.change(within(dialog).getByLabelText("Location"), { target: { value: "" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.fileInboxItem).not.toHaveBeenCalled();
    const file = await screen.findByRole("button", { name: "File" });
    await waitFor(() => expect((file as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(file);
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledWith("fam_demo", "item-1", expect.objectContaining({
      appointments: [expect.objectContaining({ time: null, location: null })],
    })));
    expect(api.createEvent).not.toHaveBeenCalled();
    expect(api.updateEvent).not.toHaveBeenCalled();
  });

  it("unlocks a protected part at filing and keeps the form and password after rejection", async () => {
    const protectedItem = item({ parts: [{ ...item({}).parts[0], password_needed: true }] });
    api.listInbox.mockResolvedValue([protectedItem]);
    api.getInboxItem.mockResolvedValue(protectedItem);
    api.fileInboxItem.mockRejectedValue(new ApiError(422, "password_incorrect"));
    renderInbox("/inbox/item-1");
    const password = await screen.findByLabelText("Document password");
    expect(password.getAttribute("type")).toBe("password");
    expect(screen.getByText("Password needed")).toBeTruthy();
    fireEvent.change(password, { target: { value: "fake-test-password" } });
    fireEvent.click(screen.getByRole("button", { name: "File" }));
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledWith("fam_demo", "item-1", expect.objectContaining({
      parts: [expect.objectContaining({ password: "fake-test-password" })],
    })));
    expect(await screen.findByText("Incorrect password — please try again.")).toBeTruthy();
    expect((screen.getByLabelText("Document password") as HTMLInputElement).value).toBe("fake-test-password");
    expect(screen.getByLabelText("File to")).toBeTruthy();
  });

  it("shows trust warnings only while held, never after accepting", async () => {
    const current = item({ sender_trust: "unverified" });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    expect(screen.queryByText(/We couldn't confirm this came from/)).toBeNull();
  });

  it("resolves the own-person fallback by user_id instead of is_self", async () => {
    api.listMembers.mockResolvedValue(demoMembers.map((m) => ({ ...m, is_self: m.id === "mem_child" })));
    const current = item({ suggested_member_id: null, suggestion_reason: null });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    renderInbox("/inbox/item-1");
    await waitFor(() => expect((screen.getByLabelText("File to") as HTMLSelectElement).value).toBe("mem_self"));
  });

  it("renders body markup as text", async () => {
    const current = item({ body_text: '<img src="https://invalid.example/tracker" />' });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    renderInbox("/inbox/item-1");
    expect(await screen.findByText(current.body_text!)).toBeTruthy();
    expect(document.querySelector('img[src="https://invalid.example/tracker"]')).toBeNull();
  });
});


describe("Inbox application routes", () => {
  it("keeps owned Inbox routes reachable independently of the receiving flag", () => {
    for (const [path, registered] of [["/inbox", "inbox"], ["/inbox/item-1", "inbox/:itemId"]]) {
      const matches = matchRoutes(APP_ROUTES, path);
      const leaf = matches?.[matches.length - 1]?.route;
      expect(leaf?.path).toBe(registered);
      expect((leaf?.element as React.ReactElement<{ flag: string }>).props.flag).toBeUndefined();
    }
  });
});

describe("Inbox privacy", () => {
  it("keeps an already private email private at filing", async () => {
    const current = item({ is_private: true });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.fileInboxItem.mockResolvedValue({ document_ids: [], event_ids: [] });
    renderInbox("/inbox/item-1");
    const toggle = await screen.findByLabelText("Keep private");
    expect(toggle.getAttribute("aria-checked")).toBe("true");
    expect((toggle as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(toggle);
    const file = screen.getByRole("button", { name: "File" });
    await waitFor(() => expect((file as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(file);
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledWith("fam_demo", "item-1", expect.objectContaining({ private: true })));
  });
});


describe("Inbox — confirmed removal", () => {
  it("retires cached ready details and an open preview after a realtime 404", async () => {
    const current = item({});
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValueOnce(current).mockRejectedValue(new ApiError(404, "gone"));
    let previewSignal: AbortSignal | undefined;
    api.downloadInboxPart.mockImplementation((_family, _item, _part, signal: AbortSignal) => {
      previewSignal = signal;
      return new Promise<Blob>(() => {});
    });
    const { qc } = renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    fireEvent.click(screen.getByRole("button", { name: "results.pdf" }));
    await screen.findByRole("dialog");
    await waitFor(() => expect(previewSignal).toBeDefined());
    act(() => applyFamilyEvent(qc, "fam_demo", "inbox"));
    expect(await screen.findByText("This email is no longer in your Inbox.")).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText(current.body_text!)).toBeNull();
    expect(screen.queryByLabelText("File to")).toBeNull();
    expect(previewSignal?.aborted).toBe(true);
    expect(qc.getQueryData(["inbox", "fam_demo", "item-1"])).toBeUndefined();
  });

  it.each([new NetworkError(), new ApiError(503, "synthetic outage")])(
    "keeps cached ready details after a retryable realtime failure (%s)", async (error) => {
      const current = item({});
      api.listInbox.mockResolvedValue([current]);
      api.getInboxItem.mockResolvedValueOnce(current).mockRejectedValue(error);
      const { qc } = renderInbox("/inbox/item-1");
      await screen.findByLabelText("File to");
      act(() => applyFamilyEvent(qc, "fam_demo", "inbox"));
      await waitFor(() => expect(qc.getQueryState(["inbox", "fam_demo", "item-1"])?.status).toBe("error"));
      expect(screen.getByText(current.body_text!)).toBeTruthy();
      expect(screen.getByLabelText("File to")).toBeTruthy();
      expect(screen.queryByText("This email is no longer in your Inbox.")).toBeNull();
    },
  );
});

describe("Inbox — submitted filing", () => {
  it("freezes filing controls and reports the submitted person after a delayed response", async () => {
    const current = item({ parts: [{ ...item({}).parts[0], password_needed: true }] });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    let finish!: (result: Schemas["InboxFileResult"]) => void;
    api.fileInboxItem.mockReturnValue(new Promise<Schemas["InboxFileResult"]>((resolve) => { finish = resolve; }));
    renderInbox("/inbox/item-1");
    const picker = await screen.findByLabelText("File to");
    const file = screen.getByRole("button", { name: "File" });
    await waitFor(() => expect(file.matches(":disabled")).toBe(false));
    fireEvent.click(file);
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledTimes(1));
    expect(api.fileInboxItem.mock.calls[0][2].member_id).toBe("mem_child");
    // A synthetic change bypasses native disabled-fieldset interaction to prove the mutation's
    // feedback uses its submitted snapshot even if form state changes before the answer lands.
    fireEvent.change(picker, { target: { value: "mem_partner" } });
    await act(async () => {
      finish({ collection_id: "c1", document_ids: ["d1"], event_ids: ["e1"], claim_ids: [], expense_ids: [], supplement_ids: [] });
    });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Filed to Robin Doe"));
  });

  it("disables every filing control while the response is pending", async () => {
    const current = item({ parts: [{ ...item({}).parts[0], password_needed: true }], can_add: ALL_RECORDS });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.fileInboxItem.mockReturnValue(new Promise(() => {}));
    renderInbox("/inbox/item-1");
    const picker = await screen.findByLabelText("File to");
    await addClaim(userEvent.setup());
    const file = screen.getByRole("button", { name: "File" });
    await waitFor(() => expect(file.matches(":disabled")).toBe(false));
    fireEvent.click(file);
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledTimes(1));
    for (const control of [
      picker, file, screen.getByLabelText("Keep the email itself"), screen.getByLabelText("Keep private"),
      screen.getByLabelText("Include results.pdf"), screen.getByLabelText("Type for results.pdf"),
      screen.getByLabelText("Document password"), screen.getByLabelText("New appointment"),
      screen.getByRole("button", { name: "Edit event" }), screen.getByRole("button", { name: "Discard" }),
      screen.getByRole("button", { name: "Add to your records" }),
      screen.getByRole("button", { name: "Edit New insurance claim" }),
      screen.getByRole("button", { name: "Remove New insurance claim" }),
      screen.getByLabelText("Linked file"),
    ]) expect(control.matches(":disabled")).toBe(true);
  });
});

describe("Inbox — proposal zone", () => {
  const priorZone = getUserTimeZone();
  afterEach(() => setUserTimeZone(priorZone));

  it("shows a different proposal zone after the time and edits the proposal's wall clock unchanged", async () => {
    setUserTimeZone("Europe/London");
    const proposal = { ...item({}).proposals[0], tz: "America/New_York", time: "09:00" };
    const current = item({ proposals: [proposal] });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.fileInboxItem.mockResolvedValue({ collection_id: "c1", document_ids: [], event_ids: ["e1"] });
    renderInbox("/inbox/item-1");
    const zone = await screen.findByText(/New York time/);
    expect(zone.textContent).toContain(`${formatClock("09:00")} · New York time`);
    fireEvent.click(screen.getByRole("button", { name: "Edit event" }));
    const dialog = await screen.findByRole("dialog");
    expect((within(dialog).getByLabelText("Time") as HTMLInputElement).value).toBe("09:00");
    fireEvent.change(within(dialog).getByLabelText("Time"), { target: { value: "10:00" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const file = screen.getByRole("button", { name: "File" });
    await waitFor(() => expect(file.matches(":disabled")).toBe(false));
    fireEvent.click(file);
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledWith("fam_demo", "item-1", expect.objectContaining({
      appointments: [expect.objectContaining({ time: "10:00" })],
    })));
  });

  it("omits the zone note when the proposal matches the account zone", async () => {
    setUserTimeZone("Europe/London");
    api.listInbox.mockResolvedValue([item({})]);
    api.getInboxItem.mockResolvedValue(item({}));
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    expect(screen.queryByText(/London time/)).toBeNull();
  });
});

describe("Inbox — private calendar attachments", () => {
  const calendarPart: Schemas["InboxPartOut"] = {
    part_id: "3", filename: "invite.ics", content_type: "text/calendar", size: 300,
    kind: "ics", drop_reason: null, password_needed: false, infected: false,
    suggested_type: null, lab_hint: 0,
  };

  it("includes a private ics by default, counts it without the email, and sends its filing choice", async () => {
    const current = item({ is_private: true, parts: [calendarPart], proposals: [] });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.fileInboxItem.mockResolvedValue({ collection_id: "c1", document_ids: ["d1"], event_ids: [] });
    renderInbox("/inbox/item-1");
    const include = await screen.findByLabelText("Include invite.ics");
    expect((include as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByLabelText("Keep the email itself"));
    const file = screen.getByRole("button", { name: "File" });
    await waitFor(() => expect(file.matches(":disabled")).toBe(false));
    fireEvent.click(include);
    expect(file.matches(":disabled")).toBe(true);
    fireEvent.click(include);
    fireEvent.change(screen.getByLabelText("Type for invite.ics"), { target: { value: "email" } });
    fireEvent.click(file);
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledWith("fam_demo", "item-1", expect.objectContaining({
      keep_email: false, private: true,
      parts: [{ part_id: "3", include: true, document_type: "email" }],
    })));
  });

  it("never offers a preview for private ics while ordinary attachments remain previewable", async () => {
    const current = item({ is_private: true, parts: [calendarPart, item({}).parts[0]], proposals: [] });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("Include invite.ics");
    expect(screen.getByText("invite.ics")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "invite.ics" })).toBeNull();
    expect(screen.getByRole("button", { name: "results.pdf" })).toBeTruthy();
    expect(api.downloadInboxPart).not.toHaveBeenCalled();
  });

  it("sends an explicit exclusion for a private ics when it is unchecked", async () => {
    const current = item({ is_private: true, parts: [calendarPart], proposals: [] });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.fileInboxItem.mockResolvedValue({ collection_id: "c1", document_ids: ["d1"], event_ids: [] });
    renderInbox("/inbox/item-1");
    fireEvent.click(await screen.findByLabelText("Include invite.ics"));
    const file = screen.getByRole("button", { name: "File" });
    await waitFor(() => expect(file.matches(":disabled")).toBe(false));
    fireEvent.click(file);
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledWith("fam_demo", "item-1", expect.objectContaining({
      parts: [{ part_id: "3", include: false, document_type: "letter" }],
    })));
  });

  it("keeps non-private ics parts as proposals only", async () => {
    const current = item({ parts: [calendarPart], proposals: [] });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    expect(screen.queryByLabelText("Include invite.ics")).toBeNull();
    fireEvent.click(screen.getByLabelText("Keep the email itself"));
    expect(screen.getByRole("button", { name: "File" }).matches(":disabled")).toBe(true);
  });
});

describe("Inbox paused history", () => {
  it("opens paused history with receiving off and permits only discard", async () => {
    api.featureFlags.mockResolvedValue({ email_in: false });
    const paused = item({ status: "policy_paused" });
    api.listInbox.mockResolvedValue([paused]);
    api.getInboxItem.mockResolvedValue(paused);
    renderInbox("/inbox/item-1");
    expect(await screen.findByText("Processing paused")).toBeTruthy();
    expect(await screen.findByText("Email-in processing is paused. Your existing Inbox items are still available.")).toBeTruthy();
    expect(screen.getAllByText(/Deletes in 5 days/).length).toBeGreaterThan(0);
    expect(screen.queryByText("Reading this email…")).toBeNull();
    for (const name of ["Accept", "Always accept from this sender", "Try again", "File"]) expect(screen.queryByRole("button", { name })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Discard" }));
    await waitFor(() => expect(api.discardInboxItem).toHaveBeenCalled());
  });
});

describe("Inbox — Add to your records", () => {
  // A claim exactly as the canonical editor collects it: no person, no document (the server sets
  // both from the filing).
  const newClaim = (provider: string) => ({
    policy_id: null,
    service_date: null,
    status: "submitted",
    provider,
    claim_number: null,
    billed_amount: null,
    allowed_amount: null,
    insurer_paid: null,
    patient_owes: null,
    currency: null,
    notes: null,
  });

  it("shows no section for an older server that advertises nothing", async () => {
    const legacy: Partial<Schemas["InboxItemDetailOut"]> = item({});
    delete legacy.can_add;
    api.listInbox.mockResolvedValue([legacy]);
    api.getInboxItem.mockResolvedValue(legacy);
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    expect(screen.getByRole("heading", { name: "Appointments" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Add to your records" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Add to your records" })).toBeNull();
  });

  it("files a claim added by hand, linked to the first attachment, in the one filing request", async () => {
    const current = item({ can_add: ALL_RECORDS });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.fileInboxItem.mockResolvedValue({
      collection_id: null, document_ids: ["d1", "d2"], event_ids: ["e1"],
      claim_ids: ["c1"], expense_ids: [], supplement_ids: [],
    });
    const { qc } = renderInbox("/inbox/item-1");
    const invalidate = vi.spyOn(qc, "invalidateQueries");
    await screen.findByLabelText("File to");
    await addClaim(userEvent.setup());
    // The editor's own (portalled) submit neither filed the email nor saved the claim.
    expect(api.fileInboxItem).not.toHaveBeenCalled();
    expect(api.createInsuranceClaim).not.toHaveBeenCalled();
    expect(screen.getByText("New insurance claim")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "File" }));
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledTimes(1));
    expect(api.fileInboxItem.mock.calls[0][2]).toEqual({
      member_id: "mem_child",
      keep_email: true,
      parts: [{ part_id: "2", include: true, document_type: "lab_report" }],
      appointments: [{ proposal_id: "txt:0", action: "add", event_id: null }],
      new_appointments: [],
      claims: [{ claim_id: null, file: "2", create: newClaim("City Hospital") }],
      expenses: [],
      medications: [],
    });
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Filed to Robin Doe"));
    for (const key of ["insurance-claims", "medical-expenses", "supplements", "documents", "events"]) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: [key, "fam_demo"] });
    }
    expect(api.createInsuranceClaim).not.toHaveBeenCalled();
  });

  it("links the email once the attachment it pointed at is left out", async () => {
    const current = item({ can_add: ALL_RECORDS, proposals: [] });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.fileInboxItem.mockResolvedValue({ collection_id: null, document_ids: ["d1"], event_ids: [] });
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    await addClaim(userEvent.setup());
    expect((screen.getByLabelText("Linked file") as HTMLSelectElement).value).toBe("2");
    fireEvent.click(screen.getByLabelText("Include results.pdf"));
    expect((screen.getByLabelText("Linked file") as HTMLSelectElement).value).toBe("email");
    fireEvent.click(screen.getByRole("button", { name: "File" }));
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledWith("fam_demo", "item-1", expect.objectContaining({
      claims: [{ claim_id: null, file: "email", create: newClaim("City Hospital") }],
    })));
  });

  it("keeps a private filing to documents: the section is disabled, the draft kept, no record sent", async () => {
    const current = item({ can_add: ALL_RECORDS });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.fileInboxItem.mockResolvedValue({ collection_id: null, document_ids: ["d1"], event_ids: [] });
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    await addClaim(userEvent.setup());
    const controls = () => [
      screen.getByRole("button", { name: "Add to your records" }),
      screen.getByRole("button", { name: "Edit New insurance claim" }),
      screen.getByRole("button", { name: "Remove New insurance claim" }),
      screen.getByLabelText("Linked file"),
    ];

    fireEvent.click(screen.getByLabelText("Keep private"));
    expect(screen.getByText("Private items are filed as documents only.")).toBeTruthy();
    for (const control of controls()) expect(control.matches(":disabled")).toBe(true);
    // Turned off again, the draft is still there to file.
    fireEvent.click(screen.getByLabelText("Keep private"));
    expect(screen.queryByText("Private items are filed as documents only.")).toBeNull();
    for (const control of controls()) expect(control.matches(":disabled")).toBe(false);

    fireEvent.click(screen.getByLabelText("Keep private"));
    fireEvent.click(screen.getByRole("button", { name: "File" }));
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledWith("fam_demo", "item-1", expect.objectContaining({
      private: true, new_appointments: [], claims: [], expenses: [], medications: [],
    })));
  });

  it("reads no record list until a picker is chosen", async () => {
    const current = item({ can_add: ALL_RECORDS });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add to your records" }));
    await screen.findAllByRole("menuitem");
    const reads = [api.listInsurancePolicies, api.listInsuranceClaims, api.listMedicalExpenses, api.listSupplements];
    for (const read of reads) expect(read).not.toHaveBeenCalled();

    await user.click(screen.getByRole("menuitem", { name: "Update an insurance claim" }));
    expect(await screen.findByText("No claims for Robin Doe.")).toBeTruthy();
    expect(api.listInsuranceClaims).toHaveBeenCalledWith("fam_demo", undefined, expect.objectContaining({ cursor: null }));
    for (const read of [api.listInsurancePolicies, api.listMedicalExpenses, api.listSupplements]) {
      expect(read).not.toHaveBeenCalled();
    }
  });

  it("stamps a new medication with the person picked when it is filed", async () => {
    const current = item({ can_add: ALL_RECORDS });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.fileInboxItem.mockResolvedValue({ collection_id: null, document_ids: ["d1"], event_ids: [] });
    renderInbox("/inbox/item-1");
    const picker = await screen.findByLabelText("File to");
    const user = userEvent.setup();
    await addAmoxicillin(user);

    fireEvent.change(picker, { target: { value: "mem_partner" } });
    fireEvent.click(screen.getByRole("button", { name: "File" }));
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledTimes(1));
    const [medication] = api.fileInboxItem.mock.calls[0][2].medications;
    expect(medication).toMatchObject({
      supplement_id: null,
      create: { name: "Amoxicillin", member_id: "mem_partner", kind: "medication" },
    });
    expect(medication.create).not.toHaveProperty("frequency");
    expect(medication.create).not.toHaveProperty("reminder_days_before");
    expect(api.addSupplement).not.toHaveBeenCalled();
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Filed to John Doe"));
  });

  it("reviews a possible duplicate, then files the same email with the confirmation", async () => {
    const current = item({ can_add: ALL_RECORDS });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    const refusal = (dose: number, review_version: string) => new ApiError(409, "Review the current regimen entries before continuing.", {
      code: "regimen_duplicate_review_required", member_id: demoMembers[0].id, kind: "medication", medication: 0, review_version,
      candidates: [{ id: "s1", member_id: demoMembers[0].id, kind: "medication", name: "Amoxicillin", dose, dose_unit: "mg",
        is_course: false, started_on: "2026-01-02", ended_on: null }],
    }, true);
    api.fileInboxItem.mockRejectedValueOnce(refusal(250, "v1")).mockRejectedValueOnce(refusal(250, "v2"))
      .mockResolvedValue({ collection_id: null, document_ids: ["d1"], event_ids: [] });
    renderInbox("/inbox/item-1");
    const picker = await screen.findByLabelText("File to");
    const user = userEvent.setup();
    await addAmoxicillin(user);
    fireEvent.change(picker, { target: { value: demoMembers[0].id } });
    const file = () => fireEvent.click(screen.getByRole("button", { name: "File" }));
    const review = () => screen.findByRole("dialog", { name: "You already have Amoxicillin 250 mg. Add another?" });

    file();
    // Following a link would lose the filing form.
    expect(within(await review()).queryByRole("link")).toBeNull();
    await user.click(within(await review()).getByRole("button", { name: "Go back" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.fileInboxItem).toHaveBeenCalledTimes(1);

    file();
    const dialog = await review();
    await within(dialog).findByText(`For ${demoMembers[0].display_name}`);
    await user.click(within(dialog).getByRole("button", { name: "Add another" }));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(`Filed to ${demoMembers[0].display_name}`));
    const [first, second, confirmed] = api.fileInboxItem.mock.calls.map((c) => c[2]);
    expect(second).toEqual(first);
    expect(confirmed).toEqual({ ...first, medications: [{ ...first.medications[0],
      create: { ...first.medications[0].create, confirm_duplicate: true, review_version: "v2" } }] });
    expect(toast.error).not.toHaveBeenCalled();
  });

  describe("an update for someone else", () => {
    const NOT_THEIRS = "That record is for someone else.";
    const claimFor = (member_id: string | null, provider: string): Schemas["InsuranceClaimOut"] => ({
      id: member_id ? "claim-1" : "claim-fam",
      member_id,
      policy_id: null,
      service_date: "2026-09-01",
      status: "approved",
      provider,
      claim_number: "A-1",
      billed_amount: 240,
      allowed_amount: null,
      insurer_paid: null,
      patient_owes: null,
      currency: "USD",
      notes: null,
      description: null,
      document_id: null,
      created_at: "2026-09-02T00:00:00Z",
    });

    /** "Update an insurance claim" → pick it → mark it paid in the canonical editor. */
    async function updateClaim(user: ReturnType<typeof userEvent.setup>, provider: string) {
      await user.click(screen.getByRole("button", { name: "Add to your records" }));
      await user.click(await screen.findByRole("menuitem", { name: "Update an insurance claim" }));
      const picker = await screen.findByRole("dialog", { name: "Which claim?" });
      await user.click(await within(picker).findByRole("button", { name: new RegExp(provider) }));
      const editor = await screen.findByRole("dialog", { name: "Edit claim" });
      await user.selectOptions(within(editor).getByLabelText("Status"), "paid");
      await user.click(within(editor).getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    }

    async function renderWith(claims: Schemas["InsuranceClaimOut"][]) {
      const current = item({ can_add: ALL_RECORDS });
      api.listInbox.mockResolvedValue([current]);
      api.getInboxItem.mockResolvedValue(current);
      api.listInsuranceClaims.mockResolvedValue(historyPageOf(claims));
      api.fileInboxItem.mockResolvedValue({
        collection_id: null, document_ids: ["d1"], event_ids: [], claim_ids: [], expense_ids: [], supplement_ids: [],
      });
      renderInbox("/inbox/item-1");
      return (await screen.findByLabelText("File to")) as HTMLSelectElement;
    }

    it("holds File while the record isn't the File to person's, and files it once it is again", async () => {
      const picker = await renderWith([claimFor("mem_child", "City Hospital")]);
      await updateClaim(userEvent.setup(), "City Hospital");
      const file = screen.getByRole("button", { name: "File" });
      await waitFor(() => expect(file.matches(":disabled")).toBe(false));
      expect(screen.queryByText(NOT_THEIRS)).toBeNull();

      fireEvent.change(picker, { target: { value: "mem_partner" } });
      expect(screen.getByText(NOT_THEIRS)).toBeTruthy();
      expect(file.matches(":disabled")).toBe(true);
      // Enter in a field submits the form without the button: that path waits too.
      fireEvent.submit(file.closest("form")!);
      expect(api.fileInboxItem).not.toHaveBeenCalled();
      // Nothing is dropped for the user.
      expect(screen.getByText("Insurance claim update")).toBeTruthy();

      fireEvent.change(picker, { target: { value: "mem_child" } });
      expect(screen.queryByText(NOT_THEIRS)).toBeNull();
      expect(file.matches(":disabled")).toBe(false);
      fireEvent.click(file);
      await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledTimes(1));
      expect(api.fileInboxItem.mock.calls[0][2]).toMatchObject({ member_id: "mem_child" });
      expect(api.fileInboxItem.mock.calls[0][2].claims).toStrictEqual([
        { claim_id: "claim-1", file: "2", update: { status: "paid" } },
      ]);
      expect(api.updateInsuranceClaim).not.toHaveBeenCalled();
    });

    it("never holds a family-wide claim: it fits whoever the email is filed to", async () => {
      const picker = await renderWith([claimFor(null, "Family Dental")]);
      await updateClaim(userEvent.setup(), "Family Dental");
      fireEvent.change(picker, { target: { value: "mem_partner" } });
      expect(screen.queryByText(NOT_THEIRS)).toBeNull();
      const file = screen.getByRole("button", { name: "File" });
      expect(file.matches(":disabled")).toBe(false);
      fireEvent.click(file);
      await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledTimes(1));
      expect(api.fileInboxItem.mock.calls[0][2]).toMatchObject({
        member_id: "mem_partner",
        claims: [{ claim_id: "claim-fam", update: { status: "paid" } }],
      });
    });

    it("never holds a private filing, which sends no record", async () => {
      const picker = await renderWith([claimFor("mem_child", "City Hospital")]);
      await updateClaim(userEvent.setup(), "City Hospital");
      fireEvent.change(picker, { target: { value: "mem_partner" } });
      const file = screen.getByRole("button", { name: "File" });
      expect(file.matches(":disabled")).toBe(true);

      fireEvent.click(screen.getByLabelText("Keep private"));
      expect(file.matches(":disabled")).toBe(false);
      fireEvent.click(file);
      await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledTimes(1));
      expect(api.fileInboxItem.mock.calls[0][2]).toMatchObject({
        member_id: "mem_partner",
        private: true,
        claims: [],
      });
    });
  });

  it("files an expense update picked from the list: its id, the editor's change, and no person or file of its own", async () => {
    const current = item({ can_add: ALL_RECORDS });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.listMedicalExpenses.mockResolvedValue(historyPageOf([
      {
        id: "exp-1",
        member_id: "mem_child",
        policy_id: null,
        claim_id: null,
        expense_date: "2026-09-12",
        category: "copay",
        reimbursable: false,
        amount: 40,
        currency: "USD",
        paid_to: "Pharmacy",
        reimbursed_amount: null,
        notes: null,
        description: null,
        document_id: "doc-1",
        created_at: "2026-09-12T00:00:00Z",
      },
    ]));
    api.fileInboxItem.mockResolvedValue({
      collection_id: null, document_ids: ["d1"], event_ids: [], claim_ids: [], expense_ids: ["exp-1"], supplement_ids: [],
    });
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add to your records" }));
    await user.click(await screen.findByRole("menuitem", { name: "Update an expense" }));
    const picker = await screen.findByRole("dialog", { name: "Which expense?" });
    await user.click(await within(picker).findByRole("button", { name: /Pharmacy/ }));
    const editor = await screen.findByRole("dialog", { name: "Edit expense" });
    await user.clear(within(editor).getByLabelText("Paid to"));
    await user.type(within(editor).getByLabelText("Paid to"), "Chemist");
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByText("Expense update")).toBeTruthy();

    // The expense already links a file, and no new file keeps that link.
    const linked = screen.getByLabelText("Linked file") as HTMLSelectElement;
    expect(linked.value).toBe("2");
    await user.selectOptions(linked, "Keep current file");
    fireEvent.click(screen.getByRole("button", { name: "File" }));
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledTimes(1));
    const body = api.fileInboxItem.mock.calls[0][2];
    // Only the field the person changed: every other field, the person and the link stay.
    expect(body.expenses).toStrictEqual([{ expense_id: "exp-1", file: null, update: { paid_to: "Chemist" } }]);
    expect(body.claims).toEqual([]);
    expect(api.updateMedicalExpense).not.toHaveBeenCalled();
  });

  // The server refuses an update that changes nothing and links no file ("Nothing to
  // change"), so the card says so and File waits — the same hold as for another person's record. Private sends no record.
  it("holds File while a medication change changes nothing, and never when the filing is private", async () => {
    const current = item({ can_add: ALL_RECORDS });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.listSupplements.mockResolvedValue([
      {
        id: "med-1", member_id: "mem_child", active: true, frequency: "daily",
        schedule: {
          pattern: "daily", every: 1, weekdays: [], month_day: null, cycle_on: null, cycle_off: null,
          anchor_date: "2026-09-07", slots: [{ time: "08:00", label: null }], remind: true, tz: "Europe/London",
        },
        due_today: true, is_course: false, course_complete: false, days_remaining: null,
        started_on: "2026-09-07", ended_on: null, name: "Metformin", brand: null, dose: 500, dose_unit: "mg",
        form: null, timing: null, intake_timing: null, kind: "medication", route: null, prescriber: null,
        source_url: null, notes: null, storage: null, nutrients: {}, supplement_class: "other",
        code_system: null, unii_code: null, unii_display: null, exclude_from_processing: false,
        taken_today: false, doses_today: 0, target_per_day: 1, adherence_30d: null,
        reminder_event_id: null, reminder_times: ["08:00"],
      },
    ]);
    api.fileInboxItem.mockResolvedValue({
      collection_id: null, document_ids: ["d1"], event_ids: [], claim_ids: [], expense_ids: [], supplement_ids: [],
    });
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add to your records" }));
    await user.click(await screen.findByRole("menuitem", { name: "Change a medication" }));
    const picker = await screen.findByRole("dialog", { name: "Which medication?" });
    await user.click(await within(picker).findByRole("button", { name: /Metformin/ }));
    const editor = await screen.findByRole("dialog", { name: "Edit medication" });
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    expect(screen.getByText("Nothing to change")).toBeTruthy();
    const file = screen.getByRole("button", { name: "File" });
    expect(file.matches(":disabled")).toBe(true);
    // Enter in a field submits without the button: that path waits too.
    fireEvent.submit(file.closest("form")!);
    expect(api.fileInboxItem).not.toHaveBeenCalled();

    fireEvent.click(screen.getByLabelText("Keep private"));
    expect(file.matches(":disabled")).toBe(false);
    fireEvent.click(file);
    await waitFor(() => expect(api.fileInboxItem).toHaveBeenCalledTimes(1));
    expect(api.fileInboxItem.mock.calls[0][2]).toMatchObject({ private: true, medications: [] });
    expect(api.updateSupplement).not.toHaveBeenCalled();
  });

  it("shows the server's refusal and keeps the form and the draft", async () => {
    const current = item({ can_add: ALL_RECORDS });
    api.listInbox.mockResolvedValue([current]);
    api.getInboxItem.mockResolvedValue(current);
    api.fileInboxItem.mockRejectedValue(new ApiError(422, "That file isn't being filed."));
    renderInbox("/inbox/item-1");
    await screen.findByLabelText("File to");
    await addClaim(userEvent.setup());
    fireEvent.click(screen.getByRole("button", { name: "File" }));
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith("That file isn't being filed."));
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByLabelText("File to")).toBeTruthy();
    expect(screen.getByText("New insurance claim")).toBeTruthy();
  });
});
