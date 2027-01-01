import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Pencil, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useUnit } from "@/providers/UnitProvider";
import { RecordDocumentLinks } from "@/components/RecordDocumentLinks";
import { WriteGate } from "@/components/WriteGate";
import { UnderstandRecordButton } from "@/components/record-explanations/UnderstandRecordButton";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { RecordForm } from "@/components/RecordForm";
import { api, ApiError, sessionIdentity } from "@/lib/api";
import { ALLERGY_SEVERITY, allergyPatternLabel, isAllergyRecord } from "@/lib/allergies";
import { hubPageName, hubPath } from "@/lib/hubEditor";
import { useMemberHubs } from "@/lib/useHubs";
import { useFeatureFlags } from "@/lib/featureFlags";
import { Link } from "react-router-dom";
import {
  codedTermLabel,
  recordDateGroup,
  recordDateRangeLabel,
  recordFormSavable,
  recordFormValue,
  recordStatus,
  recordUpdateBody,
  type RecordFormValue,
} from "@/lib/records";
import { onsetAgeLabel, ONSET_COPY, showsOnsetField, stripReservedOnsetKeys } from "@/lib/recordOnset";
import { intakeTimingLabel } from "@/lib/supplements";
import type { MedicalRecord } from "@/lib/types";
import { titleCase } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";

/** View / edit / delete one medical record. Controlled by `record` (null = closed). */
export function RecordDetailDialog(props: {
  familyId: string;
  record: MedicalRecord | null;
  onOpenChange: (open: boolean) => void;
}) {
  const { activeUnit } = useUnit();
  return <RecordDetailContent key={`${sessionIdentity()}/${activeUnit?.id}/${props.familyId}/${props.record?.member_id}/${props.record?.id}`} {...props} />;
}

function RecordDetailContent({
  familyId,
  record,
  onOpenChange,
}: {
  familyId: string;
  record: MedicalRecord | null;
  onOpenChange: (open: boolean) => void;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const heading = useRef<HTMLHeadingElement>(null);
  const hubFlag = useFeatureFlags();
  // The record's hub, from the server's matcher (the client catalog is retired).
  const memberHubs = useMemberHubs(familyId, record?.member_id ?? "");
  const recordHub = record ? (memberHubs.data ?? []).find((h) => h.record_id === record.id && !h.hidden) : undefined;

  const [editing, setEditing] = useState(false);
  const [confirmDel, setConfirmDel] = useState(false);

  // Editable state, (re)initialised whenever a record opens — from its resolved date fields.
  const [value, setValue] = useState<RecordFormValue | null>(null);

  useEffect(() => {
    if (!record) return;
    setEditing(false);
    setConfirmDel(false);
    setValue(recordFormValue(record));
  }, [record]);

  const isMed = (record?.record_type ?? "") === "medication";
  const allergy = !!record && isAllergyRecord(record);
  const severity = allergy ? ALLERGY_SEVERITY[record?.details?.severity ?? ""] : undefined;
  const resolved = !!record && recordStatus(record) === "Resolved";
  // The one word that matters first: whether it is over, or how bad it is. TWIN: Android and iOS `recordTag`.
  const status: { label: string; variant: "secondary" | "warning" | "destructive" } | null = resolved
    ? { label: "Resolved", variant: "secondary" }
    : record?.record_type === "condition"
      ? { label: "Ongoing", variant: "warning" }
      : severity ?? null;
  const since = record?.record_type === "condition" && !record.ended_on && recordDateGroup(record).kind !== "unknown";
  const details = Object.entries(stripReservedOnsetKeys(record?.details)).filter(([k]) => !(severity && !resolved && k === "severity"));
  const notesLabel = allergy ? "What to do" : "Notes";
  const coded = record && codedTermLabel(record.code_system, record.code, record.code_display);

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["records", familyId] });
    qc.invalidateQueries({ queryKey: ["family-history"] });
    // Editing/deleting a hereditary condition changes relatives' inherited-risk card.
    qc.invalidateQueries({ queryKey: ["hereditary-risk", familyId] });
    qc.invalidateQueries({ queryKey: ["record-explanation-source", familyId] });
    qc.invalidateQueries({ queryKey: ["record-explanations", familyId] });
  };

  const save = useMutation({
    // The full editor sends every date field explicitly and the coding the person decided.
    mutationFn: () => api.updateRecord(familyId, record!.id, recordUpdateBody(value!, record!)),
    onSuccess: () => {
      refresh();
      toast.success("Record updated");
      setEditing(false);
      onOpenChange(false);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not save."),
  });

  const del = useMutation({
    mutationFn: () => api.deleteRecord(familyId, record!.id),
    onSuccess: () => {
      refresh();
      toast.success("Record deleted");
      onOpenChange(false);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.message : "Could not delete."),
  });

  return (
    <Dialog
      open={!!record}
      onOpenChange={(o) => {
        if (!o) {
          setEditing(false);
          setConfirmDel(false);
        }
        onOpenChange(o);
      }}
    >
      <DialogContent>
        {record && (
          <>
            <DialogHeader>
              <DialogTitle ref={heading} tabIndex={-1} className="flex flex-wrap items-center gap-2">
                {editing ? "Edit record" : record.title}
                {!editing && status && <Badge variant={status.variant}>{status.label}</Badge>}
                {!editing && record.is_hereditary && <Badge variant="warning">Hereditary</Badge>}
                {!editing && record.exclude_from_processing && (
                  <Badge variant="outline">Private</Badge>
                )}
              </DialogTitle>
              <DialogDescription>
                {titleCase(record.record_type)}
              </DialogDescription>
            </DialogHeader>

            {!editing && (
              <UnderstandRecordButton
                familyId={familyId}
                source={{ kind: "record", id: record.id }}
                excluded={record.exclude_from_processing}
                fallbackFocusRef={heading}
              />
            )}

            {editing && value ? (
              <div className="mt-3 space-y-4">
                <RecordForm familyId={familyId} member={{ id: record.member_id }} value={value} onChange={setValue}
                  existing={record} allowedTypes={[record.record_type]} busy={save.isPending} idPrefix="rd" />
                <div className="flex justify-end gap-2">
                  <Button variant="ghost" onClick={() => { setEditing(false); setValue(recordFormValue(record)); }} disabled={save.isPending}>
                    Cancel
                  </Button>
                  <Button onClick={() => { if (!save.isPending) save.mutate(); }} disabled={save.isPending || !recordFormSavable(value, record)}>
                    {save.isPending && <Spinner className="size-4 text-primary-foreground" />} Save
                  </Button>
                </div>
              </div>
            ) : (
              <>
                <dl className="mt-2 space-y-2.5 text-sm">
                  <Row label={since ? "Since" : "When"}>
                    {recordDateRangeLabel(record)}
                    {!record.ended_on && isMed && recordDateGroup(record).kind !== "unknown" ? " (ongoing)" : ""}
                  </Row>
                  {/* The age at onset is the typed pair, shown once; the reserved detail
                      keys behind it are never printed as raw rows. */}
                  {showsOnsetField(record.record_type, record) && (
                    <Row label={ONSET_COPY.field}>{onsetAgeLabel(record)}</Row>
                  )}
                  {details.map(([k, v]) => (
                    <Row
                      key={k}
                      label={
                        k === "intake_timing" ? "Take with food" : k === "er_visit" ? "A&E / ER visit" : titleCase(k)
                      }
                    >
                      {k === "intake_timing" ? intakeTimingLabel(v) || v : k === "er_visit" ? (v === "true" ? "Yes" : "No") : allergy && k === "pattern" ? allergyPatternLabel(v) : v}
                    </Row>
                  ))}
                  {coded && <Row label="Code">{coded.replace(/^Coded as /, "")}</Row>}
                  {record.is_hereditary && (
                    <Row label="Inheritance">{titleCase(record.inheritance_pattern ?? "unknown")}</Row>
                  )}
                  {record.body ? (
                    <Row label={notesLabel}>
                      <span className="whitespace-pre-wrap">{record.body}</span>
                    </Row>
                  ) : (
                    <WriteGate>
                      <Row label={notesLabel}>
                        <button type="button" className="font-medium text-primary hover:underline" onClick={() => setEditing(true)}>
                          Add a note
                        </button>
                      </Row>
                    </WriteGate>
                  )}
                </dl>
                {hubFlag("condition_hubs") && recordHub && (
                  <Link
                    to={hubPath(recordHub.id)}
                    onClick={() => onOpenChange(false)}
                    className="mt-4 flex items-center gap-3 rounded-md border p-3 transition-colors hover:border-primary/40"
                  >
                    <span className="min-w-0 flex-1">
                      <span className="block text-sm font-semibold">{hubPageName(recordHub.title, record.title)}</span>
                      <span className="block text-xs text-muted-foreground">Everything tracked for this condition</span>
                    </span>
                    <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                  </Link>
                )}
                {/* Read for every role (outside the write gate); metadata only. */}
                <RecordDocumentLinks familyId={familyId} recordId={record.id} />
                <WriteGate block>
                  <div className="mt-4 flex justify-end gap-2">
                    <Button variant="ghost" onClick={() => setConfirmDel(true)} disabled={del.isPending}>
                      <Trash2 /> Delete
                    </Button>
                    <Button variant="outline" onClick={() => setEditing(true)}>
                      <Pencil /> Edit
                    </Button>
                  </div>
                </WriteGate>
              </>
            )}

            <ConfirmDialog
              open={confirmDel}
              onOpenChange={setConfirmDel}
              destructive
              title={`Delete “${record.title}”?`}
              description="This permanently removes this record. This can't be undone."
              confirmLabel="Delete"
              loading={del.isPending}
              onConfirm={() => del.mutate()}
            />
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex gap-3">
      <dt className="w-28 shrink-0 capitalize text-muted-foreground">{label}</dt>
      <dd className="min-w-0 flex-1 font-medium">{children}</dd>
    </div>
  );
}
