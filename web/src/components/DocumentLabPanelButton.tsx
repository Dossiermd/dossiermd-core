import { useFeatureReadGate } from "@/lib/featureFlags";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useEffect, useMemo, useState } from "react";
import { AddLabPanelDialog } from "@/components/AddLabPanelDialog";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { isFileServable } from "@/lib/fileScan";
import { useUnitRole } from "@/lib/roles";
import type { DocumentMeta, LabPanel } from "@/lib/types";

/** Manual entry keeps the report attached, including when automatic suggestions are unavailable. */
export function DocumentLabPanelButton({ familyId, doc, onSaved, label = "Add lab results by hand" }: { familyId: string; doc: DocumentMeta; onSaved?: (panel: LabPanel) => void; label?: string }) {
  const { canEdit } = useUnitRole();
  const sourceReady = !doc.exclude_from_processing && isFileServable(doc.scan_status, doc.file_available);
  const gate = useFeatureReadGate(["documents", "labs"], `${familyId}|${doc.id}|${doc.member_id}|${sourceReady}|${canEdit}`);
  const canOpen = gate.allowed && sourceReady && canEdit;
  const [open, setOpen] = useState(false);
  useEffect(() => { setOpen(false); }, [doc.id, doc.member_id, sourceReady, canEdit, gate.allowed]);
  const seed = useMemo(() => ({
    panelType: "custom", collectedOn: doc.document_date, documentId: doc.id, results: [],
  }), [doc.id, doc.document_date]);
  const members = useFeatureQuery(["documents", "labs"], {
    queryKey: ["members", familyId], queryFn: () => api.listMembers(familyId), enabled: open && canOpen,
  });
  const catalog = useFeatureQuery(["documents", "labs"], {
    queryKey: ["lab-catalog", familyId], queryFn: ({ signal }) => api.getLabCatalog(familyId, signal), enabled: open && canOpen,
  });
  const member = members.data?.find((m) => m.id === doc.member_id);
  // An opening callback still belongs to the closed observer. Retry cached failures only
  // after the open render has installed its current query admission.
  useEffect(() => {
    if (!open) return;
    if (members.isError) void members.refetch().catch(() => {});
    if (catalog.isError) void catalog.refetch().catch(() => {});
    // Only opening the dialog retries; a newly failed request waits for the next click.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const failed = members.isError || catalog.isError || (members.isSuccess && !member);
  if (!sourceReady) return null;
  return (
    <WriteGate>
      <Button variant="outline" disabled={!canOpen} onClick={() => {
        try { gate.assertCurrent(); } catch { return; }
        if (!canOpen) return;
        if (!open) setOpen(true);
        else {
          if (members.isError) void members.refetch().catch(() => {});
          if (catalog.isError) void catalog.refetch().catch(() => {});
        }
      }}>
        {open && !failed && (!member || !catalog.data) && <Spinner className="size-4" />}
        {label}
      </Button>
      {open && failed && <p role="alert" className="text-sm text-destructive">Couldn't open lab entry. Try again.</p>}
      {/* Mounted only while open: a report's unconfirmed panel belongs to whichever dialog is open. */}
      {open && canOpen && member && catalog.data && (
        <AddLabPanelDialog
          familyId={familyId} member={member} catalog={catalog.data}
          seed={seed}
          open onOpenChange={setOpen}
          onSaved={onSaved}
        />
      )}
    </WriteGate>
  );
}
