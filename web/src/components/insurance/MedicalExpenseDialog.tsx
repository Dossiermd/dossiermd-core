import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ReceiptText } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { DecimalInput } from "@/components/DecimalInput";
import { FormWriteError } from "@/components/FormWriteError";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { EXPENSE_CATEGORIES, expenseCategoryLabel, type Claim, type Expense, type Policy } from "@/lib/insurance";
import type { Schemas } from "@/lib/schema";
import { useFormWrite } from "@/lib/useFormWrite";
import { cn, formatDecimalInput, parseNumber, today as todayIso } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { DialogShell, MemberSelect, num } from "./InsuranceDialogShell";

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
  open: controlledOpen,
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
  const [internalOpen, setInternalOpen] = useState(false);
  const open = controlledOpen ?? internalOpen;
  const setOpen = (o: boolean) => {
    onOpenChange?.(o);
    if (controlledOpen === undefined) setInternalOpen(o);
  };
  // Today in the account's time zone, as on Android and iOS — never the UTC date.
  const init = expenseFields(existing ?? draft, todayIso(), { policies, claims });
  const [expenseDate, setExpenseDate] = useState(init.expenseDate);
  const [category, setCategory] = useState(init.category);
  const [amount, setAmount] = useState(init.amount);
  const [currency, setCurrency] = useState(init.currency);
  const [paidTo, setPaidTo] = useState(init.paidTo);
  const [reimbursable, setReimbursable] = useState(init.reimbursable);
  const [reimbursed, setReimbursed] = useState(init.reimbursed);
  const [policyId, setPolicyId] = useState(init.policyId);
  const [claimId, setClaimId] = useState(init.claimId);
  const [memberId, setMemberId] = useState(init.memberId);
  const [notes, setNotes] = useState(init.notes);
  const qc = useQueryClient();

  const seed = (src?: ExpenseSource) => {
    const f = expenseFields(src, todayIso(), { policies, claims });
    setExpenseDate(f.expenseDate);
    setCategory(f.category);
    setAmount(f.amount);
    setCurrency(f.currency);
    setPaidTo(f.paidTo);
    setReimbursable(f.reimbursable);
    setReimbursed(f.reimbursed);
    setPolicyId(f.policyId);
    setClaimId(f.claimId);
    setMemberId(f.memberId);
    setNotes(f.notes);
  };

  // A draft host can keep this mounted. Reseed only as it opens, so a new draft object on a host
  // re-render never overwrites an edit in progress (AddEventDialog's rule).
  const wasOpen = useRef(open);
  useEffect(() => {
    // An unresolved create keeps its fields (and its frozen attempt) when the form reopens.
    if (open && !wasOpen.current && !(!existing && !collect && write.snapshot)) seed(existing ?? draft);
    wasOpen.current = open;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, existing, draft]);

  const close = () => {
    // A save in flight, or a create left unresolved, is never dropped by a stray dismissal.
    if (save.isPending || write.busy) return;
    if (!existing && !collect && write.snapshot) {
      setConfirmLeave(true);
      return;
    }
    setOpen(false);
    // Create path only — the page remounts an edit instance per open, and it keeps its prefill.
    if (!existing) seed(draft);
  };

  // The body as the API takes it, less `member_id`: the page adds the chosen "Covers" person, a
  // draft host owns the person itself.
  const body = () => {
    const clear = (s: string) => s.trim() || (existing ? "" : null);
    return {
      policy_id: policyId || null,
      claim_id: claimId || null,
      expense_date: expenseDate,
      category,
      reimbursable,
      amount: num(amount)!,
      currency: clear(currency),
      paid_to: clear(paidTo),
      reimbursed_amount: reimbursable ? num(reimbursed) : null,
      notes: clear(notes),
    };
  };

  const { user } = useAuth();
  const epoch = sessionEpoch();
  const errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const saved = () => {
    qc.invalidateQueries({ queryKey: ["medical-expenses", familyId] });
    toast.success(existing ? "Expense updated" : "Expense added");
    setOpen(false);
    if (!existing) seed(draft);
  };
  // An edit is an idempotent update; a create is a form write (frozen body + key, retry-safe).
  const save = useMutation({
    mutationFn: () => api.updateMedicalExpense(familyId, existing!.id, { member_id: memberId || null, ...body() }),
    onSuccess: saved,
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not save this expense. Your details are still here."),
  });
  const write = useFormWrite<
    Parameters<typeof api.createMedicalExpense>[1],
    Awaited<ReturnType<typeof api.createMedicalExpense>>
  >({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: "", endpoint: "medical-expenses" },
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.createMedicalExpense(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
    }),
    failureMessage: (err) => (err instanceof ApiError && err.status === 422 ? "Check the details you entered." : null),
    onAcknowledged: saved,
  });

  const submit = () => {
    if (onSubmitDraft) {
      onSubmitDraft(body());
      close();
      return;
    }
    if (existing) {
      save.mutate();
      return;
    }
    const sent = { member_id: memberId || null, ...body() };
    if (write.phase === "failed" && !write.editsLocked) write.correct(sent);
    void write.submit(sent);
  };
  // The signed-in person, family or session changed under an unresolved create, or the local copy
  // of health data was cleared: the form never outlives that owner.
  const scope = [familyId, user?.id, epoch, ""].join(":");
  const previousScope = useRef(scope);
  useEffect(() => {
    if (previousScope.current === scope) return;
    previousScope.current = scope;
    seed(draft);
    setConfirmLeave(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope]);
  useEffect(() => {
    const clear = () => {
      seed(draft);
      setConfirmLeave(false);
    };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);


  return (
    <>
    <DialogShell
      trigger={
        hideTrigger ? undefined : (
          <Button>
            <ReceiptText /> Add expense
          </Button>
        )
      }
      existing={!!existing}
      open={open}
      onOpenChange={(o) => (o ? setOpen(true) : close())}
      title={existing ? "Edit expense" : "Add an expense"}
      onSubmit={submit}
      // The server requires an amount and a date; nothing is guessed for either.
      valid={
        num(amount) != null &&
        num(amount)! >= 0 &&
        expenseDate !== "" &&
        (!reimbursable || !reimbursed.trim() || num(reimbursed) != null)
      }
      pending={save.isPending || write.busy}
      locked={!existing && !collect && write.editsLocked}
      errorId={errorId}
      recovery={
        !existing && !collect ? (
          <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
        ) : null
      }
      submitLabel={existing ? "Save changes" : "Add expense"}
    >
      <div className="grid grid-cols-2 gap-3">
        <DecimalInput label="Amount" id="ex-amt" value={amount} onChange={(raw) => setAmount(raw)} error={amount.trim() && (num(amount) == null || num(amount)! < 0) ? "Enter an amount of zero or more." : undefined} />
        <Field label="Category" htmlFor="ex-cat">
          <Select id="ex-cat" value={category} onChange={(e) => setCategory(e.target.value)}>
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
          <Input id="ex-date" required type="date" value={expenseDate} onChange={(e) => setExpenseDate(e.target.value)} />
        </Field>
        <Field label="Paid to" htmlFor="ex-paid" hint="Optional.">
          <Input id="ex-paid" value={paidTo} onChange={(e) => setPaidTo(e.target.value)} placeholder="e.g. Pharmacy" />
        </Field>
        <Field label="Currency" htmlFor="ex-cur" hint="e.g. USD">
          <Input id="ex-cur" value={currency} onChange={(e) => setCurrency(e.target.value)} placeholder="USD" />
        </Field>
      </div>
      <label className="flex items-center justify-between gap-3 rounded-md border p-3 text-sm">
        <span>Claimable back (reimbursable)</span>
        <Switch checked={reimbursable} onCheckedChange={setReimbursable} />
      </label>
      {reimbursable && (
        <DecimalInput label="Reimbursed so far" id="ex-reimb" value={reimbursed} onChange={(raw) => setReimbursed(raw)} error={reimbursed.trim() && parseNumber(reimbursed) == null ? "Enter a number." : undefined} />
      )}
      <div className={cn("grid gap-3", collect ? "grid-cols-2" : "grid-cols-3")}>
        <Field label="Policy" htmlFor="ex-policy" hint="Optional.">
          <Select id="ex-policy" value={policyId} onChange={(e) => setPolicyId(e.target.value)}>
            <option value="">—</option>
            {policies.map((p) => (
              <option key={p.id} value={p.id}>
                {p.insurer}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Claim" htmlFor="ex-claim" hint="Optional.">
          <Select id="ex-claim" value={claimId} onChange={(e) => setClaimId(e.target.value)}>
            <option value="">—</option>
            {claims.map((c) => (
              <option key={c.id} value={c.id}>
                {c.provider || c.claim_number || "Claim"}
              </option>
            ))}
          </Select>
        </Field>
        {!collect && <MemberSelect familyId={familyId} value={memberId} onChange={setMemberId} />}
      </div>
      <Field label="Notes" htmlFor="ex-notes" hint="Optional.">
        <Textarea id="ex-notes" value={notes} onChange={(e) => setNotes(e.target.value)} />
      </Field>
    </DialogShell>
    <ConfirmDialog
      open={confirmLeave}
      onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      description="Your details stay here while this page is open. Check your saved history before starting a new entry."
      confirmLabel="Leave form"
      cancelLabel="Keep editing"
      onConfirm={() => {
        setConfirmLeave(false);
        setOpen(false);
      }}
    />
    </>
  );
}
