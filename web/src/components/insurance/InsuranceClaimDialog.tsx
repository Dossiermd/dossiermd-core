import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { DecimalInput } from "@/components/DecimalInput";
import { FormWriteError } from "@/components/FormWriteError";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { CLAIM_STATUSES, claimStatusLabel, type Claim, type Policy } from "@/lib/insurance";
import type { Schemas } from "@/lib/schema";
import { useFormWrite } from "@/lib/useFormWrite";
import { cn, formatDecimalInput, parseNumber } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { DialogShell, MemberSelect, num } from "./InsuranceDialogShell";

/** What the dialog sends: a create, or an update when it edits an `existing` claim. */
export type ClaimBody = Schemas["InsuranceClaimCreate"] | Schemas["InsuranceClaimUpdate"];

type ClaimSource = Partial<Schemas["InsuranceClaimCreate"]>;

/** The form's fields for a claim or a draft — or, for neither, a fresh create. A policy the list
 *  doesn't offer (deleted since) seeds as none: what the select shows is what is sent. */
function claimFields(src: ClaimSource | undefined, policies: readonly Policy[]) {
  return {
    policyId: policies.some((p) => p.id === src?.policy_id) ? (src?.policy_id ?? "") : "",
    memberId: src?.member_id ?? "",
    serviceDate: src?.service_date ?? "",
    status: src?.status ?? "submitted",
    provider: src?.provider ?? "",
    claimNumber: src?.claim_number ?? "",
    billed: src?.billed_amount != null ? formatDecimalInput(src.billed_amount) : "",
    allowed: src?.allowed_amount != null ? formatDecimalInput(src.allowed_amount) : "",
    insurerPaid: src?.insurer_paid != null ? formatDecimalInput(src.insurer_paid) : "",
    owes: src?.patient_owes != null ? formatDecimalInput(src.patient_owes) : "",
    currency: src?.currency ?? "",
    notes: src?.notes ?? "",
  };
}

/**
 * Add or edit an insurance claim — the Insurance page's editor, which the Inbox also opens in
 * draft mode to file a claim from a forwarded email. Twin of AddEventDialog's
 * draft API: `hideTrigger`, controlled `open`/`onOpenChange`, `draft`, `onSubmitDraft`.
 *
 * `draft` prefills a fresh form. `onSubmitDraft` is collect mode, for a create or an edit: the body
 * this dialog would have sent goes to the host instead of the API, without `member_id` — the host
 * owns the person, so "Covers" is hidden. Title and confirm label stay the same.
 */
export function InsuranceClaimDialog({
  familyId,
  policies,
  existing,
  draft,
  open: controlledOpen,
  onOpenChange,
  hideTrigger = false,
  onSubmitDraft,
}: {
  familyId: string;
  /** The Policy choices. A policy this list doesn't hold seeds as none, so a host edits a record
   *  (or a draft with a policy) only over the KNOWN list — `ListsWaitDialog` until it has loaded. */
  policies: Policy[];
  existing?: Claim;
  /** Prefill a fresh form. Ignored when editing `existing`. */
  draft?: ClaimSource;
  /** Controlled open — an edit instance, or a host such as the Inbox. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** Render no trigger: the host opens the dialog. */
  hideTrigger?: boolean;
  /** Collect mode: return the body instead of saving it. No person field, no API call. */
  onSubmitDraft?: (body: ClaimBody) => void;
}) {
  const collect = !!onSubmitDraft;
  const [internalOpen, setInternalOpen] = useState(false);
  const open = controlledOpen ?? internalOpen;
  const setOpen = (o: boolean) => {
    onOpenChange?.(o);
    if (controlledOpen === undefined) setInternalOpen(o);
  };
  const init = claimFields(existing ?? draft, policies);
  const [policyId, setPolicyId] = useState(init.policyId);
  const [memberId, setMemberId] = useState(init.memberId);
  const [serviceDate, setServiceDate] = useState(init.serviceDate);
  const [statusV, setStatusV] = useState(init.status);
  const [provider, setProvider] = useState(init.provider);
  const [claimNumber, setClaimNumber] = useState(init.claimNumber);
  const [billed, setBilled] = useState(init.billed);
  const [allowed, setAllowed] = useState(init.allowed);
  const [insurerPaid, setInsurerPaid] = useState(init.insurerPaid);
  const [owes, setOwes] = useState(init.owes);
  const [currency, setCurrency] = useState(init.currency);
  const [notes, setNotes] = useState(init.notes);
  const qc = useQueryClient();

  const seed = (src?: ClaimSource) => {
    const f = claimFields(src, policies);
    setPolicyId(f.policyId);
    setMemberId(f.memberId);
    setServiceDate(f.serviceDate);
    setStatusV(f.status);
    setProvider(f.provider);
    setClaimNumber(f.claimNumber);
    setBilled(f.billed);
    setAllowed(f.allowed);
    setInsurerPaid(f.insurerPaid);
    setOwes(f.owes);
    setCurrency(f.currency);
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
      service_date: serviceDate || null,
      status: statusV,
      provider: clear(provider),
      claim_number: clear(claimNumber),
      billed_amount: num(billed),
      allowed_amount: num(allowed),
      insurer_paid: num(insurerPaid),
      patient_owes: num(owes),
      currency: clear(currency),
      notes: clear(notes),
    };
  };

  const { user } = useAuth();
  const epoch = sessionEpoch();
  const errorId = useId();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const saved = () => {
    qc.invalidateQueries({ queryKey: ["insurance-claims", familyId] });
    toast.success(existing ? "Claim updated" : "Claim added");
    setOpen(false);
    if (!existing) seed(draft);
  };
  // An edit is an idempotent update; a create is a form write (frozen body + key, retry-safe).
  const save = useMutation({
    mutationFn: () => api.updateInsuranceClaim(familyId, existing!.id, { member_id: memberId || null, ...body() }),
    onSuccess: saved,
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not save this claim. Your details are still here."),
  });
  const write = useFormWrite<
    Parameters<typeof api.createInsuranceClaim>[1],
    Awaited<ReturnType<typeof api.createInsuranceClaim>>
  >({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: "", endpoint: "insurance-claims" },
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.createInsuranceClaim(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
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
            <Plus /> Add claim
          </Button>
        )
      }
      existing={!!existing}
      open={open}
      onOpenChange={(o) => (o ? setOpen(true) : close())}
      title={existing ? "Edit claim" : "Add a claim"}
      onSubmit={submit}
      valid={[billed, allowed, insurerPaid, owes].every((raw) => !raw.trim() || num(raw) != null)}
      pending={save.isPending || write.busy}
      locked={!existing && !collect && write.editsLocked}
      errorId={errorId}
      recovery={
        !existing && !collect ? (
          <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
        ) : null
      }
      submitLabel={existing ? "Save changes" : "Add claim"}
    >
      <div className="grid grid-cols-2 gap-3">
        <Field label="Provider" htmlFor="cl-prov" hint="Who billed.">
          <Input id="cl-prov" value={provider} onChange={(e) => setProvider(e.target.value)} placeholder="e.g. City Hospital" />
        </Field>
        <Field label="Status" htmlFor="cl-status">
          <Select id="cl-status" value={statusV} onChange={(e) => setStatusV(e.target.value)}>
            {CLAIM_STATUSES.map((s) => (
              <option key={s} value={s}>
                {claimStatusLabel(s)}
              </option>
            ))}
          </Select>
        </Field>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Policy" htmlFor="cl-policy">
          <Select id="cl-policy" value={policyId} onChange={(e) => setPolicyId(e.target.value)}>
            <option value="">—</option>
            {policies.map((p) => (
              <option key={p.id} value={p.id}>
                {p.insurer}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Service date" htmlFor="cl-date" hint="Optional.">
          <Input id="cl-date" type="date" value={serviceDate} onChange={(e) => setServiceDate(e.target.value)} />
        </Field>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <DecimalInput label="Billed" id="cl-billed" value={billed} onChange={(raw) => setBilled(raw)} error={billed.trim() && parseNumber(billed) == null ? "Enter a number." : undefined} />
        <DecimalInput label="Allowed" id="cl-allowed" value={allowed} onChange={(raw) => setAllowed(raw)} error={allowed.trim() && parseNumber(allowed) == null ? "Enter a number." : undefined} />
      </div>
      <div className="grid grid-cols-2 gap-3">
        <DecimalInput label="Insurer paid" id="cl-paid" value={insurerPaid} onChange={(raw) => setInsurerPaid(raw)} error={insurerPaid.trim() && parseNumber(insurerPaid) == null ? "Enter a number." : undefined} />
        <DecimalInput label="You owe" id="cl-owes" value={owes} onChange={(raw) => setOwes(raw)} error={owes.trim() && parseNumber(owes) == null ? "Enter a number." : undefined} />
      </div>
      <div className={cn("grid gap-3", collect ? "grid-cols-2" : "grid-cols-3")}>
        <Field label="Claim #" htmlFor="cl-num" hint="Optional.">
          <Input id="cl-num" value={claimNumber} onChange={(e) => setClaimNumber(e.target.value)} />
        </Field>
        <Field label="Currency" htmlFor="cl-cur" hint="e.g. USD">
          <Input id="cl-cur" value={currency} onChange={(e) => setCurrency(e.target.value)} placeholder="USD" />
        </Field>
        {!collect && <MemberSelect familyId={familyId} value={memberId} onChange={setMemberId} />}
      </div>
      <Field label="Notes" htmlFor="cl-notes" hint="Optional.">
        <Textarea id="cl-notes" value={notes} onChange={(e) => setNotes(e.target.value)} />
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
