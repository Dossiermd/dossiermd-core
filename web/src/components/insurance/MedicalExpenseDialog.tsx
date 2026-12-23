import { ReceiptText } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { DecimalInput } from "@/components/DecimalInput";
import { RecordDialog, useRecordDialog } from "@/components/RecordDialog";
import { Button } from "@/components/ui/button";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { api } from "@/lib/api";
import { EXPENSE_CATEGORIES, expenseCategoryLabel, type Claim, type Expense, type Policy } from "@/lib/insurance";
import type { Schemas } from "@/lib/schema";
import { cn, formatDecimalInput, parseNumber, today as todayIso } from "@/lib/utils";
import { ENCRYPTED_NOTE, MemberSelect } from "./InsuranceDialogParts";

/** What the dialog sends: a create, or an update when it edits an `existing` expense. */
export type ExpenseBody = Schemas["MedicalExpenseCreate"] | Schemas["MedicalExpenseUpdate"];

type ExpenseSource = Partial<Schemas["MedicalExpenseCreate"]>;

/** The form's fields for an expense or a draft — or, for neither, a fresh create dated `today`. A
 *  policy or claim the lists don't offer (deleted since) seeds as none: what the select shows is
 *  what is sent. */
function expenseFields(
  src: ExpenseSource | undefined,
  today: string,
  options: { policies: readonly Policy[]; claims: readonly Claim[] },
) {
  const known = (id: string | null | undefined, list: readonly { id: string }[]) =>
    id && list.some((x) => x.id === id) ? id : "";
  return {
    expenseDate: src?.expense_date ?? today,
    category: src?.category ?? "copay",
    amount: src?.amount != null ? formatDecimalInput(src.amount) : "",
    currency: src?.currency ?? "",
    paidTo: src?.paid_to ?? "",
    reimbursable: src?.reimbursable ?? false,
    reimbursed: src?.reimbursed_amount != null ? formatDecimalInput(src.reimbursed_amount) : "",
    policyId: known(src?.policy_id, options.policies),
    claimId: known(src?.claim_id, options.claims),
    memberId: src?.member_id ?? "",
    notes: src?.notes ?? "",
  };
}

/**
 * Add or edit an out-of-pocket medical expense — the Insurance page's editor, which the Inbox also
 * opens in draft mode to file a bill or receipt from a forwarded email. Same draft API as
 * InsuranceClaimDialog and AddEventDialog.
 *
 * `draft` prefills a fresh form — the Inbox passes the email's date as `expense_date`, in the
 * account's time zone. `onSubmitDraft` is collect mode, for a create or an edit: the body goes to
 * the host instead of the API, without `member_id` ("Covers" is hidden). The amount and date stay required.
 */
export function MedicalExpenseDialog({
  familyId,
  policies,
  claims,
  existing,
  draft,
  open,
  onOpenChange,
  hideTrigger = false,
  onSubmitDraft,
}: {
  familyId: string;
  /** The Policy and Claim choices. A link these lists don't hold seeds as none, so a host edits a
   *  record (or a draft with a link) only over the KNOWN lists — `ListsWaitDialog` until they have
   *  loaded. */
  policies: Policy[];
  claims: Claim[];
  existing?: Expense;
  /** Prefill a fresh form. Ignored when editing `existing`. */
  draft?: ExpenseSource;
  /** Controlled open — an edit instance, or a host such as the Inbox. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** Render no trigger: the host opens the dialog. */
  hideTrigger?: boolean;
  /** Collect mode: return the body instead of saving it. No person field, no API call. */
  onSubmitDraft?: (body: ExpenseBody) => void;
}) {
  const collect = !!onSubmitDraft;
  // Today in the account's time zone, as on Android and iOS — never the UTC date.
  const seed = (src?: ExpenseSource) => expenseFields(src, todayIso(), { policies, claims });
  const [f, setF] = useState(() => seed(existing ?? draft));
  const set = (patch: Partial<typeof f>) => setF((old) => ({ ...old, ...patch }));
  const amount = parseNumber(f.amount);
  const dialog = useRecordDialog<Schemas["MedicalExpenseCreate"], Expense>({
    familyId,
    endpoint: "medical-expenses",
    editing: !!existing,
    open,
    onOpenChange,
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.createMedicalExpense(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
    }),
    update: (body) => api.updateMedicalExpense(familyId, existing!.id, body),
    reset: () => setF(seed(draft)),
    refresh: [["medical-expenses", familyId]],
    messages: {
      added: "Expense added",
      updated: "Expense updated",
      updateFailed: "Could not save this expense. Your details are still here.",
    },
  });

  // A draft host can keep this mounted. Reseed only as it opens, so a new draft object on a host
  // re-render never overwrites an edit in progress (AddEventDialog's rule).
  const wasOpen = useRef(dialog.open);
  useEffect(() => {
    // An unresolved create keeps its fields (and its frozen attempt) when the form reopens.
    if (dialog.open && !wasOpen.current && !dialog.write.snapshot) setF(seed(existing ?? draft));
    wasOpen.current = dialog.open;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dialog.open, existing, draft]);

  const body = () => {
    const text = (s: string) => s.trim() || (existing ? "" : null);
    return {
      policy_id: f.policyId || null,
      claim_id: f.claimId || null,
      expense_date: f.expenseDate,
      category: f.category,
      reimbursable: f.reimbursable,
      amount: amount!,
      currency: text(f.currency),
      paid_to: text(f.paidTo),
      reimbursed_amount: f.reimbursable ? parseNumber(f.reimbursed) : null,
      notes: text(f.notes),
    };
  };
  const submit = () => {
    if (onSubmitDraft) {
      // A draft host owns the person itself.
      onSubmitDraft(body());
      dialog.close();
    } else dialog.save({ member_id: f.memberId || null, ...body() });
  };

  return (
    <RecordDialog
      dialog={dialog}
      trigger={
        !hideTrigger && (
          <Button>
            <ReceiptText /> Add expense
          </Button>
        )
      }
      title={existing ? "Edit expense" : "Add an expense"}
      description={ENCRYPTED_NOTE}
      // The server requires an amount and a date; nothing is guessed for either.
      valid={
        amount != null &&
        amount >= 0 &&
        f.expenseDate !== "" &&
        (!f.reimbursable || !f.reimbursed.trim() || parseNumber(f.reimbursed) != null)
      }
      submitLabel={existing ? "Save changes" : "Add expense"}
      onSubmit={submit}
    >
      <div className="grid grid-cols-2 gap-3">
        <DecimalInput label="Amount" id="ex-amt" value={f.amount} onChange={(amount) => set({ amount })} error={f.amount.trim() && (parseNumber(f.amount) == null || parseNumber(f.amount)! < 0) ? "Enter an amount of zero or more." : undefined} />
        <Field label="Category" htmlFor="ex-cat">
          <Select id="ex-cat" value={f.category} onChange={(e) => set({ category: e.target.value })}>
            {EXPENSE_CATEGORIES.map((c) => (
              <option key={c} value={c}>
                {expenseCategoryLabel(c)}
              </option>
            ))}
          </Select>
        </Field>
      </div>
      <div className="grid grid-cols-3 gap-3">
        <Field label="Date" htmlFor="ex-date">
          <Input id="ex-date" required type="date" value={f.expenseDate} onChange={(e) => set({ expenseDate: e.target.value })} />
        </Field>
        <Field label="Paid to" htmlFor="ex-paid" hint="Optional.">
          <Input id="ex-paid" value={f.paidTo} onChange={(e) => set({ paidTo: e.target.value })} placeholder="e.g. Pharmacy" />
        </Field>
        <Field label="Currency" htmlFor="ex-cur" hint="e.g. USD">
          <Input id="ex-cur" value={f.currency} onChange={(e) => set({ currency: e.target.value })} placeholder="USD" />
        </Field>
      </div>
      <label className="flex items-center justify-between gap-3 rounded-md border p-3 text-sm">
        <span>Claimable back (reimbursable)</span>
        <Switch checked={f.reimbursable} onCheckedChange={(reimbursable) => set({ reimbursable })} />
      </label>
      {f.reimbursable && (
        <DecimalInput label="Reimbursed so far" id="ex-reimb" value={f.reimbursed} onChange={(reimbursed) => set({ reimbursed })} error={f.reimbursed.trim() && parseNumber(f.reimbursed) == null ? "Enter a number." : undefined} />
      )}
      <div className={cn("grid gap-3", collect ? "grid-cols-2" : "grid-cols-3")}>
        <Field label="Policy" htmlFor="ex-policy" hint="Optional.">
          <Select id="ex-policy" value={f.policyId} onChange={(e) => set({ policyId: e.target.value })}>
            <option value="">—</option>
            {policies.map((p) => (
              <option key={p.id} value={p.id}>
                {p.insurer}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Claim" htmlFor="ex-claim" hint="Optional.">
          <Select id="ex-claim" value={f.claimId} onChange={(e) => set({ claimId: e.target.value })}>
            <option value="">—</option>
            {claims.map((c) => (
              <option key={c.id} value={c.id}>
                {c.provider || c.claim_number || "Claim"}
              </option>
            ))}
          </Select>
        </Field>
        {!collect && <MemberSelect familyId={familyId} value={f.memberId} onChange={(memberId) => set({ memberId })} />}
      </div>
      <Field label="Notes" htmlFor="ex-notes" hint="Optional.">
        <Textarea id="ex-notes" value={f.notes} onChange={(e) => set({ notes: e.target.value })} />
      </Field>
    </RecordDialog>
  );
}
