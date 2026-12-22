import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { useState, type ComponentProps } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoMembers, demoUnit } from "../../../.storybook/withApp";
import { NetworkError, sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import type { InboxItemDetail, RecordDraft } from "@/lib/inbox";
import { formatMoney, type Claim, type Expense, type Policy } from "@/lib/insurance";
import type { DoseSchedule, Supplement } from "@/lib/types";
import { formatClock, formatDate, getUserTimeZone, setUserTimeZone, today } from "@/lib/utils";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { RecordDrafts } from "./RecordDrafts";
import { historyPageOf } from "@/lib/historyPage";

// "Add to your records": every record is collected by its canonical editor in draft mode, so nothing here may write.
const api = vi.hoisted(() => ({
  featureFlags: vi.fn(),
  unitUsage: vi.fn(),
  listInsurancePolicies: vi.fn(),
  listInsuranceClaims: vi.fn(),
  listMedicalExpenses: vi.fn(),
  listSupplements: vi.fn(),
  searchSupplementCatalog: vi.fn(),
  createInsuranceClaim: vi.fn(),
  updateInsuranceClaim: vi.fn(),
  createMedicalExpense: vi.fn(),
  updateMedicalExpense: vi.fn(),
  addSupplement: vi.fn(),
  updateSupplement: vi.fn(),
  createEvent: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), api }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const ALL_KINDS: InboxItemDetail["can_add"] = ["appointment", "claim", "expense", "medication"];

function item(over: Partial<InboxItemDetail> = {}): InboxItemDetail {
  return {
    id: "item-1",
    status: "ready",
    sender_trust: "trusted",
    is_private: false,
    from_address: "billing@clinic.example",
    subject: "Your bill",
    body_text: "",
    received_at: "2026-10-01T09:00:00Z",
    sent_at: "2026-09-30T16:20:00Z",
    expires_at: "2026-10-31T09:00:00Z",
    attachment_count: 1,
    proposal_count: 0,
    lab_hint_count: 0,
    suggested_member_id: "mem_child",
    parts: [],
    proposals: [],
    can_add: ALL_KINDS,
    ...over,
  };
}

const claim = (over: Partial<Claim>): Claim => ({
  id: "claim-1",
  member_id: "mem_child",
  policy_id: null,
  service_date: "2026-09-01",
  status: "approved",
  provider: "City Hospital",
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
  ...over,
});

const expense = (over: Partial<Expense>): Expense => ({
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
  document_id: null,
  created_at: "2026-09-12T00:00:00Z",
  ...over,
});

// One dose a day, with no time of its own.
const daily: DoseSchedule = {
  pattern: "daily",
  every: 1,
  weekdays: [],
  month_day: null,
  cycle_on: null,
  cycle_off: null,
  anchor_date: "2026-09-07",
  slots: [{ time: null, label: null }],
  remind: false,
  tz: null,
};

const policy: Policy = {
  id: "policy-1",
  insurer: "Aegis Health",
  member_id: null,
  renewal_date: null,
  created_at: "2026-01-01T00:00:00Z",
};

const medication = (over: Partial<Supplement>): Supplement => ({
  id: "med-1",
  member_id: "mem_child",
  active: true,
  frequency: "daily",
  schedule: daily,
  due_today: true,
  is_course: false,
  course_complete: false,
  days_remaining: null,
  started_on: "2026-09-07",
  ended_on: null,
  name: "Metformin",
  brand: null,
  dose: 500,
  dose_unit: "mg",
  form: null,
  timing: null,
  intake_timing: null,
  kind: "medication",
  route: null,
  prescriber: null,
  source_url: null,
  notes: null,
  storage: null,
  nutrients: {},
  // The server always fills the class in: the stored override, else the one the name gives.
  supplement_class: "other",
  code_system: null,
  unii_code: null,
  unii_display: null,
  exclude_from_processing: false,
  taken_today: false,
  doses_today: 0,
  target_per_day: 1,
  adherence_30d: null,
  reminder_event_id: null,
  reminder_times: [],
  ...over,
});

type Props = ComponentProps<typeof RecordDrafts>;
const changes = vi.fn<(drafts: RecordDraft[]) => void>();
const latest = (): RecordDraft[] => changes.mock.calls[changes.mock.calls.length - 1][0];
/** An update draft's change set: what its request entry sends as `update`. */
const changesOf = (d: RecordDraft) => (d.op === "update" ? d.changes : undefined);
/** A new record's body, as its editor collected it. */
const bodyOf = (d: RecordDraft) => (d.op === "create" ? d.body : undefined);

/** The filing form's side of the contract: it owns the drafts and hands them back. */
function Harness({ initial = [], ...props }: Partial<Props> & { initial?: RecordDraft[] }) {
  const [drafts, setDrafts] = useState(initial);
  return (
    <RecordDrafts
      familyId="fam"
      item={item()}
      members={demoMembers}
      memberId="mem_child"
      keepEmail
      includedParts={[{ part_id: "2", filename: "results.pdf" }]}
      private={false}
      {...props}
      drafts={drafts}
      onChange={(next) => {
        changes(next);
        setDrafts(next);
      }}
    />
  );
}

function renderDrafts(
  props: Partial<Props> & { initial?: RecordDraft[] } = {},
  opts: { flags?: Record<string, boolean>; hidden?: string[] } = {},
) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // The Inbox route only renders once the flags are known (RequireFlag "email_in"): the audit's
  // provider keys them by user, session epoch and family.
  const flags = { email_in: true, insurance: true, medications: true, ...opts.flags };
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], flags);
  api.featureFlags.mockResolvedValue(flags);
  const user = { ...demoMe, hidden_features: opts.hidden ?? [] };
  const tree = (next: typeof props) => (
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={{ user } as never}>
        <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}>
          <FeatureFlagProvider>
            <Harness {...next} />
          </FeatureFlagProvider>
        </UnitContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>
  );
  const view = render(tree(props));
  // A host re-render, e.g. "File to" changing: the drafts stay in the harness's state.
  return { ...view, qc, rerenderDrafts: (next: typeof props) => view.rerender(tree(next)) };
}

const NOT_THEIRS = "That record is for someone else.";
const optionNames = (select: HTMLElement) =>
  [...(select as HTMLSelectElement).options].map((o) => o.textContent);

const addButton = () => screen.getByRole("button", { name: "Add to your records" });
async function choose(user: ReturnType<typeof userEvent.setup>, label: string) {
  await user.click(addButton());
  await user.click(await screen.findByRole("menuitem", { name: label }));
}
const menuLabels = async (user: ReturnType<typeof userEvent.setup>) => {
  await user.click(addButton());
  const labels = (await screen.findAllByRole("menuitem")).map((i) => i.textContent);
  await user.keyboard("{Escape}");
  return labels;
};
const LIST_READS = ["listInsurancePolicies", "listInsuranceClaims", "listMedicalExpenses", "listSupplements"] as const;
const WRITES = [
  "createInsuranceClaim",
  "updateInsuranceClaim",
  "createMedicalExpense",
  "updateMedicalExpense",
  "addSupplement",
  "updateSupplement",
  "createEvent",
] as const;

const priorZone = getUserTimeZone();
beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  changes.mockReset();
  api.unitUsage.mockResolvedValue({ default_private: false });
  api.listInsurancePolicies.mockResolvedValue(historyPageOf([]));
  api.listInsuranceClaims.mockResolvedValue(historyPageOf([]));
  api.listMedicalExpenses.mockResolvedValue(historyPageOf([]));
  api.listSupplements.mockResolvedValue([]);
  api.searchSupplementCatalog.mockResolvedValue({ items: [], scope: "full" as const });
});
afterEach(() => {
  cleanup();
  setUserTimeZone(priorZone);
  for (const write of WRITES) expect(api[write]).not.toHaveBeenCalled();
});

describe("RecordDrafts — when the section shows", () => {
  it("renders nothing for an older server, an empty can_add, or kinds whose flags are off", () => {
    const { can_add: _old, ...legacy } = item();
    const cases: [Partial<Props>, { flags?: Record<string, boolean>; hidden?: string[] }][] = [
      [{ item: legacy as InboxItemDetail }, {}],
      [{ item: item({ can_add: [] }) }, {}],
      [{ item: item({ can_add: ["claim", "expense"] }) }, { flags: { insurance: false } }],
      [{ item: item({ can_add: ["claim", "expense"] }) }, { hidden: ["insurance"] }],
      [{ item: item({ can_add: ["medication"] }) }, { hidden: ["medications"] }],
    ];
    for (const [props, opts] of cases) {
      const view = renderDrafts(props, opts);
      expect(screen.queryByRole("heading", { name: "Add to your records" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Add to your records" })).toBeNull();
      view.unmount();
    }
  });

  it("offers what can_add AND the composed flags allow, in order", async () => {
    const user = userEvent.setup();
    const view = renderDrafts({}, { flags: { insurance: false } });
    expect(screen.getByRole("heading", { level: 3, name: "Add to your records" })).toBeTruthy();
    expect(screen.getByText("Anything you add is saved when you file.")).toBeTruthy();
    expect(addButton().textContent?.trim()).toBe("Add");
    expect(await menuLabels(user)).toEqual(["New appointment", "New medication", "Change a medication"]);
    view.unmount();

    renderDrafts({ item: item({ can_add: ["appointment", "medication"] }) });
    expect(await menuLabels(user)).toEqual(["New appointment", "New medication", "Change a medication"]);
  });

  it("lists all seven choices when everything is on", async () => {
    const user = userEvent.setup();
    renderDrafts();
    expect(await menuLabels(user)).toEqual([
      "New appointment",
      "New insurance claim",
      "Update an insurance claim",
      "New expense",
      "Update an expense",
      "New medication",
      "Change a medication",
    ]);
    for (const read of LIST_READS) expect(api[read]).not.toHaveBeenCalled();
  });

  // A draft that will be sent is never out of sight.
  it("keeps the drafts in sight, with no Add button, once the menu has nothing left to offer", () => {
    const initial: RecordDraft[] = [
      { key: "c", kind: "claim", op: "create", body: { status: "submitted", provider: "City Hospital" } },
    ];
    const cases: [Partial<Props>, { flags?: Record<string, boolean> }][] = [
      [{ item: item({ can_add: [] }) }, {}],
      // Insurance turned off while a claim was waiting to be filed.
      [{ item: item({ can_add: ["claim", "expense"] }) }, { flags: { insurance: false } }],
    ];
    for (const [props, opts] of cases) {
      const view = renderDrafts({ ...props, initial }, opts);
      expect(screen.getByRole("heading", { name: "Add to your records" })).toBeTruthy();
      expect(screen.getByText("Anything you add is saved when you file.")).toBeTruthy();
      expect(screen.getByText("City Hospital · Submitted")).toBeTruthy();
      expect(screen.getByRole("button", { name: "Edit New insurance claim" })).toBeTruthy();
      expect(screen.getByRole("button", { name: "Remove New insurance claim" })).toBeTruthy();
      expect(screen.getByLabelText("Linked file")).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Add to your records" })).toBeNull();
      view.unmount();
    }
  });

  it("keeps focus in the section when a card goes and there is no Add button", async () => {
    const initial: RecordDraft[] = [
      { key: "a", kind: "claim", op: "create", body: { status: "submitted" } },
      { key: "b", kind: "appointment", op: "create", body: { date: "2026-10-20", time: null, title: "Dentist", location: null } },
    ];
    const user = userEvent.setup();
    renderDrafts({ initial, item: item({ can_add: [] }) });
    await user.click(screen.getByRole("button", { name: "Remove New insurance claim" }));
    expect(latest().map((d) => d.key)).toEqual(["b"]);
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Add to your records" }));
  });
});

describe("RecordDrafts — new records", () => {
  it("collects a claim in the canonical editor and shows it as a card, linked to the first attachment", async () => {
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "New insurance claim");
    const dialog = await screen.findByRole("dialog", { name: "Add a claim" });
    // The host owns the person: no "Covers" picker.
    expect(within(dialog).queryByLabelText("Covers")).toBeNull();
    await user.type(within(dialog).getByLabelText("Provider"), "City Hospital");
    await user.type(within(dialog).getByLabelText("Billed"), "240");
    await user.type(within(dialog).getByLabelText("Currency"), "USD");
    await user.click(within(dialog).getByRole("button", { name: "Add claim" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    expect(latest()).toEqual([
      {
        key: expect.any(String),
        kind: "claim",
        op: "create",
        body: {
          policy_id: null,
          service_date: null,
          status: "submitted",
          provider: "City Hospital",
          claim_number: null,
          billed_amount: 240,
          allowed_amount: null,
          insurer_paid: null,
          patient_owes: null,
          currency: "USD",
          notes: null,
        },
      },
    ]);
    expect(screen.getByText("New insurance claim")).toBeTruthy();
    expect(screen.getByText(`City Hospital · Submitted · ${formatMoney(240, "USD")}`)).toBeTruthy();
    const linked = screen.getByLabelText("Linked file") as HTMLSelectElement;
    expect(linked.value).toBe("2");
    expect([...linked.options].map((o) => [o.value, o.textContent])).toEqual([
      ["email", "This email"],
      ["2", "results.pdf"],
      ["none", "No file"],
    ]);
    expect(screen.getByRole("button", { name: "Edit New insurance claim" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove New insurance claim" })).toBeTruthy();
    // Focus comes back to the menu button the editor was opened from.
    await waitFor(() => expect(document.activeElement).toBe(addButton()));
  });

  it("prefills a new expense with the email's date in the account zone, and nothing else", async () => {
    setUserTimeZone("Pacific/Auckland");
    const user = userEvent.setup();
    const view = renderDrafts();
    await choose(user, "New expense");
    let dialog = await screen.findByRole("dialog", { name: "Add an expense" });
    // 2026-09-30 16:20Z is already 1 October in Auckland.
    expect((within(dialog).getByLabelText("Date") as HTMLInputElement).value).toBe("2026-10-01");
    expect((within(dialog).getByLabelText("Amount") as HTMLInputElement).value).toBe("");
    expect((within(dialog).getByLabelText("Paid to") as HTMLInputElement).value).toBe("");
    await user.type(within(dialog).getByLabelText("Amount"), "40");
    await user.click(within(dialog).getByRole("button", { name: "Add expense" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(latest()[0]).toMatchObject({ kind: "expense", op: "create", body: { amount: 40, expense_date: "2026-10-01" } });
    expect(bodyOf(latest()[0])).not.toHaveProperty("member_id");
    view.unmount();

    // With no sent date the received date counts — still in the account's zone.
    renderDrafts({ item: item({ sent_at: null, received_at: "2026-10-01T12:00:00Z" }) });
    await choose(user, "New expense");
    dialog = await screen.findByRole("dialog", { name: "Add an expense" });
    expect((within(dialog).getByLabelText("Date") as HTMLInputElement).value).toBe("2026-10-02");
  });

  it("collects an appointment typed by hand, with no date of its own", async () => {
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "New appointment");
    const dialog = await screen.findByRole("dialog", { name: "Edit event" });
    expect((within(dialog).getByLabelText("Date") as HTMLInputElement).value).toBe("");
    await user.type(within(dialog).getByLabelText("Title"), "Dentist");
    fireEvent.change(within(dialog).getByLabelText("Date"), { target: { value: "2026-10-20" } });
    await user.type(within(dialog).getByLabelText("Location"), "High Street");
    await user.click(within(dialog).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(latest()).toEqual([
      {
        key: expect.any(String),
        kind: "appointment",
        op: "create",
        body: { date: "2026-10-20", time: null, title: "Dentist", location: "High Street" },
      },
    ]);
    expect(screen.getByText("New appointment")).toBeTruthy();
    // An appointment links nothing itself: no Linked file choice.
    expect(screen.queryByLabelText("Linked file")).toBeNull();
  });

  // One Keep private per filing: a private filing adds no record at all, so every medication
  // the Inbox adds is not private — whatever the family's default — and the editor doesn't ask.
  it("adds a medication that is never private, whatever the family's default, and doesn't ask", async () => {
    api.unitUsage.mockResolvedValue({ default_private: true });
    const user = userEvent.setup();
    const { qc } = renderDrafts();
    // The family's default is known before the editor opens (the filing form read it already).
    qc.setQueryData(["usage", "fam"], { default_private: true });
    await choose(user, "New medication");
    const dialog = await screen.findByRole("dialog", { name: "Add medication" });
    await user.click(within(dialog).getByRole("tab", { name: "Custom" }));
    await user.type(within(dialog).getByLabelText("Name"), "Amoxicillin");
    await user.click(within(dialog).getByRole("checkbox", { name: "Dose not known" }));
    expect(within(dialog).queryByRole("switch", { name: "Keep private" })).toBeNull();
    await user.click(within(dialog).getByRole("button", { name: "Add medication" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(latest()[0]).toMatchObject({
      kind: "medication",
      op: "create",
      // The dialog's own start date (today), never the email's.
      body: { name: "Amoxicillin", kind: "medication", exclude_from_processing: false, started_on: today() },
    });
    expect(today()).not.toBe("2026-09-30");
    expect(screen.getByText("New medication")).toBeTruthy();
  });

  it("reopens a new-record card on its saved body and replaces it in place", async () => {
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "New insurance claim");
    let dialog = await screen.findByRole("dialog", { name: "Add a claim" });
    await user.type(within(dialog).getByLabelText("Provider"), "City Hospital");
    await user.click(within(dialog).getByRole("button", { name: "Add claim" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const [first] = latest();

    const edit = screen.getByRole("button", { name: "Edit New insurance claim" });
    await user.click(edit);
    dialog = await screen.findByRole("dialog", { name: "Add a claim" });
    expect((within(dialog).getByLabelText("Provider") as HTMLInputElement).value).toBe("City Hospital");
    await user.clear(within(dialog).getByLabelText("Provider"));
    await user.type(within(dialog).getByLabelText("Provider"), "City Clinic");
    await user.click(within(dialog).getByRole("button", { name: "Add claim" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    expect(latest()).toHaveLength(1);
    expect(latest()[0]).toMatchObject({ key: first.key, body: { provider: "City Clinic" } });
    expect(screen.getAllByText("New insurance claim")).toHaveLength(1);
    await waitFor(() => expect(document.activeElement).toBe(edit));
  });

  it("reopens a new expense on its saved body", async () => {
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "New expense");
    let dialog = await screen.findByRole("dialog", { name: "Add an expense" });
    const date = (within(dialog).getByLabelText("Date") as HTMLInputElement).value;
    await user.type(within(dialog).getByLabelText("Amount"), "40");
    await user.type(within(dialog).getByLabelText("Paid to"), "Pharmacy");
    await user.click(within(dialog).getByRole("button", { name: "Add expense" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const [first] = latest();

    await user.click(screen.getByRole("button", { name: "Edit New expense" }));
    dialog = await screen.findByRole("dialog", { name: "Add an expense" });
    expect((within(dialog).getByLabelText("Amount") as HTMLInputElement).value).toBe("40");
    expect((within(dialog).getByLabelText("Paid to") as HTMLInputElement).value).toBe("Pharmacy");
    expect((within(dialog).getByLabelText("Date") as HTMLInputElement).value).toBe(date);
    await user.clear(within(dialog).getByLabelText("Amount"));
    await user.type(within(dialog).getByLabelText("Amount"), "45");
    await user.click(within(dialog).getByRole("button", { name: "Add expense" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(latest()).toHaveLength(1);
    expect(latest()[0]).toMatchObject({ key: first.key, body: { amount: 45, paid_to: "Pharmacy", expense_date: date } });
  });

  it("reopens a new medication on its saved body, with no catalogue tabs", async () => {
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "New medication");
    let dialog = await screen.findByRole("dialog", { name: "Add medication" });
    await user.click(within(dialog).getByRole("tab", { name: "Custom" }));
    await user.type(within(dialog).getByLabelText("Name"), "Amoxicillin");
    await user.type(within(dialog).getByLabelText("Dose"), "500");
    await user.selectOptions(within(dialog).getByLabelText("Dose unit"), "mg");
    await user.click(within(dialog).getByRole("button", { name: "Add medication" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const [first] = latest();
    expect(screen.getByText("Amoxicillin · 500 mg")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Edit New medication" }));
    dialog = await screen.findByRole("dialog", { name: "Add medication" });
    expect(within(dialog).queryByRole("tab")).toBeNull();
    expect((within(dialog).getByLabelText("Name") as HTMLInputElement).value).toBe("Amoxicillin");
    expect((within(dialog).getByLabelText("Dose") as HTMLInputElement).value).toBe("500");
    await user.click(within(dialog).getByRole("button", { name: "Add medication" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(latest()).toHaveLength(1);
    expect(latest()[0]).toMatchObject({ key: first.key, body: { name: "Amoxicillin", dose: 500, dose_unit: "mg" } });
  });

  it("reopens a new appointment on its saved body", async () => {
    const initial: RecordDraft[] = [
      { key: "a", kind: "appointment", op: "create", body: { date: "2026-10-20", time: "09:30", title: "Dentist", location: "High Street" } },
    ];
    const user = userEvent.setup();
    renderDrafts({ initial });
    await user.click(screen.getByRole("button", { name: "Edit New appointment" }));
    const dialog = await screen.findByRole("dialog", { name: "Edit event" });
    expect((within(dialog).getByLabelText("Title") as HTMLInputElement).value).toBe("Dentist");
    expect((within(dialog).getByLabelText("Date") as HTMLInputElement).value).toBe("2026-10-20");
    expect((within(dialog).getByLabelText("Time") as HTMLInputElement).value).toBe("09:30");
    expect((within(dialog).getByLabelText("Location") as HTMLInputElement).value).toBe("High Street");
    await user.clear(within(dialog).getByLabelText("Location"));
    await user.type(within(dialog).getByLabelText("Location"), "Outpatients B");
    await user.click(within(dialog).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(latest()).toEqual([
      { key: "a", kind: "appointment", op: "create", body: { date: "2026-10-20", time: "09:30", title: "Dentist", location: "Outpatients B" } },
    ]);
  });

  it("removes only the card asked for", async () => {
    const initial: RecordDraft[] = [
      { key: "a", kind: "expense", op: "create", body: { amount: 40, category: "copay", expense_date: "2026-09-30", reimbursable: false, paid_to: "Pharmacy" } },
      { key: "b", kind: "appointment", op: "create", body: { date: "2026-10-20", time: "09:30", title: "Dentist", location: null } },
    ];
    const user = userEvent.setup();
    renderDrafts({ initial });
    await user.click(screen.getByRole("button", { name: "Remove New expense" }));
    expect(latest().map((d) => d.key)).toEqual(["b"]);
    expect(screen.queryByText("New expense")).toBeNull();
    expect(screen.getByText("New appointment")).toBeTruthy();
    // The button left with its card; focus stays in the section.
    expect(document.activeElement).toBe(addButton());
  });
});

describe("RecordDrafts — the linked file", () => {
  const claimDraft: RecordDraft = { key: "c", kind: "claim", op: "create", body: { status: "submitted" } };
  const options = () =>
    [...(screen.getByLabelText("Linked file") as HTMLSelectElement).options].map((o) => o.textContent);

  it("offers This email only while the email is kept, and stores an explicit No file", async () => {
    const user = userEvent.setup();
    const view = renderDrafts({ initial: [claimDraft], keepEmail: false });
    expect(options()).toEqual(["results.pdf", "No file"]);
    await user.selectOptions(screen.getByLabelText("Linked file"), "No file");
    expect(latest()[0]).toMatchObject({ key: "c", file: "none" });
    expect((screen.getByLabelText("Linked file") as HTMLSelectElement).value).toBe("none");
    view.unmount();

    renderDrafts({ initial: [claimDraft], keepEmail: false, includedParts: [] });
    expect(options()).toEqual(["No file"]);
  });

  it("shows the fallback once the chosen attachment stops being filed", () => {
    renderDrafts({ initial: [{ ...claimDraft, file: "3" }], includedParts: [{ part_id: "2", filename: "results.pdf" }] });
    expect((screen.getByLabelText("Linked file") as HTMLSelectElement).value).toBe("2");
  });

  // On an update no new file keeps the record's link, so the option says so when it has one.
  it("names the no-new-file option for what it does to the record", () => {
    renderDrafts({
      initial: [
        claimDraft,
        { key: "u", kind: "claim", op: "update", target: claim({ document_id: "doc-1" }), changes: { status: "paid" } },
        { key: "e", kind: "expense", op: "update", target: expense({ document_id: null }), changes: { paid_to: "Chemist" } },
      ],
    });
    const select = (card: RegExp) => within(screen.getByRole("group", { name: card })).getByLabelText("Linked file");
    expect(optionNames(select(/^New insurance claim/))).toEqual(["This email", "results.pdf", "No file"]);
    const linked = select(/^Insurance claim update/) as HTMLSelectElement;
    expect(optionNames(linked)).toEqual(["This email", "results.pdf", "Keep current file"]);
    expect(linked.options[2].value).toBe("none");
    expect(optionNames(select(/^Expense update/))).toEqual(["This email", "results.pdf", "No file"]);
  });
});

describe("RecordDrafts — updating a record", () => {
  it("reads nothing until a picker opens, then lists the person's and family-wide claims", async () => {
    api.listInsuranceClaims.mockResolvedValue(historyPageOf([
      claim({}),
      claim({ id: "claim-2", member_id: null, provider: "Family Dental", status: "submitted" }),
      claim({ id: "claim-3", member_id: "mem_partner", provider: "Elsewhere" }),
    ]));
    const user = userEvent.setup();
    renderDrafts();
    await user.click(addButton());
    await screen.findAllByRole("menuitem");
    for (const read of LIST_READS) expect(api[read]).not.toHaveBeenCalled();
    await user.click(screen.getByRole("menuitem", { name: "Update an insurance claim" }));

    const picker = await screen.findByRole("dialog", { name: "Which claim?" });
    expect(api.listInsuranceClaims).toHaveBeenCalledWith("fam", undefined, expect.objectContaining({ cursor: null }));
    expect(api.listMedicalExpenses).not.toHaveBeenCalled();
    expect(api.listSupplements).not.toHaveBeenCalled();
    await within(picker).findByRole("button", { name: /City Hospital/ });
    expect(within(picker).getByRole("button", { name: /Family Dental/ })).toBeTruthy();
    expect(within(picker).queryByRole("button", { name: /Elsewhere/ })).toBeNull();

    await user.click(within(picker).getByRole("button", { name: /City Hospital/ }));
    let editor = await screen.findByRole("dialog", { name: "Edit claim" });
    expect((within(editor).getByLabelText("Provider") as HTMLInputElement).value).toBe("City Hospital");
    await user.selectOptions(within(editor).getByLabelText("Status"), "paid");
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const [draft] = latest();
    expect(draft).toMatchObject({ kind: "claim", op: "update", target: { id: "claim-1" } });
    // Only what changed: never the record's person, link, or any field left as it was.
    expect(changesOf(draft)).toStrictEqual({ status: "paid" });
    expect(screen.getByText("Insurance claim update")).toBeTruthy();
    // The record's own label, then only what changes.
    expect(screen.getByText("City Hospital · Paid")).toBeTruthy();

    // Reopening shows the saved change over the record.
    await user.click(screen.getByRole("button", { name: "Edit Insurance claim update" }));
    editor = await screen.findByRole("dialog", { name: "Edit claim" });
    expect((within(editor).getByLabelText("Status") as HTMLSelectElement).value).toBe("paid");
    expect((within(editor).getByLabelText("Provider") as HTMLInputElement).value).toBe("City Hospital");
  });

  it("says when the person has nothing to update", async () => {
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Update an expense");
    const picker = await screen.findByRole("dialog", { name: "Which expense?" });
    expect(await within(picker).findByText("No expenses for Robin Doe.")).toBeTruthy();
    expect(api.listMedicalExpenses).toHaveBeenCalledWith("fam", undefined, expect.objectContaining({ cursor: null }));
  });

  it("offers a retry when a picker's read fails, inside the picker", async () => {
    api.listMedicalExpenses.mockRejectedValueOnce(new NetworkError()).mockResolvedValueOnce(historyPageOf([expense({})]));
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Update an expense");
    const picker = await screen.findByRole("dialog", { name: "Which expense?" });
    // The canonical section read error, naming the list it couldn't read.
    expect(
      await within(picker).findByText(
        "We can't tell you about expenses for Robin Doe yet — this didn't load. Nothing has been lost.",
      ),
    ).toBeTruthy();
    expect(within(picker).queryByText("Couldn't load your Inbox.")).toBeNull();
    await user.click(within(picker).getByRole("button", { name: "Try again" }));
    expect(await within(picker).findByRole("button", { name: new RegExp(formatMoney(40, "USD").replace("$", "\\$")) })).toBeTruthy();
  });

  // A row reads as it does on its own page.
  it("reads each claim row as the Insurance page does, with what was billed", async () => {
    api.listInsuranceClaims.mockResolvedValue(historyPageOf([
      claim({}),
      claim({ id: "claim-2", member_id: null, provider: null, claim_number: "", service_date: null, billed_amount: null }),
    ]));
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Update an insurance claim");
    const picker = await screen.findByRole("dialog", { name: "Which claim?" });
    const full = await within(picker).findByRole("button", { name: /City Hospital/ });
    expect(within(full).getByText("City Hospital")).toBeTruthy();
    expect(
      within(full).getByText(`Approved · ${formatDate("2026-09-01")} · #A-1 · Billed ${formatMoney(240, "USD")}`),
    ).toBeTruthy();
    // Blanks are skipped: no date, no bare "#", nothing billed.
    const bare = within(picker).getByRole("button", { name: /^Claim/ });
    expect(within(bare).getByText("Approved")).toBeTruthy();
    expect(bare.textContent).not.toContain("#");
  });

  it("reads each medication row as the Medications page does", async () => {
    api.listSupplements.mockResolvedValue([
      // A dose that says when itself hides the pre-schedule time of day ("evening").
      medication({
        intake_timing: "with_food",
        timing: "evening",
        schedule: { ...daily, slots: [{ time: "08:00", label: null }] },
      }),
      medication({ id: "med-2", name: "Aspirin", dose: null, dose_unit: null, timing: "morning" }),
    ]);
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Change a medication");
    const picker = await screen.findByRole("dialog", { name: "Which medication?" });
    const metformin = await within(picker).findByRole("button", { name: /Metformin/ });
    expect(within(metformin).getByText(`500 mg · Every day · ${formatClock("08:00")} · With food`)).toBeTruthy();
    // No dose to show; a pre-schedule time of day shows while no dose says when itself.
    const aspirin = within(picker).getByRole("button", { name: /Aspirin/ });
    expect(within(aspirin).getByText("Every day · once a day · Morning")).toBeTruthy();
  });

  // As the Medications row and the phones' doseLine say a dose: the unit alone when there's no
  // amount.
  it("says a cleared dose with its unit alone", () => {
    renderDrafts({
      initial: [{ key: "m", kind: "medication", op: "update", target: medication({}), changes: { dose: null } }],
    });
    expect(screen.getByRole("group", { name: "Medication change Metformin · mg" })).toBeTruthy();
  });

  it("changes one of the person's active medications", async () => {
    api.listSupplements.mockResolvedValue([medication({})]);
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Change a medication");
    const picker = await screen.findByRole("dialog", { name: "Which medication?" });
    expect(api.listSupplements).toHaveBeenCalledWith("fam", { member_id: "mem_child", kind: "medication" });
    await user.click(await within(picker).findByRole("button", { name: /Metformin/ }));
    let editor = await screen.findByRole("dialog", { name: "Edit medication" });
    await user.clear(within(editor).getByLabelText("Dose"));
    await user.type(within(editor).getByLabelText("Dose"), "1000");
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const [draft] = latest();
    expect(draft).toMatchObject({ kind: "medication", op: "update", target: { id: "med-1" } });
    expect(changesOf(draft)).toStrictEqual({ dose: 1000 });
    expect(screen.getByText("Medication change")).toBeTruthy();
    expect(screen.getByText("Metformin · 1000 mg")).toBeTruthy();

    // Reopening shows the saved change over the record; a rename shows after the old
    // name.
    await user.click(screen.getByRole("button", { name: "Edit Medication change" }));
    editor = await screen.findByRole("dialog", { name: "Edit medication" });
    expect((within(editor).getByLabelText("Dose") as HTMLInputElement).value).toBe("1000");
    expect((within(editor).getByLabelText("Name") as HTMLInputElement).value).toBe("Metformin");
    await user.clear(within(editor).getByLabelText("Name"));
    await user.type(within(editor).getByLabelText("Name"), "Metformin XR");
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(latest()).toHaveLength(1);
    expect(latest()[0]).toMatchObject({ key: draft.key, target: { id: "med-1", name: "Metformin" } });
    // Every re-save is compared with the record as it was picked, so the first change stays.
    const [renamed] = latest();
    expect(changesOf(renamed)).toStrictEqual({ name: "Metformin XR", dose: 1000 });
    expect(screen.getByText("Metformin · Metformin XR · 1000 mg")).toBeTruthy();
  });

  it("updates an expense and reopens it on the saved change", async () => {
    api.listMedicalExpenses.mockResolvedValue(historyPageOf([expense({ document_id: "doc-1" })]));
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Update an expense");
    const picker = await screen.findByRole("dialog", { name: "Which expense?" });
    await user.click(await within(picker).findByRole("button", { name: /Pharmacy/ }));
    let editor = await screen.findByRole("dialog", { name: "Edit expense" });
    await user.clear(within(editor).getByLabelText("Paid to"));
    await user.type(within(editor).getByLabelText("Paid to"), "Chemist");
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const [draft] = latest();
    expect(draft).toMatchObject({ kind: "expense", op: "update", target: { id: "exp-1" } });
    expect(changesOf(draft)).toStrictEqual({ paid_to: "Chemist" });
    expect(screen.getByText("Expense update")).toBeTruthy();
    expect(screen.getByText(`${formatMoney(40, "USD")} · Chemist`)).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Edit Expense update" }));
    editor = await screen.findByRole("dialog", { name: "Edit expense" });
    expect((within(editor).getByLabelText("Paid to") as HTMLInputElement).value).toBe("Chemist");
    expect((within(editor).getByLabelText("Amount") as HTMLInputElement).value).toBe("40");
  });

  it("says so when the person takes no medication", async () => {
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Change a medication");
    const picker = await screen.findByRole("dialog", { name: "Which medication?" });
    expect(await within(picker).findByText("No medications for Robin Doe.")).toBeTruthy();
  });
});

describe("RecordDrafts — a claim or expense editor waits for its lists", () => {
  it("shows the canonical pending state under the draft's title, with Cancel", async () => {
    api.listInsurancePolicies.mockReturnValue(new Promise(() => {}));
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "New insurance claim");
    const wait = await screen.findByRole("dialog", { name: "New insurance claim" });
    expect(within(wait).getByRole("status", { name: "Loading" })).toBeTruthy();
    // The editor would offer an empty Policy list as if there were none.
    expect(screen.queryByRole("dialog", { name: "Add a claim" })).toBeNull();
    await user.click(within(wait).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // Focus goes back to the button it was opened from, as it does from an editor.
    await waitFor(() => expect(document.activeElement).toBe(addButton()));
    expect(changes).not.toHaveBeenCalled();
  });

  it("titles the wait after the update when a claim was picked", async () => {
    api.listInsuranceClaims.mockResolvedValue(historyPageOf([claim({})]));
    api.listInsurancePolicies.mockReturnValue(new Promise(() => {}));
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Update an insurance claim");
    const picker = await screen.findByRole("dialog", { name: "Which claim?" });
    await user.click(await within(picker).findByRole("button", { name: /City Hospital/ }));
    const wait = await screen.findByRole("dialog", { name: "Insurance claim update" });
    expect(within(wait).getByRole("status", { name: "Loading" })).toBeTruthy();
    expect(screen.queryByRole("dialog", { name: "Edit claim" })).toBeNull();
  });

  it("says the policies didn't load, and opens the editor once Try again reads them", async () => {
    api.listInsurancePolicies.mockRejectedValueOnce(new NetworkError()).mockResolvedValueOnce(historyPageOf([policy]));
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "New insurance claim");
    const wait = await screen.findByRole("dialog", { name: "New insurance claim" });
    expect(
      await within(wait).findByText(
        "We can't tell you about your insurance policies yet — this didn't load. Nothing has been lost.",
      ),
    ).toBeTruthy();
    expect(within(wait).getByRole("button", { name: "Cancel" })).toBeTruthy();
    await user.click(within(wait).getByRole("button", { name: "Try again" }));

    const editor = await screen.findByRole("dialog", { name: "Add a claim" });
    expect(within(editor).getByRole("option", { name: "Aegis Health" })).toBeTruthy();
    expect(api.listInsurancePolicies).toHaveBeenCalledTimes(2);
    // The editor takes focus from the wait as it replaces it.
    await waitFor(() => expect(editor.contains(document.activeElement)).toBe(true));
    await user.click(within(editor).getByRole("button", { name: "Add claim" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(latest()).toHaveLength(1);
    await waitFor(() => expect(document.activeElement).toBe(addButton()));
  });

  it("waits for the policies and the claims before an expense editor, retrying only what failed", async () => {
    api.listInsurancePolicies.mockResolvedValue(historyPageOf([policy]));
    api.listInsuranceClaims.mockRejectedValueOnce(new NetworkError()).mockResolvedValueOnce(historyPageOf([claim({})]));
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "New expense");
    const wait = await screen.findByRole("dialog", { name: "New expense" });
    expect(
      await within(wait).findByText(
        "We can't tell you about your insurance policies and claims yet — this didn't load. Nothing has been lost.",
      ),
    ).toBeTruthy();
    await user.click(within(wait).getByRole("button", { name: "Try again" }));

    const editor = await screen.findByRole("dialog", { name: "Add an expense" });
    expect(within(editor).getByRole("option", { name: "Aegis Health" })).toBeTruthy();
    expect(within(editor).getByRole("option", { name: "City Hospital" })).toBeTruthy();
    expect(api.listInsurancePolicies).toHaveBeenCalledTimes(1);
    expect(api.listInsuranceClaims).toHaveBeenCalledTimes(2);
  });

  it("never swaps an open editor out when a later re-read fails", async () => {
    api.listInsurancePolicies.mockResolvedValueOnce(historyPageOf([policy])).mockRejectedValue(new NetworkError());
    const user = userEvent.setup();
    const { qc } = renderDrafts();
    await choose(user, "New insurance claim");
    const editor = await screen.findByRole("dialog", { name: "Add a claim" });
    await user.type(within(editor).getByLabelText("Provider"), "City Hospital");

    await act(() => qc.invalidateQueries({ queryKey: ["insurance", "fam"] }));
    await waitFor(() => expect(qc.getQueryState(["insurance", "fam"])?.status).toBe("error"));
    expect(api.listInsurancePolicies).toHaveBeenCalledTimes(2);
    // The same editor, the typing and the last known policies all stay.
    expect(screen.getByRole("dialog", { name: "Add a claim" })).toBe(editor);
    expect((within(editor).getByLabelText("Provider") as HTMLInputElement).value).toBe("City Hospital");
    expect(within(editor).getByRole("option", { name: "Aegis Health" })).toBeTruthy();
    expect(screen.queryByText(/We can't tell you about your insurance policies/)).toBeNull();
  });
});

describe("RecordDrafts — an update sends only what changed (changedFields)", () => {
  // Every field set, as the server returns them: an editor saved untouched must hand back no
  // change at all. Each also carries a field its editor doesn't manage (`description`), which no
  // update may clear.
  const fullClaim = claim({
    policy_id: "policy-1",
    allowed_amount: 200,
    insurer_paid: 160.5,
    patient_owes: 39.5,
    notes: "Physio, six sessions",
    description: "From the insurer's letter",
    document_id: "doc-1",
  });
  const fullExpense = expense({
    policy_id: "policy-1",
    claim_id: "claim-1",
    category: "prescription",
    reimbursable: true,
    amount: 12.5,
    reimbursed_amount: 5,
    notes: "Inhaler",
    description: "From the pharmacy",
    document_id: "doc-2",
  });
  const fullMedication = medication({
    brand: "Glucophage",
    form: "tablet",
    route: "oral",
    prescriber: "Dr Patel",
    source_url: "https://example.com/metformin",
    notes: "With a full glass of water",
    storage: "Below 25°C",
    intake_timing: "with_food",
    nutrients: { vitamin_b12_ug: 2.4 },
    is_course: true,
    started_on: "2026-10-01",
    ended_on: "2026-10-14",
    schedule: {
      ...daily,
      anchor_date: "2026-10-01",
      slots: [{ time: "08:00", label: null }, { time: "20:00", label: "with_dinner" }],
      remind: true,
      tz: "Europe/London",
    },
  });

  /** Update → pick the row → Save changes in the canonical editor without touching it. */
  async function saveUntouched(user: ReturnType<typeof userEvent.setup>, menu: string, picker: string, row: RegExp, editor: string) {
    await choose(user, menu);
    const list = await screen.findByRole("dialog", { name: picker });
    await user.click(await within(list).findByRole("button", { name: row }));
    const dialog = await screen.findByRole("dialog", { name: editor });
    await user.click(within(dialog).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  }

  it("hands back an untouched claim as no change", async () => {
    api.listInsuranceClaims.mockResolvedValue(historyPageOf([fullClaim]));
    api.listInsurancePolicies.mockResolvedValue(historyPageOf([policy]));
    const user = userEvent.setup();
    renderDrafts();
    await saveUntouched(user, "Update an insurance claim", "Which claim?", /City Hospital/, "Edit claim");
    expect(changesOf(latest()[0])).toStrictEqual({});
    // The record's own name, and nothing after it.
    expect(screen.getByRole("group", { name: "Insurance claim update City Hospital" })).toBeTruthy();
  });

  it("hands back an untouched expense as no change", async () => {
    api.listMedicalExpenses.mockResolvedValue(historyPageOf([fullExpense]));
    api.listInsurancePolicies.mockResolvedValue(historyPageOf([policy]));
    api.listInsuranceClaims.mockResolvedValue(historyPageOf([claim({})]));
    const user = userEvent.setup();
    renderDrafts();
    await saveUntouched(user, "Update an expense", "Which expense?", /Pharmacy/, "Edit expense");
    expect(changesOf(latest()[0])).toStrictEqual({});
  });

  it("hands back an untouched medication as no change", async () => {
    api.listSupplements.mockResolvedValue([fullMedication]);
    const user = userEvent.setup();
    renderDrafts();
    await saveUntouched(user, "Change a medication", "Which medication?", /Metformin/, "Edit medication");
    expect(changesOf(latest()[0])).toStrictEqual({});
  });

  // A schedule saved before zones existed has none; the editor stamps its own zone on any save
  // . Untouched, that is no change the person made, so it isn't sent.
  it("hands back an untouched medication whose schedule has no zone as no change", async () => {
    api.listSupplements.mockResolvedValue([
      medication({ schedule: { ...daily, slots: [{ time: "08:00", label: null }], remind: true, tz: null } }),
    ]);
    const user = userEvent.setup();
    renderDrafts();
    await saveUntouched(user, "Change a medication", "Which medication?", /Metformin/, "Edit medication");
    expect(changesOf(latest()[0])).toStrictEqual({});
  });

  // A medication from before dose schedules: twice a day, one reminder time, "bedtime" as its time
  // of day. The edit dialog opens it migrated — the untimed dose gets a time, a dose that says when
  // replaces the time of day, and a time of day no dose says yet becomes dose 1's label — and
  // saves it so. None of that is a change the person made, so it isn't sent (as on Android/iOS).
  const legacy = (over: Partial<Supplement> = {}) =>
    medication({ schedule: undefined, frequency: "twice_daily", reminder_times: ["08:00"], timing: "bedtime", ...over });
  // Once a day with no reminder, so no dose says when: the dialog opens "bedtime" on dose 1.
  const atBedtime = (over: Partial<Supplement> = {}) => legacy({ frequency: "daily", reminder_times: [], ...over });
  it.each([
    ["as a copy without a schedule holds it", legacy()],
    [
      "as the live API sends it, with its derived schedule",
      legacy({ schedule: { ...daily, slots: [{ time: "08:00", label: null }, { time: null, label: null }], remind: true } }),
    ],
    ["once a day with no reminder, its time of day on dose 1", atBedtime()],
  ])("hands back an untouched pre-schedule medication as no change: %s", async (_shape, row) => {
    api.listSupplements.mockResolvedValue([row]);
    const user = userEvent.setup();
    renderDrafts();
    await saveUntouched(user, "Change a medication", "Which medication?", /Metformin/, "Edit medication");
    expect(changesOf(latest()[0])).toStrictEqual({});
    // So the card says so, and File waits on it.
    expect(screen.getByRole("group", { name: "Medication change Metformin Nothing to change" })).toBeTruthy();
  });

  // Android and iOS store "No preference" as "no_preference"; this dialog saves it as no preference
  // at all (null). Untouched, that is no change the person made either.
  it("hands back an untouched medication a phone saved with no food preference as no change", async () => {
    api.listSupplements.mockResolvedValue([medication({ intake_timing: "no_preference" })]);
    const user = userEvent.setup();
    renderDrafts();
    await saveUntouched(user, "Change a medication", "Which medication?", /Metformin/, "Edit medication");
    expect(changesOf(latest()[0])).toStrictEqual({});
  });

  // Android keeps a keyboard suggestion's trailing space in the form, unit and notes; this dialog
  // trims what it sends. That is no change the person made either.
  it("hands back an untouched medication a phone saved with trailing spaces as no change", async () => {
    api.listSupplements.mockResolvedValue([medication({ dose_unit: "mg ", form: "tablet ", notes: "With water " })]);
    const user = userEvent.setup();
    renderDrafts();
    await saveUntouched(user, "Change a medication", "Which medication?", /Metformin/, "Edit medication");
    expect(changesOf(latest()[0])).toStrictEqual({});
    expect(screen.getByRole("group", { name: "Medication change Metformin Nothing to change" })).toBeTruthy();
  });

  // The stored row stays as it is: the server reads its schedule from the legacy fields as before.
  it("sends only the dose when a pre-schedule medication's dose changes", async () => {
    api.listSupplements.mockResolvedValue([legacy()]);
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Change a medication");
    const list = await screen.findByRole("dialog", { name: "Which medication?" });
    await user.click(await within(list).findByRole("button", { name: /Metformin/ }));
    const editor = await screen.findByRole("dialog", { name: "Edit medication" });
    await user.clear(within(editor).getByLabelText("Dose"));
    await user.type(within(editor).getByLabelText("Dose"), "1000");
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(changesOf(latest()[0])).toStrictEqual({ dose: 1000 });
    expect(screen.getByText("Metformin · 1000 mg")).toBeTruthy();
    expect(screen.queryByText("Nothing to change")).toBeNull();
  });

  // The dialog opens a stored "bedtime" on dose 1 and sends no `timing` of its own, so a changed
  // schedule also sends `timing` whenever it differs from the STORED record's. Else dose 1 set to "No
  // label" leaves "bedtime" stored: every summary says "At bedtime" again, and the card reopens with
  // it back on dose 1. An untouched save is still no change: the `atBedtime()` row above.
  // TWIN: Android RegimenDraftEditorsTest ↔ iOS InboxNavigationTests, the same four cases.
  describe("a time of day the dialog opens on dose 1", () => {
    async function editMetformin(user: ReturnType<typeof userEvent.setup>) {
      await choose(user, "Change a medication");
      const list = await screen.findByRole("dialog", { name: "Which medication?" });
      await user.click(await within(list).findByRole("button", { name: /Metformin/ }));
      return screen.findByRole("dialog", { name: "Edit medication" });
    }
    async function save(user: ReturnType<typeof userEvent.setup>, editor: HTMLElement) {
      await user.click(within(editor).getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    }
    const whenOne = (editor: HTMLElement) => within(editor).getByLabelText("When 1") as HTMLSelectElement;

    it("is cleared with it when dose 1 is set to No label, and the card reopens with no label", async () => {
      api.listSupplements.mockResolvedValue([atBedtime()]);
      const user = userEvent.setup();
      renderDrafts();
      let editor = await editMetformin(user);
      expect(whenOne(editor).value).toBe("bedtime");
      await user.selectOptions(whenOne(editor), "No label");
      await save(user, editor);
      const cleared = changesOf(latest()[0]);
      expect(cleared).toStrictEqual({
        schedule: expect.objectContaining({ slots: [{ time: null, label: null }] }),
        timing: null,
      });

      // Reopened on the change: no label, and saved untouched it is the same change, not nothing.
      await user.click(screen.getByRole("button", { name: "Edit Medication change" }));
      editor = await screen.findByRole("dialog", { name: "Edit medication" });
      expect(whenOne(editor).value).toBe("");
      await save(user, editor);
      expect(changesOf(latest()[0])).toStrictEqual(cleared);
      expect(screen.getByRole("group", { name: "Medication change Metformin" })).toBeTruthy();
    });

    it("stays stored when only the dose changes", async () => {
      api.listSupplements.mockResolvedValue([atBedtime()]);
      const user = userEvent.setup();
      renderDrafts();
      const editor = await editMetformin(user);
      await user.clear(within(editor).getByLabelText("Dose"));
      await user.type(within(editor).getByLabelText("Dose"), "1000");
      await save(user, editor);
      expect(changesOf(latest()[0])).toStrictEqual({ dose: 1000 });
    });

    it("is not sent with a schedule change when none is stored", async () => {
      api.listSupplements.mockResolvedValue([atBedtime({ timing: null })]);
      const user = userEvent.setup();
      renderDrafts();
      const editor = await editMetformin(user);
      expect(whenOne(editor).value).toBe("");
      await user.selectOptions(whenOne(editor), "With breakfast");
      await save(user, editor);
      expect(changesOf(latest()[0])).toStrictEqual({
        schedule: expect.objectContaining({ slots: [expect.objectContaining({ label: "with_breakfast" })] }),
      });
    });
  });

  it("compares every save with the record as picked: a change stays, an undone one goes", async () => {
    api.listInsuranceClaims.mockResolvedValue(historyPageOf([fullClaim]));
    api.listInsurancePolicies.mockResolvedValue(historyPageOf([policy]));
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Update an insurance claim");
    const list = await screen.findByRole("dialog", { name: "Which claim?" });
    await user.click(await within(list).findByRole("button", { name: /City Hospital/ }));
    let editor = await screen.findByRole("dialog", { name: "Edit claim" });
    await user.selectOptions(within(editor).getByLabelText("Status"), "paid");
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const [first] = latest();
    expect(changesOf(first)).toStrictEqual({ status: "paid" });

    // Reopened on the change and saved again untouched: the same change.
    await user.click(screen.getByRole("button", { name: "Edit Insurance claim update" }));
    editor = await screen.findByRole("dialog", { name: "Edit claim" });
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(latest()).toHaveLength(1);
    expect(latest()[0].key).toBe(first.key);
    expect(changesOf(latest()[0])).toStrictEqual({ status: "paid" });

    // Put back as it was: nothing left to send.
    await user.click(screen.getByRole("button", { name: "Edit Insurance claim update" }));
    editor = await screen.findByRole("dialog", { name: "Edit claim" });
    await user.selectOptions(within(editor).getByLabelText("Status"), "approved");
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(changesOf(latest()[0])).toStrictEqual({});
  });

  it("sends a cleared field as an explicit blank", async () => {
    api.listInsuranceClaims.mockResolvedValue(historyPageOf([fullClaim]));
    api.listInsurancePolicies.mockResolvedValue(historyPageOf([policy]));
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Update an insurance claim");
    const list = await screen.findByRole("dialog", { name: "Which claim?" });
    await user.click(await within(list).findByRole("button", { name: /City Hospital/ }));
    const editor = await screen.findByRole("dialog", { name: "Edit claim" });
    await user.clear(within(editor).getByLabelText("Billed"));
    await user.clear(within(editor).getByLabelText("Notes"));
    await user.selectOptions(within(editor).getByLabelText("Policy"), "—");
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(changesOf(latest()[0])).toStrictEqual({ billed_amount: null, notes: "", policy_id: null });
  });

  it("shows a change of currency alone in the card's line", () => {
    renderDrafts({ initial: [{ key: "u", kind: "claim", op: "update", target: fullClaim, changes: { currency: "EUR" } }] });
    expect(screen.getByText(`City Hospital · ${formatMoney(240, "EUR")}`)).toBeTruthy();
  });
});

describe("RecordDrafts — an update that changes nothing", () => {
  const NOTHING = "Nothing to change";

  it("says so on a medication change that changes nothing: a medication links no file", () => {
    renderDrafts({ initial: [{ key: "m", kind: "medication", op: "update", target: medication({}), changes: {} }] });
    const note = screen.getByText(NOTHING);
    expect(note.getAttribute("role")).toBe("alert");
    // Heard with the card, as the other-person note is.
    expect(screen.getByRole("group", { name: `Medication change Metformin ${NOTHING}` })).toBeTruthy();
    expect(changes).not.toHaveBeenCalled();
  });

  it("says so on a claim or expense update only while it links no file either", async () => {
    const user = userEvent.setup();
    renderDrafts({
      initial: [{ key: "u", kind: "claim", op: "update", target: claim({ document_id: "doc-1" }), changes: {} }],
    });
    // The first attachment links by default: that is something to do.
    expect(screen.queryByText(NOTHING)).toBeNull();
    await user.selectOptions(screen.getByLabelText("Linked file"), "Keep current file");
    expect(screen.getByText(NOTHING)).toBeTruthy();
    await user.selectOptions(screen.getByLabelText("Linked file"), "This email");
    expect(screen.queryByText(NOTHING)).toBeNull();
  });

  it("says so when there is no file to link at all, and never on a new record", () => {
    renderDrafts({
      keepEmail: false,
      includedParts: [],
      initial: [
        { key: "e", kind: "expense", op: "update", target: expense({}), changes: {} },
        { key: "n", kind: "expense", op: "create", body: { amount: 40, category: "copay", expense_date: "2026-09-30", reimbursable: false } },
      ],
    });
    expect(screen.getAllByText(NOTHING)).toHaveLength(1);
    expect(within(screen.getByRole("group", { name: /^Expense update/ })).getByText(NOTHING)).toBeTruthy();
  });
});

describe("RecordDrafts — private medications", () => {
  const PRIVATE_NOTE = "Private medications aren't listed. Change them from Medications.";

  it("leaves private medications out of the picker, and says so", async () => {
    api.listSupplements.mockResolvedValue([
      medication({}),
      medication({ id: "med-2", name: "Estradiol", exclude_from_processing: true }),
      // Not the person's: the picker keeps the same-person rule (updateTargetFits) too.
      medication({ id: "med-3", name: "Lisinopril", member_id: "mem_partner" }),
    ]);
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Change a medication");
    const picker = await screen.findByRole("dialog", { name: "Which medication?" });
    await within(picker).findByRole("button", { name: /Metformin/ });
    expect(within(picker).queryByRole("button", { name: /Estradiol/ })).toBeNull();
    expect(within(picker).queryByRole("button", { name: /Lisinopril/ })).toBeNull();
    expect(within(picker).getByText(PRIVATE_NOTE)).toBeTruthy();
  });

  it("says so beside the empty state when every medication is private", async () => {
    api.listSupplements.mockResolvedValue([medication({ exclude_from_processing: true })]);
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Change a medication");
    const picker = await screen.findByRole("dialog", { name: "Which medication?" });
    expect(await within(picker).findByText("No medications for Robin Doe.")).toBeTruthy();
    expect(within(picker).getByText(PRIVATE_NOTE)).toBeTruthy();
    expect(within(picker).queryByRole("button", { name: /Metformin/ })).toBeNull();
  });

  it("says nothing about private medications when none was left out", async () => {
    api.listSupplements.mockResolvedValue([medication({})]);
    const user = userEvent.setup();
    const view = renderDrafts();
    await choose(user, "Change a medication");
    let picker = await screen.findByRole("dialog", { name: "Which medication?" });
    await within(picker).findByRole("button", { name: /Metformin/ });
    expect(within(picker).queryByText(PRIVATE_NOTE)).toBeNull();
    view.unmount();

    api.listSupplements.mockResolvedValue([]);
    renderDrafts();
    await choose(user, "Change a medication");
    picker = await screen.findByRole("dialog", { name: "Which medication?" });
    expect(await within(picker).findByText("No medications for Robin Doe.")).toBeTruthy();
    expect(within(picker).queryByText(PRIVATE_NOTE)).toBeNull();
  });

  it("changes a medication without offering Keep private", async () => {
    api.listSupplements.mockResolvedValue([medication({})]);
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Change a medication");
    const picker = await screen.findByRole("dialog", { name: "Which medication?" });
    await user.click(await within(picker).findByRole("button", { name: /Metformin/ }));
    const editor = await screen.findByRole("dialog", { name: "Edit medication" });
    expect(within(editor).getByLabelText("Name")).toBeTruthy();
    expect(within(editor).queryByRole("switch", { name: "Keep private" })).toBeNull();
  });
});

describe("RecordDrafts — an update for someone else", () => {
  const claimUpdate = (member_id: string | null): RecordDraft => ({
    key: "u",
    kind: "claim",
    op: "update",
    target: claim({ member_id }),
    changes: { status: "paid" },
  });

  it("says so on an update card once File to is someone the record isn't for, and drops nothing", () => {
    const view = renderDrafts({ initial: [claimUpdate("mem_child")] });
    expect(screen.queryByText(NOT_THEIRS)).toBeNull();

    view.rerenderDrafts({ memberId: "mem_partner" });
    const note = screen.getByText(NOT_THEIRS);
    expect(note.getAttribute("role")).toBe("alert");
    // The card's name carries the note, so it is heard with the card's own controls.
    expect(
      screen.getByRole("group", { name: `Insurance claim update City Hospital · Paid ${NOT_THEIRS}` }),
    ).toBeTruthy();

    view.rerenderDrafts({ memberId: "mem_child" });
    expect(screen.queryByText(NOT_THEIRS)).toBeNull();
    expect(screen.getByRole("group", { name: "Insurance claim update City Hospital · Paid" })).toBeTruthy();
    expect(changes).not.toHaveBeenCalled();
  });

  it("leaves a family-wide claim or expense alone, but not another person's medication", () => {
    renderDrafts({
      memberId: "mem_partner",
      initial: [
        claimUpdate(null),
        { key: "e", kind: "expense", op: "update", target: expense({ member_id: null }), changes: { paid_to: "Chemist" } },
        { key: "m", kind: "medication", op: "update", target: medication({}), changes: { dose: 1000 } },
        { key: "n", kind: "claim", op: "create", body: { status: "submitted" } },
      ],
    });
    expect(screen.getAllByText(NOT_THEIRS)).toHaveLength(1);
    const card = screen.getByRole("group", { name: /^Medication change/ });
    expect(within(card).getByText(NOT_THEIRS)).toBeTruthy();
  });
});

describe("RecordDrafts — while the filing is private", () => {
  it("shows the note, disables every control and keeps the drafts", () => {
    const initial: RecordDraft[] = [{ key: "c", kind: "claim", op: "create", body: { status: "submitted", provider: "City Hospital" } }];
    renderDrafts({ initial, private: true });
    expect(screen.getByText("Private items are filed as documents only.")).toBeTruthy();
    for (const control of [
      addButton(),
      screen.getByRole("button", { name: "Edit New insurance claim" }),
      screen.getByRole("button", { name: "Remove New insurance claim" }),
      screen.getByLabelText("Linked file"),
    ]) expect(control.matches(":disabled")).toBe(true);
    expect(screen.getByText("City Hospital · Submitted")).toBeTruthy();
    expect(changes).not.toHaveBeenCalled();
  });

  it("waits for a person before anything can be added", () => {
    renderDrafts({ memberId: "" });
    expect(addButton().matches(":disabled")).toBe(true);
  });

  // The filing can turn private under an open dialog only from a re-read (the item, or the
  // family's default): close it, as Android and iOS do, so nothing reopens once private is off.
  it("closes an open picker or editor when the filing turns private, and leaves it closed", async () => {
    api.listInsuranceClaims.mockResolvedValue(historyPageOf([claim({})]));
    const user = userEvent.setup();
    const view = renderDrafts();
    const heading = screen.getByRole("heading", { name: "Add to your records" });

    await choose(user, "Update an insurance claim");
    await screen.findByRole("dialog", { name: "Which claim?" });
    view.rerenderDrafts({ private: true });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // Its opener is disabled now: focus stays in the section.
    await waitFor(() => expect(document.activeElement).toBe(heading));
    view.rerenderDrafts({ private: false });
    expect(screen.queryByRole("dialog")).toBeNull();

    await choose(user, "New appointment");
    await screen.findByRole("dialog", { name: "Edit event" });
    view.rerenderDrafts({ private: true });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    view.rerenderDrafts({ private: false });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(changes).not.toHaveBeenCalled();
  });
});

describe("RecordDrafts — accessibility", () => {
  // jsdom has no layout: contrast can't be judged, and axe's label-in-name rule needs a canvas
  // for its icon-font check, so that one is asserted directly below.
  const audit = async (root: Element) => {
    let results!: axe.AxeResults;
    await act(async () => {
      results = await axe.run(root, {
        rules: { "color-contrast": { enabled: false }, "label-content-name-mismatch": { enabled: false } },
      });
    });
    return results.violations;
  };

  it("has no axe violations with a card of each kind", async () => {
    const initial: RecordDraft[] = [
      { key: "a", kind: "appointment", op: "create", body: { date: "2026-10-20", time: "09:30", title: "Dentist", location: null } },
      { key: "b", kind: "claim", op: "update", target: claim({}), changes: { status: "paid" } },
      { key: "c", kind: "medication", op: "update", target: medication({}), changes: { dose: 1000 } },
    ];
    const { container } = renderDrafts({ initial });
    expect(await audit(container)).toEqual([]);
    // WCAG 2.5.3: the menu button's name starts with the word it shows.
    expect(addButton().getAttribute("aria-label")?.startsWith(addButton().textContent!.trim())).toBe(true);
  });

  it("groups each card under its title and summary, so two Linked file selects are told apart", () => {
    renderDrafts({
      initial: [
        { key: "a", kind: "claim", op: "create", body: { status: "submitted", provider: "City Hospital" } },
        { key: "b", kind: "claim", op: "create", body: { status: "submitted", provider: "Family Dental" } },
      ],
    });
    const first = screen.getByRole("group", { name: "New insurance claim City Hospital · Submitted" });
    const second = screen.getByRole("group", { name: "New insurance claim Family Dental · Submitted" });
    expect(within(first).getByLabelText("Linked file")).not.toBe(within(second).getByLabelText("Linked file"));
  });

  it("has no axe violations in a picker", async () => {
    api.listInsuranceClaims.mockResolvedValue(historyPageOf([claim({}), claim({ id: "claim-2", member_id: null, provider: null })]));
    const user = userEvent.setup();
    renderDrafts();
    await choose(user, "Update an insurance claim");
    const picker = await screen.findByRole("dialog", { name: "Which claim?" });
    await within(picker).findByRole("button", { name: /City Hospital/ });
    expect(within(picker).getByRole("button", { name: /^Claim/ })).toBeTruthy();
    expect(await audit(document.body)).toEqual([]);
  });
});
