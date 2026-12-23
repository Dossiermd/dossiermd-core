import { recordEndDate } from "./recordEndDate";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FilePlus } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { PhoneShortLabel } from "@/components/PhoneShortLabel";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { RecordForm } from "@/components/RecordForm";
import { Spinner } from "@/components/ui/feedback";
import { api, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import { CLINICAL_TEXT_MESSAGE, clinicalTextFieldErrors, clinicalTextTooLarge } from "@/lib/clinicalText";
import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { RecordDetailDialog } from "@/components/RecordDetailDialog";
import {
  activeConditionMatch,
  CONDITION_EXISTS_MESSAGE,
  conditionExistsCopy,
  conditionExistsRecordId,
} from "@/lib/conditionIdentity";
import { useAuth } from "@/providers/AuthProvider";
import { emptyRecordFormValue, recordCreateBody, recordFormSavable, type RecordFormValue } from "@/lib/records";
import type { MedicalRecord, Member, RecordType } from "@/lib/types";

// The generic "Add record" picker only offers types that have NO richer dedicated tool.
// Allergies/intolerances live on the Allergies page, medications on the Medications page,
// and lab results in Labs — each is added there (this keeps one concept = one home).
const GENERIC_RECORD_TYPES: RecordType[] = [
  "condition",
  "procedure",
  "visit",
  "incident",
  "immunization",
  "note",
];

export function AddRecordDialog({
  familyId,
  member,
  defaultType = "condition",
  defaultTitle,
  allowedTypes = GENERIC_RECORD_TYPES,
  trigger,
  onCreated,
  open: controlledOpen,
  onOpenChange,
  hideTrigger = false,
  title: dialogTitle,
  defaultHereditary = false,
  failureNote,
}: {
  familyId: string;
  member: Member;
  defaultType?: RecordType;
  // Seed the title when the dialog opens — e.g. enabling a condition hub from the gallery
  // pre-fills the matching condition so it's genuinely one tap. Still fully editable.
  defaultTitle?: string;
  // Which types the dropdown offers. Dedicated pages pass their own (e.g. the Allergies
  // page passes ["allergy","intolerance"]); a single entry hides the selector entirely.
  allowedTypes?: RecordType[];
  /** Replaces the default "Add record" button (e.g. a first-run setup CTA). */
  trigger?: ReactNode;
  /** Fired after a record is created (with the new record) — e.g. to navigate to its hub. */
  onCreated?: (record: MedicalRecord) => void;
  /** Controlled open + no trigger — a host flow (family-history capture) owns the open state. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  hideTrigger?: boolean;
  title?: string;
  /** Seed "Relevant to blood relatives" on and show that section open — ONLY the family-history
   *  capture does this; every other entry starts it off. Privacy is unaffected. */
  defaultHereditary?: boolean;
  /** Shown above the write error while this save failed, e.g. that an earlier step DID save. */
  failureNote?: string;
}) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const [open, setInternalOpen] = useState(controlledOpen ?? false);
  const setOpen = (next: boolean) => { setInternalOpen(next); onOpenChange?.(next); };
  // New records start with an unknown date — never today.
  const fresh = () => ({ ...emptyRecordFormValue(defaultType, defaultTitle ?? ""), hereditary: defaultHereditary });
  const [value, setValue] = useState<RecordFormValue>(fresh);
  const { type, title } = value;
  // 16 KiB of UTF-8 per free-text field, checked before anything is sent.
  const [textErrors, setTextErrors] = useState<{ title?: string; body?: string; details?: string }>({});

  const usage = useQuery({
    queryKey: ["usage", familyId],
    queryFn: () => api.unitUsage(familyId),
    enabled: !!familyId,
  });
  // Show "Keep private" on when the unit's default is private. Off is never filled in: left unset, the
  // server applies the default as it is when the record is saved, so an out-of-date answer can't
  // make the record shared.
  useEffect(() => {
    if (open && !write.snapshot) setValue(v => v.priv === undefined && usage.data?.default_private ? { ...v, priv: true } : v);
  }, [open, usage.data?.default_private]);
  // Each fresh open starts on the caller's default type (e.g. "allergy" on the Allergies page)
  // and, when the caller seeded one, its title (e.g. enabling a hub from the gallery).
  useEffect(() => {
    if (open && !write.snapshot) {
      setValue(v => ({ ...v, type: defaultType, title: defaultTitle || v.title, concept: defaultType === v.type ? v.concept : null }));
    }
  }, [open, defaultType, defaultTitle]);
  // The coded condition/allergy picker is shared with the setup wizard's record step.
  const held = useQuery({
    queryKey: ["records", familyId, member.id, "conditions-held"],
    queryFn: ({ signal }) => api.listRecords(familyId, { member_id: member.id, record_type: "condition" }, signal),
    enabled: open && type === "condition" && !!familyId,
  });
  // One condition, once, per person: mark what they already hold (the server refuses a repeat
  // with 409 `condition_exists`). TWIN: Android/iOS WriteDialogs.
  const heldRows = held.data ?? [];
  const isHeld = (label: string, code: string, taxonomy: string) => type === "condition" &&
    !!activeConditionMatch(heldRows, label, code ? taxonomy : null, code, recordEndDate(type, value.ended_on));
  const existing = type === "condition"
    ? activeConditionMatch(heldRows, title, value.concept?.code_system ?? null, value.concept?.code ?? null, recordEndDate(type, value.ended_on))
    : undefined;
  const [viewExisting, setViewExisting] = useState(false);

  const buildBody = () => recordCreateBody(value, member.id);
  const write = useFormWrite<Parameters<typeof api.createRecord>[1], MedicalRecord>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: member.id, endpoint: "records" },
    failureMessage: (error) => conditionExistsRecordId(error) ? CONDITION_EXISTS_MESSAGE : null,
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createRecord(
      snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key },
    ) }),
    onAcknowledged: (ack, snapshot) => {
      if (ack.outcome !== "confirmed") return;
      const record = ack.result;
      qc.invalidateQueries({ queryKey: ["records", familyId] });
      qc.invalidateQueries({ queryKey: ["family-history"] });
      // A hereditary condition feeds blood relatives' inherited-risk card (a sibling key).
      qc.invalidateQueries({ queryKey: ["hereditary-risk", familyId] });
      toast.success(
        snapshot.body.is_hereditary && !record.exclude_from_processing
          ? "Saved. Hereditary info may be shared with linked relatives."
          : "Record saved",
      );
      onCreated?.(record);
      setOpen(false);
      reset();
    },
  });
  const reset = () => { setTextErrors({}); setValue(fresh()); };
  const ownerScope = [familyId, user?.id, epoch, member.id].join(":");
  const previousScope = useRef(ownerScope);
  useEffect(() => {
    if (previousScope.current === ownerScope) return;
    previousScope.current = ownerScope;
    reset();
    setConfirmLeave(false);
    setReviewed(false);
    // Session/subject teardown clears editor fields as well as the canonical attempt.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [familyId, user?.id, epoch, member.id]);
  useEffect(() => {
    const clear = () => { reset(); setConfirmLeave(false); setReviewed(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);
  const requestOpen = (next: boolean) => {
    if (!next && write.snapshot) { setConfirmLeave(true); return; }
    setOpen(next);
    if (!next) { write.clear(); reset(); setReviewed(false); }
  };
  useEffect(() => {
    if (controlledOpen !== undefined && controlledOpen !== open) requestOpen(controlledOpen);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [controlledOpen]);

  return (
    <>
    <Dialog open={open} onOpenChange={requestOpen}>
      {!hideTrigger && (
        <DialogTrigger asChild>
          {trigger ?? (
            <Button variant="outline" size="sm">
              <FilePlus /> <PhoneShortLabel short="Add" rest="record" />
            </Button>
          )}
        </DialogTrigger>
      )}
      <DialogContent>
        <form aria-describedby={write.error ? "record-write-error" : undefined}
          onSubmit={(e) => {
            e.preventDefault();
            if (write.editsLocked) return;
            const body = buildBody();
            const errors = {
              ...clinicalTextFieldErrors(body as Record<string, unknown>, ["title", "body"] as const),
              ...(Object.values(body.details ?? {}).some((v) => typeof v === "string" && clinicalTextTooLarge(v))
                ? { details: CLINICAL_TEXT_MESSAGE } : {}),
            };
            setTextErrors(errors);
            if (Object.keys(errors).length > 0) return;
            write.correct(body);
            void write.submit(body);
          }}
        >
          <DialogHeader>
            <DialogTitle>{dialogTitle ?? `Add a record for ${member.display_name}`}</DialogTitle>
            <DialogDescription>The details are encrypted before they’re stored.</DialogDescription>
          </DialogHeader>
          <div className="mt-4 space-y-4">
            <RecordForm familyId={familyId} member={member} value={value} onChange={setValue}
              allowedTypes={allowedTypes} busy={write.editsLocked} autoFocus isHeld={isHeld}
              hereditaryOpen={defaultHereditary}
              error={Object.keys(textErrors).length > 0 && (
                <p role="alert" className="text-xs text-destructive">{CLINICAL_TEXT_MESSAGE}</p>
              )}
              afterTitle={existing && (
                <div className="-mt-2 flex flex-wrap items-center gap-2 text-sm">
                  <p role="status" aria-label="Already added">{conditionExistsCopy(member.display_name)}</p>
                  <Button type="button" variant="outline" size="sm" onClick={() => setViewExisting(true)}>
                    View it
                  </Button>
                </div>
              )} />
            {failureNote && write.error && <p role="status" className="text-sm font-medium">{failureNote}</p>}
            <FormWriteError id="record-write-error" write={write} onRetry={write.retry} />
            {write.snapshot && !write.canRetry && !write.busy && <>
              <Button type="button" variant="outline" onClick={() => setReviewed(true)}>I've checked saved history</Button>
              {reviewed && <>
                <p>Starting a new entry could create a duplicate if the earlier save completed.</p>
                <Button type="button" onClick={() => { write.startNewAfterReview(); reset(); setReviewed(false); }}>Start a new entry</Button>
              </>}
            </>}
            <Button type="submit" className="w-full" disabled={write.editsLocked || !!existing || !recordFormSavable(value)}>
              {write.busy && <Spinner decorative className="size-4 text-primary-foreground" />}
              {write.busy ? "Saving…" : "Save record"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
    <RecordDetailDialog familyId={familyId} record={viewExisting ? existing ?? null : null}
      onOpenChange={(o) => { if (!o) setViewExisting(false); }} />
    <ConfirmDialog open={confirmLeave} onOpenChange={setConfirmLeave}
      title="This save hasn't been confirmed. Leave this form?"
      confirmLabel="Leave" cancelLabel="Keep editing"
      onConfirm={() => { setConfirmLeave(false); setOpen(false); }} />
    </>
  );
}
