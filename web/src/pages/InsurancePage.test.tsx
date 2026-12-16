import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, NetworkError } from "@/lib/api";
import type { Member } from "@/lib/types";
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u", is_demo: false, hidden_features: [] } }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f" } }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m" }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true }) }));
const member = { id: "m", display_name: "Maya", is_self: true, sex: "female", birth_year: 1990 } as Member;
const valid = [["6,2", 6.2], ["6.2", 6.2], [" 6,2 ", 6.2], [",5", .5], [".5", .5], ["6,", 6], ["6.", 6], ["1,234", 1.234]] as const;
const invalid = ["1,234,567", "1.234,5", "1,234.5", "1 234", "1\u00a0234", "1\u202f234", "1'234", "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２"];
function mount(node: React.ReactNode, data: [unknown[], unknown][] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
  qc.setQueryData(["members", "f"], [member]);
  // The insurance lists are collected histories.
  for (const [key, value] of data) qc.setQueryData(key, completeHistoryOf(value as unknown[]));
  // Keep the captured save separate from subsequent reads of this fictional fixture.
  vi.spyOn(qc, "invalidateQueries").mockResolvedValue();
  return render(<QueryClientProvider client={qc}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>);
}
function replace(label: string, raw: string) {
  const field = screen.getByLabelText(label, { exact: true });
  fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
  expect((field as HTMLInputElement).value).toBe(raw);
  return field;
}
function submit(label: string) { fireEvent.submit(screen.getByRole("button", { name: label }).closest("form")!); }
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-19T08:05:00Z")); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); });

import { InsurancePage } from "./InsurancePage";
import { completeHistoryOf } from "@/lib/historyPage";
const cases = [
// DECIMAL_FORM_CASE D22.deductible
// DECIMAL_FORM_CASE D22.oopMax
// DECIMAL_FORM_CASE D22.premium
  ["Policies", "policy", "Deductible", "deductible"], ["Policies", "policy", "Out-of-pocket max", "out_of_pocket_max"], ["Policies", "policy", "Premium", "premium"],
// DECIMAL_FORM_CASE D23.billed
// DECIMAL_FORM_CASE D23.allowed
// DECIMAL_FORM_CASE D23.insurerPaid
// DECIMAL_FORM_CASE D23.patientOwes
  ["Claims", "claim", "Billed", "billed_amount"], ["Claims", "claim", "Allowed", "allowed_amount"], ["Claims", "claim", "Insurer paid", "insurer_paid"], ["Claims", "claim", "You owe", "patient_owes"],
// DECIMAL_FORM_CASE D24.amount
// DECIMAL_FORM_CASE D24.reimbursed
  ["Expenses", "expense", "Amount", "amount"], ["Expenses", "expense", "Reimbursed so far", "reimbursed_amount"],
] as const;
it.each(cases)("%s %s %s commaAndDotReachTheRealSave / malformedNonblankBlocksTheRealSave", async (tab, kind, label, key) => {
  for (const edit of [false, true]) {
    const method = kind === "policy" ? (edit ? "updateInsurancePolicy" : "createInsurancePolicy") : kind === "claim" ? (edit ? "updateInsuranceClaim" : "createInsuranceClaim") : (edit ? "updateMedicalExpense" : "createMedicalExpense");
    const save = vi.spyOn(api, method).mockResolvedValue({} as never);
    for (const [raw, n] of [...valid, ["0", 0] as const, ...(key === "amount" ? [] : [["", null] as const])]) {
      mount(<InsurancePage />, [[["insurance", "f"], edit && kind === "policy" ? [{id:"p", insurer:"Synthetic insurer", active:true}] : []], [["insurance-claims", "f"], edit && kind === "claim" ? [{id:"c", status:"submitted", provider:"Synthetic provider"}] : []], [["medical-expenses", "f"], edit && kind === "expense" ? [{id:"e", expense_date:"2026-10-01", amount:1, category:"copay", reimbursable:true}] : []]]);
      fireEvent.mouseDown(screen.getByRole("tab", { name: tab }), {button: 0, ctrlKey:false});
      fireEvent.click(await screen.findByRole("button", { name: edit ? (kind === "policy" ? "Edit Synthetic insurer" : `Edit ${kind}`) : `Add ${kind}` }));
      if (kind === "policy") fireEvent.change(screen.getByLabelText("Insurer"), {target:{value:"Synthetic insurer"}});
      if (kind === "expense") {
        fireEvent.change(screen.getByLabelText("Amount", {exact:true}), {target:{value:"1"}});
        if (!edit) fireEvent.click(screen.getByRole("switch"));
      }
      const saveLabel = edit ? "Save changes" : `Add ${kind}`;
      for (const bad of raw === valid[0][0] ? invalid : []) { const field = replace(label, bad); submit(saveLabel); expect(field.getAttribute("aria-invalid")).toBe("true"); expect(save).not.toHaveBeenCalled(); }
      replace(label, raw); submit(saveLabel); await waitFor(() => expect(save).toHaveBeenCalledOnce());
      expect(save.mock.calls[0][edit ? 2 : 1]).toEqual(expect.objectContaining({[key]:n})); cleanup(); save.mockClear();
    }
    save.mockRestore();
  }
});

// TWIN: native CreateFormWriteRetryTests keep Add separate from Edit.
it.each(["claim", "expense", "policy"] as const)("retains an unresolved %s across insurance tabs", async kind => {
  const method = kind === "claim" ? "createInsuranceClaim" : kind === "expense" ? "createMedicalExpense" : "createInsurancePolicy";
  const tab = kind === "claim" ? "Claims" : kind === "expense" ? "Expenses" : "Policies";
  const write = vi.spyOn(api, method).mockRejectedValueOnce(new NetworkError()).mockResolvedValue({} as never);
  mount(<InsurancePage />, [[["insurance", "f"], []], [["insurance-claims", "f"], []], [["medical-expenses", "f"], []]]);
  fireEvent.mouseDown(screen.getByRole("tab", { name: tab }), { button: 0, ctrlKey: false });
  fireEvent.click(await screen.findByRole("button", { name: `Add ${kind}` }));
  const label = kind === "policy" ? "Insurer" : kind === "claim" ? "Provider" : "Amount";
  const value = kind === "expense" ? "12.34" : "Retained fictional detail";
  fireEvent.change(screen.getByLabelText(label, { exact: true }), { target: { value } });
  submit(`Add ${kind}`);
  await screen.findByRole("button", { name: "Retry" });
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  fireEvent.mouseDown(screen.getByRole("tab", { name: "Overview" }), { button: 0, ctrlKey: false });
  fireEvent.mouseDown(screen.getByRole("tab", { name: tab }), { button: 0, ctrlKey: false });
  fireEvent.click(await screen.findByRole("button", { name: `Add ${kind}` }));
  expect(screen.getByLabelText(label, { exact: true })).toHaveProperty("value", value);
  expect(screen.getByLabelText(label, { exact: true }).matches(":disabled")).toBe(true);
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  await waitFor(() => expect(write).toHaveBeenCalledTimes(2));
  expect(write.mock.calls[1]).toEqual(write.mock.calls[0]);
});
