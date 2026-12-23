import { Plus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { DecimalInput } from "@/components/DecimalInput";
import { RecordDialog, useRecordDialog } from "@/components/RecordDialog";
import { Button } from "@/components/ui/button";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api } from "@/lib/api";
import { CLAIM_STATUSES, claimStatusLabel, type Claim, type Policy } from "@/lib/insurance";
import type { Schemas } from "@/lib/schema";
import { cn, formatDecimalInput, parseNumber } from "@/lib/utils";
import { ENCRYPTED_NOTE, MemberSelect } from "./InsuranceDialogParts";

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
  open,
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
  const seed = (src?: ClaimSource) => claimFields(src, policies);
  const [f, setF] = useState(() => seed(existing ?? draft));
  const set = (patch: Partial<typeof f>) => setF((old) => ({ ...old, ...patch }));
  const dialog = useRecordDialog<Schemas["InsuranceClaimCreate"], Claim>({
    familyId,
    endpoint: "insurance-claims",
    editing: !!existing,
    open,
    onOpenChange,
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.createInsuranceClaim(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
    }),
    update: (body) => api.updateInsuranceClaim(familyId, existing!.id, body),
    reset: () => setF(seed(draft)),
    refresh: [["insurance-claims", familyId]],
    messages: {
      added: "Claim added",
      updated: "Claim updated",
      updateFailed: "Could not save this claim. Your details are still here.",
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
      service_date: f.serviceDate || null,
      status: f.status,
      provider: text(f.provider),
      claim_number: text(f.claimNumber),
      billed_amount: parseNumber(f.billed),
      allowed_amount: parseNumber(f.allowed),
      insurer_paid: parseNumber(f.insurerPaid),
      patient_owes: parseNumber(f.owes),
      currency: text(f.currency),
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
            <Plus /> Add claim
          </Button>
        )
      }
      title={existing ? "Edit claim" : "Add a claim"}
      description={ENCRYPTED_NOTE}
      valid={[f.billed, f.allowed, f.insurerPaid, f.owes].every((raw) => !raw.trim() || parseNumber(raw) != null)}
      submitLabel={existing ? "Save changes" : "Add claim"}
      onSubmit={submit}
    >
      <div className="grid grid-cols-2 gap-3">
        <Field label="Provider" htmlFor="cl-prov" hint="Who billed.">
          <Input id="cl-prov" value={f.provider} onChange={(e) => set({ provider: e.target.value })} placeholder="e.g. City Hospital" />
        </Field>
        <Field label="Status" htmlFor="cl-status">
          <Select id="cl-status" value={f.status} onChange={(e) => set({ status: e.target.value })}>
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
          <Select id="cl-policy" value={f.policyId} onChange={(e) => set({ policyId: e.target.value })}>
            <option value="">—</option>
            {policies.map((p) => (
              <option key={p.id} value={p.id}>
                {p.insurer}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Service date" htmlFor="cl-date" hint="Optional.">
          <Input id="cl-date" type="date" value={f.serviceDate} onChange={(e) => set({ serviceDate: e.target.value })} />
        </Field>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <DecimalInput label="Billed" id="cl-billed" value={f.billed} onChange={(billed) => set({ billed })} error={f.billed.trim() && parseNumber(f.billed) == null ? "Enter a number." : undefined} />
        <DecimalInput label="Allowed" id="cl-allowed" value={f.allowed} onChange={(allowed) => set({ allowed })} error={f.allowed.trim() && parseNumber(f.allowed) == null ? "Enter a number." : undefined} />
      </div>
      <div className="grid grid-cols-2 gap-3">
        <DecimalInput label="Insurer paid" id="cl-paid" value={f.insurerPaid} onChange={(insurerPaid) => set({ insurerPaid })} error={f.insurerPaid.trim() && parseNumber(f.insurerPaid) == null ? "Enter a number." : undefined} />
        <DecimalInput label="You owe" id="cl-owes" value={f.owes} onChange={(owes) => set({ owes })} error={f.owes.trim() && parseNumber(f.owes) == null ? "Enter a number." : undefined} />
      </div>
      <div className={cn("grid gap-3", collect ? "grid-cols-2" : "grid-cols-3")}>
        <Field label="Claim #" htmlFor="cl-num" hint="Optional.">
          <Input id="cl-num" value={f.claimNumber} onChange={(e) => set({ claimNumber: e.target.value })} />
        </Field>
        <Field label="Currency" htmlFor="cl-cur" hint="e.g. USD">
          <Input id="cl-cur" value={f.currency} onChange={(e) => set({ currency: e.target.value })} placeholder="USD" />
        </Field>
        {!collect && <MemberSelect familyId={familyId} value={f.memberId} onChange={(memberId) => set({ memberId })} />}
      </div>
      <Field label="Notes" htmlFor="cl-notes" hint="Optional.">
        <Textarea id="cl-notes" value={f.notes} onChange={(e) => set({ notes: e.target.value })} />
      </Field>
    </RecordDialog>
  );
}
