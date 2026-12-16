import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Pencil, Tag, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";
import { useUnitRole } from "@/lib/roles";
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
import { hubPath } from "@/lib/hubEditor";
import { useMemberHubs } from "@/lib/useHubs";
import { useFeatureFlags } from "@/lib/featureFlags";
import { Link } from "react-router-dom";
import {
  codedTermLabel,
  recordDateGroup,
  recordDateRangeLabel,
  recordFormSavable,
  recordFormValue,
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
  const { canEdit } = useUnitRole();
  const { user } = useAuth();
  const heading = useRef<HTMLHeadingElement>(null);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const repairButton = useRef<HTMLButtonElement>(null);
  const [repairError, setRepairError] = useState<string | null>(null);
  const [needsReview, setNeedsReview] = useState(false);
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

  // Twin: native repository repairCatalogRecord — explicit, online, scoped to this saved record.
  const repair = useMutation({
    mutationFn: async () => {
      const epoch = sessionIdentity();
      const current = () => mounted.current && epoch === sessionIdentity();
      const originalRows = new Set(qc.getQueriesData<MedicalRecord[]>({ queryKey: ["records", familyId] })
        .flatMap(([, rows]) => rows ?? []));
      setRepairError(null);
      try {
        const updated = await api.repairCatalogRecord(familyId, record!.id);
        if (!current()) return;
        await Promise.all([
          ["records", familyId], ["family-history"], ["hereditary-risk", familyId],
          ["hubs", familyId], ["hub-data", familyId],
          ["record-explanation-source", familyId], ["record-explanations", familyId],
        ].map(queryKey => qc.invalidateQueries({ queryKey }, { throwOnError: true })));
        if (!current()) return;
        // A refresh may contain a newer edit; only replace unchanged cached snapshots.
        qc.setQueriesData<MedicalRecord[]>({ queryKey: ["records", familyId] }, rows =>
          rows?.map(row => originalRows.has(row) && row.id === updated.id && row.member_id === updated.member_id ? updated : row));
        void qc.invalidateQueries({ queryKey: ["records", familyId], refetchType: "none" });
        onOpenChange(false);
      } catch (error) {
        if (!current()) return;
        if (error instanceof ApiError && error.status === 409) setNeedsReview(true);
        setRepairError("Couldn't correct the code. Try again.");
      }
    },
  });
  useEffect(() => {
    if (repairError && !repair.isPending) repairButton.current?.focus();
  }, [repairError, repair.isPending]);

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
                {!editing && record.is_hereditary && <Badge variant="warning">Hereditary</Badge>}
                {!editing && record.exclude_from_processing && (
                  <Badge variant="outline">Private</Badge>
                )}
              </DialogTitle>
              <DialogDescription>
                {titleCase(record.record_type)}
                {record.code ? ` · ${record.code_system?.toUpperCase()} ${record.code}` : ""}
              </DialogDescription>
            </DialogHeader>

            {!editing && hubFlag("condition_hubs") && recordHub && (
              <Link
                to={hubPath(recordHub.id)}
                onClick={() => onOpenChange(false)}
                className="mt-2 inline-flex w-fit items-center rounded-md border bg-accent px-3 py-1.5 text-sm font-medium text-primary hover:opacity-90"
              >
                Open {recordHub.title} hub →
              </Link>
            )}


            {!editing && (
              <UnderstandRecordButton
                familyId={familyId}
                source={{ kind: "record", id: record.id }}
                excluded={record.exclude_from_processing}
                fallbackFocusRef={heading}
              />
            )}

            {(record.catalog_repair_status === "needs_review" || needsReview) && (
              <p className="mt-3 text-sm" role="status">This code may need review</p>
            )}
            {editing && record.catalog_repair_status === "available" && (
              <p className="mt-3 text-sm">Save or discard your changes before correcting the code.</p>
            )}
            {!editing && record.catalog_repair_status === "available" && (
              <WriteGate block>
                <div className="mt-3 space-y-2">
                  <Button ref={repairButton} variant="outline" disabled={repair.isPending || del.isPending || !canEdit || !!user?.is_demo}
                    onClick={() => { if (!repair.isPending && canEdit && !user?.is_demo) repair.mutate(); }}>
                    Correct catalogue code
                  </Button>
                  <p role="status" aria-label="Catalogue correction" aria-live="polite" aria-atomic="true" className="text-sm">
                    {repair.isPending ? "Correcting catalogue code…" : ""}
                  </p>
                  {repairError && <p role="alert" aria-atomic="true" className="text-sm text-destructive">{repairError}</p>}
                </div>
              </WriteGate>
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
                  <Row label="When">
                    {recordDateRangeLabel(record)}
                    {!record.ended_on && isMed && recordDateGroup(record).kind !== "unknown" ? " (ongoing)" : ""}
                  </Row>
                  {/* The age at onset is the typed pair, shown once; the reserved detail
                      keys behind it are never printed as raw rows. */}
                  {showsOnsetField(record.record_type, record) && (
                    <Row label={ONSET_COPY.field}>{onsetAgeLabel(record)}</Row>
                  )}
                  {Object.entries(stripReservedOnsetKeys(record.details)).map(([k, v]) => (
                    <Row
                      key={k}
                      label={
                        k === "intake_timing" ? "Take with food" : k === "er_visit" ? "A&E / ER visit" : titleCase(k)
                      }
                    >
                      {k === "intake_timing" ? intakeTimingLabel(v) || v : k === "er_visit" ? (v === "true" ? "Yes" : "No") : v}
                    </Row>
                  ))}
                  {record.is_hereditary && (
                    <Row label="Inheritance">{titleCase(record.inheritance_pattern ?? "unknown")}</Row>
                  )}
                  {record.body && (
                    <Row label="Notes">
                      <span className="whitespace-pre-wrap">{record.body}</span>
                    </Row>
                  )}
                </dl>
                {codedTermLabel(record.code_system, record.code, record.code_display) && (
                  <div className="mt-3 flex items-start gap-2 rounded-md bg-muted/50 px-3 py-2 text-xs text-muted-foreground">
                    <Tag className="mt-0.5 size-3.5 shrink-0" aria-hidden />
                    <span>{codedTermLabel(record.code_system, record.code, record.code_display)}</span>
                  </div>
                )}
                {/* Read for every role (outside the write gate); metadata only. */}
                <RecordDocumentLinks familyId={familyId} recordId={record.id} />
                <WriteGate block>
                  <div className="mt-4 flex justify-end gap-2">
                    <Button variant="ghost" onClick={() => setConfirmDel(true)} disabled={del.isPending || repair.isPending}>
                      <Trash2 /> Delete
                    </Button>
                    <Button variant="outline" onClick={() => setEditing(true)} disabled={repair.isPending}>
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
