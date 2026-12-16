import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Claim, Expense, Policy } from "@/lib/insurance";
import { InsurancePage } from "./InsurancePage";
import { historyPageOf, type HistoryPage } from "@/lib/historyPage";

// A claim or
// expense filed from a forwarded email keeps that file as its `document_id`, and its row links to
// it. Opening a file is a read, so a view-only member sees the link too.

const unit = vi.hoisted(() => ({ role: "owner" }));
const data = vi.hoisted(() => ({ claims: [] as unknown[], expenses: [] as unknown[] }));
const api = vi.hoisted(() => ({
  listMembers: vi.fn(),
  listInsurancePolicies: vi.fn(),
  listInsuranceClaims: vi.fn(),
  listMedicalExpenses: vi.fn(),
  updateInsuranceClaim: vi.fn(),
  updateMedicalExpense: vi.fn(),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", role: unit.role } }),
}));
vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  api,
  sessionEpoch: () => 0,
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
}));

const policy: Policy = {
  id: "policy-1",
  insurer: "Aegis Health",
  member_id: null,
  renewal_date: null,
  created_at: "2026-01-01T00:00:00Z",
};

/** A read the test answers when it chooses. */
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

const claim = (patch: Partial<Claim>): Claim => ({
  id: "c1",
  member_id: "m1",
  policy_id: null,
  service_date: "2026-09-01",
  status: "submitted",
  provider: "City Hospital",
  document_id: null,
  created_at: "2026-09-02T00:00:00Z",
  ...patch,
});

const expense = (patch: Partial<Expense>): Expense => ({
  id: "e1",
  member_id: "m1",
  policy_id: null,
  claim_id: null,
  expense_date: "2026-09-03",
  category: "prescription",
  reimbursable: false,
  amount: 12.5,
  currency: "USD",
  paid_to: "Pharmacy",
  document_id: null,
  created_at: "2026-09-03T00:00:00Z",
  ...patch,
});

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <InsurancePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

const attachedLinks = () => screen.queryAllByRole("link", { name: "Open attached file" });

beforeEach(() => {
  unit.role = "owner";
  data.claims = [
    claim({ id: "c1", provider: "City Hospital", document_id: "doc-1" }),
    claim({ id: "c2", provider: "Dental Care", document_id: null }),
  ];
  data.expenses = [
    expense({ id: "e1", paid_to: "Pharmacy", document_id: "doc-2" }),
    expense({ id: "e2", paid_to: "Optician", document_id: null }),
  ];
  api.listMembers.mockReset().mockResolvedValue([{ id: "m1", display_name: "Robin", user_id: "u1", is_self: true }]);
  api.listInsurancePolicies.mockReset().mockResolvedValue(historyPageOf([]));
  api.listInsuranceClaims.mockReset().mockImplementation(async () => historyPageOf(data.claims));
  api.listMedicalExpenses.mockReset().mockImplementation(async () => historyPageOf(data.expenses));
  api.updateInsuranceClaim.mockReset().mockResolvedValue({});
  api.updateMedicalExpense.mockReset().mockResolvedValue({});
});

describe("InsurancePage attached file", () => {
  it("links a claim to its attached file, and only the claim that has one", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Claims" }));
    await screen.findByText("Dental Care");

    const links = attachedLinks();
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute("href")).toBe("/documents/doc-1");
    expect(links[0].textContent?.trim()).toBe("Attached file");
    // The accessible name keeps the visible words (WCAG 2.5.3 label in name). axe's own rule for
    // it needs a layout engine, so it is asserted directly.
    expect(links[0].getAttribute("aria-label")?.toLowerCase()).toContain("attached file");
    const { violations } = await axe.run(document.body, {
      rules: { "color-contrast": { enabled: false }, region: { enabled: false } },
    });
    expect(violations).toHaveLength(0);
  });

  it("links an expense to its attached file, and only the expense that has one", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Expenses" }));
    await screen.findByText("Optician");

    const links = attachedLinks();
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute("href")).toBe("/documents/doc-2");
    expect(links[0].textContent?.trim()).toBe("Attached file");
  });

  it("shows no link when nothing is attached", async () => {
    const user = userEvent.setup();
    data.claims = [claim({ id: "c2", provider: "Dental Care", document_id: null })];
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Claims" }));
    await screen.findByText("Dental Care");
    expect(attachedLinks()).toHaveLength(0);
  });

  it("shows the attached file to a view-only member, who gets no edit controls", async () => {
    const user = userEvent.setup();
    unit.role = "viewer";
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Claims" }));
    await screen.findByText("Dental Care");
    expect(attachedLinks()).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Edit claim" })).toBeNull();

    await user.click(screen.getByRole("tab", { name: "Expenses" }));
    await screen.findByText("Optician");
    expect(attachedLinks()).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Edit expense" })).toBeNull();
  });
});

// The claim and expense editors seed a policy or claim their lists don't hold as none: what the
// select shows is what is sent. Each tab waits only for its own list, so an edit opened while the
// policies (or claims) were still loading, or had failed, used to open on an empty list — and a
// save that changed only the status unlinked the policy. The edit waits for its lists instead.
describe("InsurancePage edits wait for the lists a record links to", () => {
  const PATCH_BODY = 2;

  it("keeps a claim's policy when Edit is opened before the policies have loaded", async () => {
    const policies = deferred<HistoryPage<Policy>>();
    api.listInsurancePolicies.mockReturnValue(policies.promise);
    data.claims = [claim({ policy_id: "policy-1" })];
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Claims" }));
    await user.click(await screen.findByRole("button", { name: "Edit claim" }));
    await act(async () => policies.resolve(historyPageOf([policy])));

    await screen.findByRole("option", { name: "Aegis Health" });
    await user.selectOptions(screen.getByLabelText("Status"), "paid");
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(api.updateInsuranceClaim).toHaveBeenCalledTimes(1));
    expect(api.updateInsuranceClaim.mock.calls[0][PATCH_BODY]).toMatchObject({ status: "paid", policy_id: "policy-1" });
  });

  it("waits under the editor's title while the policies load, and Cancel sends nothing", async () => {
    api.listInsurancePolicies.mockReturnValue(new Promise(() => {}));
    data.claims = [claim({ policy_id: "policy-1" })];
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Claims" }));
    await user.click(await screen.findByRole("button", { name: "Edit claim" }));

    const wait = await screen.findByRole("dialog", { name: "Edit claim" });
    expect(within(wait).getByRole("status", { name: "Loading" })).toBeTruthy();
    // No editor fields, so nothing can be saved over a list that hasn't come.
    expect(within(wait).queryByLabelText("Status")).toBeNull();
    const { violations } = await axe.run(document.body, {
      rules: { "color-contrast": { enabled: false }, region: { enabled: false } },
    });
    expect(violations).toHaveLength(0);

    await user.click(within(wait).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.updateInsuranceClaim).not.toHaveBeenCalled();
  });

  it("says the policies didn't load instead of opening a claim's editor, and keeps its policy once Try again reads them", async () => {
    api.listInsurancePolicies.mockRejectedValueOnce(new Error("offline")).mockResolvedValue(historyPageOf([policy]));
    data.claims = [claim({ policy_id: "policy-1" })];
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Claims" }));
    await user.click(await screen.findByRole("button", { name: "Edit claim" }));

    const wait = await screen.findByRole("dialog", { name: "Edit claim" });
    expect(
      await within(wait).findByText(
        "We can't tell you about your insurance policies yet — this didn't load. Nothing has been lost.",
      ),
    ).toBeTruthy();
    expect(within(wait).queryByLabelText("Status")).toBeNull();
    await user.click(within(wait).getByRole("button", { name: "Try again" }));

    await screen.findByRole("option", { name: "Aegis Health" });
    const editor = screen.getByRole("dialog", { name: "Edit claim" });
    // The editor takes focus from the wait as it replaces it.
    await waitFor(() => expect(editor.contains(document.activeElement)).toBe(true));
    expect((within(editor).getByLabelText("Policy") as HTMLSelectElement).value).toBe("policy-1");
    await user.selectOptions(within(editor).getByLabelText("Status"), "paid");
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(api.updateInsuranceClaim).toHaveBeenCalledTimes(1));
    expect(api.updateInsuranceClaim.mock.calls[0][PATCH_BODY]).toMatchObject({ status: "paid", policy_id: "policy-1" });
  });

  it("never swaps an open claim editor out when a later re-read of the policies fails", async () => {
    api.listInsurancePolicies.mockResolvedValueOnce(historyPageOf([policy])).mockRejectedValue(new Error("offline"));
    data.claims = [claim({ policy_id: "policy-1" })];
    const user = userEvent.setup();
    const client = renderPage();
    await user.click(screen.getByRole("tab", { name: "Claims" }));
    await user.click(await screen.findByRole("button", { name: "Edit claim" }));
    const editor = await screen.findByRole("dialog", { name: "Edit claim" });
    await within(editor).findByRole("option", { name: "Aegis Health" });
    await user.type(within(editor).getByLabelText("Notes"), "Physio");

    await act(() => client.invalidateQueries({ queryKey: ["insurance", "f1"] }));
    await waitFor(() => expect(client.getQueryState(["insurance", "f1"])?.status).toBe("error"));
    // The same editor, the typing and the last known policies all stay.
    expect(screen.getByRole("dialog", { name: "Edit claim" })).toBe(editor);
    expect((within(editor).getByLabelText("Notes") as HTMLTextAreaElement).value).toBe("Physio");
    expect((within(editor).getByLabelText("Policy") as HTMLSelectElement).value).toBe("policy-1");
  });

  it("keeps an expense's policy and claim when Edit is opened before the policies have loaded", async () => {
    const policies = deferred<HistoryPage<Policy>>();
    api.listInsurancePolicies.mockReturnValue(policies.promise);
    data.claims = [claim({ id: "c1", provider: "City Hospital" })];
    data.expenses = [expense({ policy_id: "policy-1", claim_id: "c1" })];
    const user = userEvent.setup();
    renderPage();
    // The claims are on screen already: knowing them alone is not enough to open the editor.
    await user.click(screen.getByRole("tab", { name: "Claims" }));
    await screen.findByText("City Hospital");
    await user.click(screen.getByRole("tab", { name: "Expenses" }));
    await user.click(await screen.findByRole("button", { name: "Edit expense" }));
    await act(async () => policies.resolve(historyPageOf([policy])));

    await screen.findByRole("option", { name: "Aegis Health" });
    await screen.findByRole("option", { name: "City Hospital" });
    await user.selectOptions(screen.getByLabelText("Category"), "copay");
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(api.updateMedicalExpense).toHaveBeenCalledTimes(1));
    expect(api.updateMedicalExpense.mock.calls[0][PATCH_BODY]).toMatchObject({
      category: "copay",
      policy_id: "policy-1",
      claim_id: "c1",
    });
  });

  it("says the claims didn't load instead of opening an expense's editor, and keeps its links once Try again reads them", async () => {
    api.listInsurancePolicies.mockResolvedValue(historyPageOf([policy]));
    data.claims = [claim({ id: "c1", provider: "City Hospital" })];
    api.listInsuranceClaims.mockRejectedValueOnce(new Error("offline"));
    data.expenses = [expense({ policy_id: "policy-1", claim_id: "c1" })];
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("tab", { name: "Expenses" }));
    await user.click(await screen.findByRole("button", { name: "Edit expense" }));

    const wait = await screen.findByRole("dialog", { name: "Edit expense" });
    expect(
      await within(wait).findByText(
        "We can't tell you about your insurance policies and claims yet — this didn't load. Nothing has been lost.",
      ),
    ).toBeTruthy();
    expect(within(wait).queryByLabelText("Amount")).toBeNull();
    await user.click(within(wait).getByRole("button", { name: "Try again" }));

    await screen.findByRole("option", { name: "City Hospital" });
    const editor = screen.getByRole("dialog", { name: "Edit expense" });
    expect((within(editor).getByLabelText("Policy") as HTMLSelectElement).value).toBe("policy-1");
    expect((within(editor).getByLabelText("Claim") as HTMLSelectElement).value).toBe("c1");
    await user.selectOptions(within(editor).getByLabelText("Category"), "copay");
    await user.click(within(editor).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(api.updateMedicalExpense).toHaveBeenCalledTimes(1));
    expect(api.updateMedicalExpense.mock.calls[0][PATCH_BODY]).toMatchObject({
      category: "copay",
      policy_id: "policy-1",
      claim_id: "c1",
    });
  });
});
