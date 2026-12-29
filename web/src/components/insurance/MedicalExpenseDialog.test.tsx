import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import axe from "axe-core";
import type React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Claim, Expense, Policy } from "@/lib/insurance";
import { setUserTimeZone } from "@/lib/utils";
import { MedicalExpenseDialog } from "./MedicalExpenseDialog";

// The Insurance page's expense editor, moved out of pages/InsurancePage.tsx so the Inbox can open
// it in draft mode.

const state = vi.hoisted(() => ({
  createMedicalExpense: vi.fn(),
  updateMedicalExpense: vi.fn(),
  listMembers: vi.fn(),
}));

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  api: state,
  sessionEpoch: () => 0,
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));

const policy: Policy = {
  id: "policy-1",
  insurer: "Aegis Health",
  member_id: null,
  renewal_date: null,
  created_at: "2026-01-01T00:00:00Z",
};

const claim: Claim = {
  id: "claim-1",
  member_id: "person-1",
  policy_id: "policy-1",
  service_date: "2026-09-01",
  status: "submitted",
  provider: "City Hospital",
  document_id: null,
  created_at: "2026-09-02T00:00:00Z",
};

const expense: Expense = {
  id: "expense-1",
  member_id: "person-1",
  policy_id: "policy-1",
  claim_id: "claim-1",
  expense_date: "2026-09-03",
  category: "prescription",
  reimbursable: true,
  amount: 12.5,
  currency: "USD",
  paid_to: "Pharmacy",
  reimbursed_amount: 5,
  notes: "Inhaler",
  description: null,
  document_id: "doc-2",
  created_at: "2026-09-03T00:00:00Z",
};

// A new expense as the dialog builds it before anything optional is typed.
const blankCreate = {
  policy_id: null,
  claim_id: null,
  category: "copay",
  reimbursable: false,
  currency: null,
  paid_to: null,
  reimbursed_amount: null,
  notes: null,
};

function renderDialog(props: Partial<React.ComponentProps<typeof MedicalExpenseDialog>>) {
  const queryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  const dialog = (next: typeof props) => (
    <QueryClientProvider client={queryClient}>
      <MedicalExpenseDialog familyId="family-1" policies={[policy]} claims={[claim]} {...next} />
    </QueryClientProvider>
  );
  const view = render(dialog(props));
  return { ...view, rerenderDialog: (next: typeof props) => view.rerender(dialog(next)) };
}

const field = (label: string) => screen.getByLabelText(label) as HTMLInputElement;
const type = (label: string, value: string) => fireEvent.change(field(label), { target: { value } });
const submitButton = (name: string) =>
  within(screen.getByRole("dialog")).getByRole("button", { name }) as HTMLButtonElement;

beforeEach(() => {
  toast.success.mockReset();
  toast.error.mockReset();
  state.createMedicalExpense.mockReset().mockResolvedValue({});
  state.updateMedicalExpense.mockReset().mockResolvedValue({});
  state.listMembers.mockReset().mockResolvedValue([
    { id: "person-1", display_name: "Robin", is_self: true },
  ]);
});

afterEach(() => {
  vi.useRealTimers();
  setUserTimeZone(null);
});

describe("MedicalExpenseDialog on the Insurance page", () => {
  // The Insurance page can open the editor before a policy or claim added elsewhere is in its lists.
  it("brings an untouched policy and claim back when the lists grow to hold them", async () => {
    const latePolicy = { ...policy, id: "policy-late", insurer: "Late Mutual" };
    const lateClaim = { ...claim, id: "claim-late", provider: "Late Clinic" };
    const props = {
      existing: { ...expense, policy_id: "policy-late", claim_id: "claim-late" },
      open: true,
      onOpenChange: () => {},
    };
    const { rerenderDialog } = renderDialog(props);
    expect(field("Policy").value).toBe("");
    expect(field("Claim").value).toBe("");
    type("Claim", "claim-1");
    rerenderDialog({ ...props, policies: [policy, latePolicy], claims: [claim, lateClaim] });
    expect(field("Policy").value).toBe("policy-late");
    expect(field("Claim").value).toBe("claim-1");
    fireEvent.click(submitButton("Save changes"));
    await waitFor(() => expect(state.updateMedicalExpense).toHaveBeenCalledTimes(1));
    expect(state.updateMedicalExpense.mock.calls[0][2]).toMatchObject({
      policy_id: "policy-late",
      claim_id: "claim-1",
    });
  });

  // The default date is TODAY in the account's time zone, as on Android and iOS. It used to be
  // the UTC date, so an expense logged on a New Zealand morning was dated the day before.
  it("dates a new expense today in the account's time zone and saves it through the API", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-10-16T12:00:00Z")); // 01:00 on 17 October in Auckland
    setUserTimeZone("Pacific/Auckland");
    renderDialog({});
    fireEvent.click(screen.getByRole("button", { name: "Add expense" }));
    expect(screen.getByRole("heading", { name: "Add an expense" })).toBeTruthy();
    expect(field("Date").value).toBe("2026-10-17");
    type("Amount", "30");
    fireEvent.click(submitButton("Add expense"));

    await waitFor(() => expect(state.createMedicalExpense).toHaveBeenCalledTimes(1));
    expect(state.createMedicalExpense).toHaveBeenCalledWith("family-1", {
      ...blankCreate,
      member_id: null,
      expense_date: "2026-10-17",
      amount: 30,
    }, expect.objectContaining({ idempotencyKey: expect.any(String) }));
  });

  it("dates a new expense today in the account's time zone when a host mounts it open", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-10-16T12:00:00Z")); // 01:00 on 17 October in Auckland
    setUserTimeZone("Pacific/Auckland");
    renderDialog({ hideTrigger: true, open: true, onOpenChange: () => {} });
    expect(field("Date").value).toBe("2026-10-17");
  });

  it("saves an edit through the API", async () => {
    renderDialog({ existing: expense, open: true, onOpenChange: () => {} });
    expect(screen.getByRole("heading", { name: "Edit expense" })).toBeTruthy();
    type("Amount", "15");
    fireEvent.click(submitButton("Save changes"));

    await waitFor(() => expect(state.updateMedicalExpense).toHaveBeenCalledTimes(1));
    expect(state.updateMedicalExpense).toHaveBeenCalledWith("family-1", "expense-1", {
      member_id: "person-1",
      policy_id: "policy-1",
      claim_id: "claim-1",
      expense_date: "2026-09-03",
      category: "prescription",
      reimbursable: true,
      amount: 15,
      currency: "USD",
      paid_to: "Pharmacy",
      reimbursed_amount: 5,
      notes: "Inhaler",
    });
  });
});

describe("MedicalExpenseDialog draft / collect mode (email in)", () => {
  it("collects a new expense on the draft's date, with no person field and no API call", () => {
    const onSubmitDraft = vi.fn();
    const onOpenChange = vi.fn();
    renderDialog({
      hideTrigger: true,
      open: true,
      onOpenChange,
      onSubmitDraft,
      draft: { expense_date: "2026-10-14" },
    });

    expect(screen.getByRole("heading", { name: "Add an expense" })).toBeTruthy();
    expect(screen.queryByLabelText("Covers")).toBeNull();
    expect(field("Date").value).toBe("2026-10-14");

    // The amount is required: nothing is extracted from the email, so Save waits for it.
    const save = submitButton("Add expense");
    expect(save.disabled).toBe(true);
    fireEvent.click(save);
    expect(onSubmitDraft).not.toHaveBeenCalled();

    type("Amount", "25.5");
    expect(save.disabled).toBe(false);
    fireEvent.click(save);

    expect(onSubmitDraft).toHaveBeenCalledTimes(1);
    expect(onSubmitDraft).toHaveBeenCalledWith({
      ...blankCreate,
      expense_date: "2026-10-14",
      amount: 25.5,
    });
    expect(onSubmitDraft.mock.calls[0][0]).not.toHaveProperty("member_id");
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(state.createMedicalExpense).not.toHaveBeenCalled();
    expect(state.listMembers).not.toHaveBeenCalled();
  });

  it("collects the update for an existing expense with no API call, then closes without a toast", () => {
    const onSubmitDraft = vi.fn();
    const onOpenChange = vi.fn();
    renderDialog({ existing: expense, open: true, onOpenChange, onSubmitDraft });

    expect(screen.getByRole("heading", { name: "Edit expense" })).toBeTruthy();
    expect(screen.queryByLabelText("Covers")).toBeNull();
    type("Paid to", "Chemist");
    fireEvent.click(submitButton("Save changes"));

    expect(onSubmitDraft).toHaveBeenCalledWith({
      policy_id: "policy-1",
      claim_id: "claim-1",
      expense_date: "2026-09-03",
      category: "prescription",
      reimbursable: true,
      amount: 12.5,
      currency: "USD",
      paid_to: "Chemist",
      reimbursed_amount: 5,
      notes: "Inhaler",
    });
    expect(onSubmitDraft.mock.calls[0][0]).not.toHaveProperty("member_id");
    expect(state.updateMedicalExpense).not.toHaveBeenCalled();
    expect(state.createMedicalExpense).not.toHaveBeenCalled();
    // The editor hands the change over and closes; nothing was saved, so nothing says "updated".
    expect(onOpenChange).toHaveBeenCalledTimes(1);
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("hands back exactly the fields it manages, each cleared one as an explicit blank", () => {
    const onSubmitDraft = vi.fn();
    renderDialog({ existing: { ...expense, description: "Kept" }, open: true, onOpenChange: () => {}, onSubmitDraft });
    for (const label of ["Paid to", "Currency", "Notes", "Reimbursed so far"]) type(label, "");
    fireEvent.change(screen.getByLabelText("Policy"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Claim"), { target: { value: "" } });
    fireEvent.click(submitButton("Save changes"));
    expect(onSubmitDraft.mock.calls[0][0]).toStrictEqual({
      policy_id: null,
      claim_id: null,
      expense_date: "2026-09-03",
      category: "prescription",
      reimbursable: true,
      amount: 12.5,
      currency: "",
      paid_to: "",
      reimbursed_amount: null,
      notes: "",
    });
  });

  // What the selects show is what is sent: a policy or claim its lists don't know (deleted since)
  // opens as none, so a save can't resend a dead id the person can't see.
  it("opens on no policy and no claim when its lists don't know the expense's", () => {
    const onSubmitDraft = vi.fn();
    const view = renderDialog({
      existing: { ...expense, policy_id: "policy-gone", claim_id: "claim-gone" },
      open: true,
      onOpenChange: () => {},
      onSubmitDraft,
    });
    expect((screen.getByLabelText("Policy") as HTMLSelectElement).value).toBe("");
    expect((screen.getByLabelText("Claim") as HTMLSelectElement).value).toBe("");
    fireEvent.click(submitButton("Save changes"));
    expect(onSubmitDraft.mock.calls[0][0]).toMatchObject({ policy_id: null, claim_id: null });
    view.unmount();

    // Ones it knows stay.
    renderDialog({ existing: expense, open: true, onOpenChange: () => {}, onSubmitDraft });
    expect((screen.getByLabelText("Policy") as HTMLSelectElement).value).toBe("policy-1");
    expect((screen.getByLabelText("Claim") as HTMLSelectElement).value).toBe("claim-1");
  });

  // The server requires an expense's date: Save waits for one, as it does for the amount.
  it("won't save an expense without its date", () => {
    const onSubmitDraft = vi.fn();
    renderDialog({ existing: expense, open: true, onOpenChange: () => {}, onSubmitDraft });
    expect(field("Date").required).toBe(true);
    type("Date", "");
    const save = submitButton("Save changes");
    expect(save.disabled).toBe(true);
    // Enter in a field submits the form without the button: that waits too.
    fireEvent.submit(save.closest("form")!);
    expect(onSubmitDraft).not.toHaveBeenCalled();
    type("Date", "2026-09-04");
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    expect(onSubmitDraft.mock.calls[0][0]).toMatchObject({ expense_date: "2026-09-04" });
  });

  it("keeps every draft-mode field labelled", async () => {
    renderDialog({ existing: expense, open: true, onOpenChange: () => {}, onSubmitDraft: vi.fn() });
    const { violations } = await axe.run(document.body, {
      rules: { "color-contrast": { enabled: false }, region: { enabled: false } },
    });
    expect(violations).toHaveLength(0);
  });

  it("reseeds from the next draft only when it is opened again", () => {
    const onSubmitDraft = vi.fn();
    const props = { hideTrigger: true, onOpenChange: () => {}, onSubmitDraft };
    const draft = { expense_date: "2026-10-14", amount: 20, paid_to: "Pharmacy" };
    const view = renderDialog({ ...props, draft, open: false });

    view.rerenderDialog({ ...props, draft, open: true });
    expect(field("Date").value).toBe("2026-10-14");
    expect(field("Amount").value).toBe("20");
    type("Paid to", "Unsaved edit");
    view.rerenderDialog({ ...props, draft: { ...draft }, open: true });
    expect(field("Paid to").value).toBe("Unsaved edit");

    view.rerenderDialog({ ...props, draft, open: false });
    view.rerenderDialog({ ...props, draft: { expense_date: "2026-10-02" }, open: true });
    expect(field("Date").value).toBe("2026-10-02");
    expect(field("Amount").value).toBe("");
    expect(field("Paid to").value).toBe("");
  });
});
