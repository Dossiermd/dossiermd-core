import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFileSaveOwner } from "@/lib/useFileSaveOwner";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CheckCircle2, Download, Microscope, Sparkles, Trash2 } from "lucide-react";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";
import { RenameDocumentDialog } from "@/components/DocumentRowRenameDialog";
import { CornerstoneViewer } from "@/components/CornerstoneViewer";
import { DocumentPreview } from "@/components/DocumentViewer";
import { documentExtractionNote } from "@/components/DocumentExtractionNote";
import { DocumentLabPanelButton } from "@/components/DocumentLabPanelButton";
import { DocumentLabPanels, useDocumentLabPanels } from "@/components/DocumentLabPanels";
import { MetadataDocumentReview } from "@/components/DocumentReviewSection";
import { isReviewable } from "@/lib/documentReview";
import { UnderstandRecordButton } from "@/components/record-explanations/UnderstandRecordButton";
import { LinkRecordDialog } from "@/components/LinkRecordDialog";
import { LinkedRecordChips } from "@/components/LinkedRecordChips";
import { linkedRecordOptions } from "@/lib/documentLinks";
import { RecordDetailDialog } from "@/components/RecordDetailDialog";
import { PollReadError } from "@/components/PollReadError";
import { FileScanBadge, ScanPendingDescription } from "@/components/FileScanBadge";
import { ShareLinkDialog } from "@/components/ShareLinkDialog";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { LoadingScreen } from "@/components/ui/feedback";
import { SectionCard } from "@/components/ui/section";
import { WriteGate } from "@/components/WriteGate";
import { Input } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api";
import { isFileServable, scanRefetchInterval } from "@/lib/fileScan";
import * as pendingUploads from "@/lib/pendingUploads";
import { useFeatureFlags } from "@/lib/featureFlags";
import {
  documentReviewPath,
  documentTypeLabel,
  formatBytes,
  PARSE_STATUS_LABELS,
} from "@/lib/documents";
import type { DocumentMeta, MedicalRecord } from "@/lib/types";
import { cn, downloadSafeFile, formatDate, today } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

function isDicom(doc: DocumentMeta): boolean {
  return doc.content_type.includes("dicom") || /\.dcm$/i.test(doc.filename);
}

/** A small pill chip for the metadata card. */
function Chip({ tone = "muted", children }: { tone?: "teal" | "muted"; children: ReactNode }) {
  return (
    <span
      className={cn(
        "rounded-full px-2.5 py-1 text-[11px] font-semibold",
        tone === "teal" ? "bg-accent text-primary" : "bg-muted text-muted-foreground",
      )}
    >
      {children}
    </span>
  );
}

/** A label/value row in the metadata card (hairline-divided). */
function MetaRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3 py-1.5 text-[12.5px] font-medium">
      <span className="shrink-0 text-muted-foreground">{label}</span>
      <span className="min-w-0 text-right">{children}</span>
    </div>
  );
}

/** Dedicated full page for a single document — its preview, metadata, linked records,
 *  and all the actions (download / share link / link-to-condition / advanced viewer /
 *  delete). Reached from global search and (optionally) elsewhere. */
export function DocumentPage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id;
  const { documentId } = useParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [confirmDelete, setConfirmDelete] = useState(false);
  // Extraction + the in-app DICOM viewer are gateable (plan-tiered on hosted).
  const flag = useFeatureFlags();

  const waitId = useId();
  const scanSeen = useRef<{ at: number | null }>({ at: null });
  const doc = useFeatureQuery(["documents"], {
    queryKey: ["document", familyId, documentId],
    queryFn: ({ signal }) => api.getDocument(familyId!, documentId!, signal),
    enabled: !!familyId && !!documentId,
    // Poll while the file is still being virus-checked (5 s, backing off; see lib/fileScan.ts).
    refetchInterval: (q) => scanRefetchInterval(q.state.data ? [q.state.data] : [], scanSeen.current),
  });
  // The uploader's local copy only lives while the file is being checked.
  const scanStatus = doc.data?.scan_status;
  useEffect(() => {
    if (documentId && scanStatus && scanStatus !== "pending") pendingUploads.evict(documentId);
  }, [documentId, scanStatus]);
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId],
    queryFn: ({ signal }) => api.listRecords(familyId!, undefined, signal),
    enabled: !!familyId,
  });
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  // A linked record opens its own canonical detail, not just its person's page.
  // Scoped to this document: a route change never leaves an old record's dialog open.
  const [opened, setOpened] = useState<{ documentId?: string; record: MedicalRecord } | null>(null);
  const openRecord = opened && opened.documentId === documentId ? opened.record : null;
  const setOpenRecord = (record: MedicalRecord | null) =>
    setOpened(record ? { documentId, record } : null);
  const saveCurrent = useFileSaveOwner(`${familyId}|${documentId}|${scanStatus}`);
  const documentOwnerId = doc.data?.member_id;
  // Every lab panel linked to this document, whoever it belongs to (needs `labs`, never
  // `lab_extraction`).
  const linkedPanels = useDocumentLabPanels(familyId, documentId ?? "",
    !!doc.data && isFileServable(doc.data.scan_status, doc.data.file_available) && !doc.data.exclude_from_processing);

  const del = useMutation({
    mutationFn: () => api.deleteDocument(familyId!, documentId!),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["documents", familyId] });
      toast.success("Document deleted");
      navigate(
        documentOwnerId
          ? `/documents?member=${encodeURIComponent(documentOwnerId)}`
          : "/documents",
      );
    },
    onError: () => toast.error("Could not delete."),
  });
  const saveDate = useMutation({
    mutationFn: (date: string | null) =>
      api.updateDocument(familyId!, documentId!, { document_date: date }),
    onSuccess: (updated) => {
      qc.setQueryData(["document", familyId, documentId], updated);
      qc.invalidateQueries({ queryKey: ["documents", familyId] });
    },
    onError: () => toast.error("Could not update the date."),
  });

  // Only the server saying so is "not found". An outage, a timeout or a 5xx is a read that
  // didn't come back — saying the document is gone would be false, so that offers a retry.
  const notFound = doc.error instanceof ApiError && doc.error.status === 404;
  if (!familyId || (doc.isFetching && !doc.data)) return <LoadingScreen />;
  if (notFound || (!doc.data && !doc.isError)) {
    return (
      <div className="py-16 text-center">
        <p className="text-muted-foreground">This document couldn't be found.</p>
        <Button variant="outline" className="mt-4" onClick={() => navigate("/documents")}>
          Back to documents
        </Button>
      </div>
    );
  }
  if (!doc.data) {
    return (
      <div className="mx-auto max-w-md py-16 text-center">
        {/* Not checking: a refetch with no data shows the loading screen above instead. */}
        <PollReadError
          message="Couldn’t load this document."
          onRetry={() => void doc.refetch()}
          checking={false}
        />
        <Button variant="ghost" className="mt-4" onClick={() => navigate("/documents")}>
          Back to documents
        </Button>
      </div>
    );
  }

  const d = doc.data;
  const owner = members.data?.find((m) => m.id === d.member_id);
  // A missing original is final: never "still being checked".
  const scanPending = d.scan_status === "pending" && d.file_available !== false;

  async function download() {
    try {
      await downloadSafeFile(d.id, d.filename, d.content_type, await api.downloadDocument(familyId!, d.id), saveCurrent);
    } catch {
      toast.error("Download failed");
    }
  }

  return (
    <div className="mx-auto max-w-[1040px]">
      <button
        type="button"
        onClick={() => navigate(-1)}
        className="mb-3 inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-muted-foreground transition-colors hover:text-foreground"
      >
        <ArrowLeft className="size-[18px]" /> Back to Documents
      </button>

      <div className="grid gap-4 lg:grid-cols-[1.3fr_1fr]">
        {/* Preview */}
        <SectionCard>
          <DocumentPreview familyId={familyId} doc={d} allowDicom={flag("imaging_viewer")} />
        </SectionCard>

        {/* Right column */}
        <div className="flex flex-col gap-4">
          <SectionCard>
            <p className="truncate font-serif text-lg font-semibold leading-tight" title={d.display_name ?? d.filename}>
              {d.display_name ?? d.filename}
            </p>
            <div className="mt-3 flex flex-wrap gap-1.5">
              <Chip tone="teal">{documentTypeLabel(d.document_type)}</Chip>
              {owner && (
                <Link to={`/people/${owner.id}`} className="hover:opacity-80">
                  <Chip>{owner.display_name}</Chip>
                </Link>
              )}
              <Chip>{formatBytes(d.size_bytes)}</Chip>
              {d.exclude_from_processing && <Chip>Private</Chip>}
            </div>
            <div className="mt-2 divide-y divide-border">
              <MetaRow label="Document date">
                <WriteGate
                  fallback={<span>{d.document_date ? formatDate(d.document_date) : "—"}</span>}
                >
                  <Input
                    type="date"
                    value={d.document_date ?? ""}
                    max={today()}
                    onChange={(e) => saveDate.mutate(e.target.value || null)}
                    className="h-8 w-[160px] text-sm"
                    aria-label="Document date"
                  />
                </WriteGate>
              </MetaRow>
              <MetaRow label="Status">
                <span className="inline-flex flex-wrap items-center justify-end gap-1.5">
                  {PARSE_STATUS_LABELS[d.parse_status]}
                  <FileScanBadge status={d.scan_status} fileAvailable={d.file_available} />
                </span>
              </MetaRow>
              {linkedRecordOptions(records.data ?? [], d.linked_record_ids, owner, d.member_id).length > 0 && (
                <MetaRow label="Linked records">
                  <LinkedRecordChips
                    records={records.data ?? []}
                    linkedIds={d.linked_record_ids}
                    member={owner}
                    memberId={d.member_id}
                    onOpen={setOpenRecord}
                  />
                </MetaRow>
              )}
            </div>
          </SectionCard>

          {/* Extracted readings callout (extraction is gateable — plan-tiered). Once reviewed it
              becomes a quiet line that still reopens the review. */}
          {isFileServable(d.scan_status, d.file_available) && !d.exclude_from_processing && flag("lab_extraction") && d.extracted_count > 0 && d.extraction_reviewed_at && (
            <Link
              to={documentReviewPath(d.id, d.member_id)}
              className="flex items-center gap-2 rounded-lg border border-border px-[18px] py-3 text-[13px] text-muted-foreground hover:text-foreground"
            >
              <CheckCircle2 className="size-4 text-sage" aria-hidden="true" />
              {d.extracted_count} reading{d.extracted_count === 1 ? "" : "s"} reviewed
            </Link>
          )}
          {isFileServable(d.scan_status, d.file_available) && !d.exclude_from_processing && flag("lab_extraction") && d.extracted_count > 0 && !d.extraction_reviewed_at && (
            <div className="rounded-lg border border-clay/30 bg-clay-tint p-[18px]">
              <div className="flex items-center gap-2.5">
                <span className="grid size-[34px] shrink-0 place-items-center rounded-[10px] bg-card text-clay">
                  <Sparkles className="size-[19px]" />
                </span>
                <div className="min-w-0 flex-1">
                  <p className="text-[13.5px] font-semibold">
                    {d.extracted_count} reading{d.extracted_count === 1 ? "" : "s"} detected
                  </p>
                  <p className="text-[11px] font-medium text-muted-foreground">
                    Review before saving to the record
                  </p>
                </div>
              </div>
              <Button
                className="mt-3 w-full"
                onClick={() => navigate(documentReviewPath(d.id, d.member_id))}
              >
                Review &amp; extract
              </Button>
            </div>
          )}
          {isFileServable(d.scan_status, d.file_available) && !d.exclude_from_processing && (d.parse_status === "parsed" || d.parse_status === "failed") && (
            <SectionCard label="Document results">
              {/* The review section below states a review; this note says only what was read. */}
              {!d.extraction_reviewed_at && documentExtractionNote(d) && <p className="mb-3 text-sm text-muted-foreground">
                {documentExtractionNote(d)}
              </p>}
              {d.parse_status === "parsed" && <div className="flex flex-wrap gap-2">
                {flag("lab_extraction") && d.extracted_count === 0 && !d.extraction_reviewed_at && (
                  <Button variant="outline" onClick={() => navigate(documentReviewPath(d.id, d.member_id))}>Review document results</Button>
                )}
                {/* A create only from a whole read that found no linked panel. */}
                {flag("labs") && linkedPanels.loaded && linkedPanels.panels.length === 0 && (
                  <DocumentLabPanelButton familyId={familyId} doc={d} onSaved={linkedPanels.remember} />
                )}
              </div>}
            </SectionCard>
          )}
          {/* The linked panels and the one review section: independent of automatic extraction,
              and neither sends an extraction request. */}
          {isFileServable(d.scan_status, d.file_available) && !d.exclude_from_processing && flag("labs") && (
            <DocumentLabPanels familyId={familyId} doc={d} state={linkedPanels} />
          )}
          {/* Review reads only metadata, so a private or not-yet-servable document has it too. */}
          {isReviewable(d.parse_status) && (
            <MetadataDocumentReview familyId={familyId} document={d} panelSaved={linkedPanels.savedThisVisit} />
          )}

          {/* Actions */}
          <div className="flex flex-wrap items-center gap-1.5">
            <UnderstandRecordButton
              familyId={familyId}
              source={{ kind: "document", id: d.id }}
              excluded={d.exclude_from_processing}
            />
            <WriteGate>
              <RenameDocumentDialog familyId={familyId} doc={d} trigger={<Button variant="outline" size="sm">Rename</Button>} />
            </WriteGate>
            <WriteGate>
              <ShareLinkDialog familyId={familyId} doc={d} />
            </WriteGate>
            {records.data && (
              <LinkRecordDialog
                familyId={familyId}
                document={d}
                records={records.data}
                onOpenRecord={setOpenRecord}
              />
            )}
            {isFileServable(d.scan_status, d.file_available) && flag("imaging_viewer") && isDicom(d) && (
              <CornerstoneViewer
                familyId={familyId}
                documentId={d.id}
                name={d.display_name ?? d.filename}
                trigger={
                  <Button variant="outline" size="sm" title="Advanced viewer">
                    <Microscope className="size-4" /> Advanced
                  </Button>
                }
              />
            )}
            {(isFileServable(d.scan_status, d.file_available) || scanPending) && (
              <Button
                variant="outline"
                size="sm"
                onClick={download}
                disabled={scanPending}
                aria-describedby={scanPending ? waitId : undefined}
              >
                <Download className="size-4" /> Download
              </Button>
            )}
            {scanPending && <ScanPendingDescription id={waitId} />}
            <WriteGate>
              <Button
                variant="outline"
                size="sm"
                className="text-destructive"
                onClick={() => setConfirmDelete(true)}
              >
                <Trash2 className="size-4" /> Delete
              </Button>
            </WriteGate>
          </div>
        </div>
      </div>

      <ConfirmDialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        title={`Delete ${doc.data ? (doc.data.display_name ?? doc.data.filename) : "this document"}?`}
        description="This permanently removes the file. This can't be undone."
        confirmLabel="Delete"
        destructive
        loading={del.isPending}
        onConfirm={() => del.mutate()}
      />
      <RecordDetailDialog
        familyId={familyId}
        record={openRecord}
        onOpenChange={(open) => !open && setOpenRecord(null)}
      />
    </div>
  );
}
