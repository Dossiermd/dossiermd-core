import { useFileSaveOwner } from "@/lib/useFileSaveOwner";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Download, Microscope, RefreshCw, Sparkles, Tag, Trash2 } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { RenameDocumentDialog } from "@/components/DocumentRowRenameDialog";
import { CornerstoneViewer } from "@/components/CornerstoneViewer";
import { documentExtractionNote } from "@/components/DocumentExtractionNote";
import { FileScanBadge, ScanPendingDescription } from "@/components/FileScanBadge";
import { LinkRecordDialog } from "@/components/LinkRecordDialog";
import { ShareLinkDialog } from "@/components/ShareLinkDialog";
import { usePrepareDocument } from "@/components/PrepareDocument";
import { WriteGate } from "@/components/WriteGate";
import { UnderstandRecordButton } from "@/components/record-explanations/UnderstandRecordButton";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { IconTile, type Tone } from "@/components/ui/section";
import { api } from "@/lib/api";
import {
  documentReviewPath,
  documentTypeIcon,
  documentTypeLabel,
  formatBytes,
  PARSE_STATUS_LABELS,
} from "@/lib/documents";
import { useFeatureFlags } from "@/lib/featureFlags";
import { DOCUMENT_PREPARING, PREPARE_FAILED } from "@/lib/documentPreparation";
import { isFileServable } from "@/lib/fileScan";
import * as pendingUploads from "@/lib/pendingUploads";
import type { DocumentMeta, DocumentType, MedicalRecord } from "@/lib/types";
import { downloadSafeFile, formatDate } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";

// A single DICOM file is "advanced-viewable" via Cornerstone3D.
function isDicom(doc: DocumentMeta): boolean {
  return doc.content_type.includes("dicom") || /\.dcm$/i.test(doc.filename);
}

// Category colour for a document's leading icon tile — the twin of `documentTypeIcon`
// (lib/documents.ts), so each type reads with a consistent tone across the app.
const DOCUMENT_TYPE_TONES: Record<DocumentType, Tone> = {
  letter: "steel",
  lab_report: "teal",
  imaging: "plum",
  sleep_study: "plum",
  discharge_summary: "ochre",
  prescription: "clay",
  vaccination_record: "sage",
  insurance: "steel",
  email: "steel",
  other: "muted",
};

export function documentTypeTone(t: DocumentType): Tone {
  return DOCUMENT_TYPE_TONES[t] ?? "muted";
}

/**
 * The one document row used everywhere (Documents page + a person's Documents tab),
 * so the two never diverge. Pass `records` to enable linking the document to any
 * record (condition, medication, …), and `ownerName`/`ownerHref` to show a link to
 * the owning person (omit on the person page, where the owner is implied).
 */
export function DocumentRow({
  familyId,
  doc,
  records,
  ownerName,
  ownerHref,
  onDelete,
}: {
  familyId: string;
  doc: DocumentMeta;
  records?: MedicalRecord[];
  ownerName?: string;
  ownerHref?: string;
  onDelete?: () => void;
}) {
  useFormatPreferences();
  const TypeIcon = documentTypeIcon(doc.document_type);
  // Extraction + the in-app DICOM viewer are gateable (plan-tiered on hosted).
  const flag = useFeatureFlags();
  const saveCurrent = useFileSaveOwner(`${familyId}|${doc.id}|${doc.scan_status}`);
  const download = async () => {
    try {
      await downloadSafeFile(doc.id, doc.filename, doc.content_type, await api.downloadDocument(familyId, doc.id), saveCurrent);
    } catch {
      toast.error("Download failed");
    }
  };

  // The canonical preparation action (one durable server job per version).
  const preparation = usePrepareDocument(familyId, doc.id);
  const prepare = async () => {
    const result = await preparation.prepare();
    if (result === "queued") toast.success(DOCUMENT_PREPARING);
    else if (result === "failed") toast.error(PREPARE_FAILED);
  };
  // Offer re-parse when there's no extracted text yet (e.g. a scan parsed before OCR)
  // — an extraction affordance, so it follows the lab_extraction flag below.
  const waitId = useId();
  const servable = isFileServable(doc.scan_status, doc.file_available);
  // A missing original is final: never "still being checked".
  const scanPending = doc.scan_status === "pending" && doc.file_available !== false;
  // The uploader's local copy only lives while the file is being checked.
  useEffect(() => {
    if (doc.scan_status && !scanPending) pendingUploads.evict(doc.id);
  }, [doc.id, doc.scan_status, scanPending]);
  const canReparse =
    servable &&
    !doc.exclude_from_processing &&
    (doc.parse_status === "skipped" || doc.parse_status === "failed");

  const meta = `${doc.document_date ? `${formatDate(doc.document_date)} · ` : ""}${formatBytes(doc.size_bytes)} · ${PARSE_STATUS_LABELS[doc.parse_status]}`;
  const extractionNote = servable ? documentExtractionNote(doc, flag("lab_extraction")) : null;

  return (
    <Card className="overflow-hidden">
      <CardContent className="flex flex-wrap items-center gap-x-3 gap-y-2 p-4">
        <div className="flex min-w-0 grow basis-64 items-center gap-3">
          <IconTile tone={documentTypeTone(doc.document_type)} size={44}>
            <TypeIcon />
          </IconTile>
          <div className="min-w-0 flex-1">
            <Link
              to={`/documents/${doc.id}`}
              title={doc.display_name ?? doc.filename}
              className="block w-full truncate text-left font-medium hover:text-primary hover:underline"
            >
              {doc.display_name ?? doc.filename}
            </Link>
            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
              <Badge variant="secondary">{documentTypeLabel(doc.document_type)}</Badge>
              {doc.exclude_from_processing && <Badge variant="outline">Private</Badge>}
              {(doc.tags ?? []).map((t) => (
                <Badge key={t} variant="outline" className="font-normal">
                  #{t}
                </Badge>
              ))}
              {ownerName && ownerHref && (
                <Link
                  to={ownerHref}
                  className="font-medium text-foreground hover:text-primary hover:underline"
                >
                  {ownerName}
                </Link>
              )}
              <span>{meta}</span>
              <FileScanBadge status={doc.scan_status} fileAvailable={doc.file_available} />
              {servable && !doc.exclude_from_processing && flag("lab_extraction") &&
                doc.extracted_count > 0 &&
                (doc.extraction_reviewed_at ? (
                  // Reviewed: no longer a call to action, but the review can still be reopened.
                  <Link
                    to={documentReviewPath(doc.id, doc.member_id)}
                    className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground hover:underline"
                  >
                    <CheckCircle2 className="size-3" aria-hidden="true" />
                    Readings reviewed
                  </Link>
                ) : (
                  <Link
                    to={documentReviewPath(doc.id, doc.member_id)}
                    className="inline-flex items-center gap-1 rounded-full bg-primary/10 px-2 py-0.5 text-xs font-medium text-primary hover:bg-primary/20"
                  >
                    <Sparkles className="size-3" />
                    Review {doc.extracted_count} reading{doc.extracted_count === 1 ? "" : "s"}
                  </Link>
                ))}
            </div>
            {extractionNote && (
              <p className="mt-2 text-xs text-muted-foreground">
                {extractionNote}{" "}
                {!doc.extraction_reviewed_at && <Link
                  to={flag("lab_extraction") ? documentReviewPath(doc.id, doc.member_id) : `/documents/${doc.id}`}
                  className="font-medium text-primary hover:underline"
                >
                  {flag("lab_extraction") ? "Review document results" : "Add lab results"}
                </Link>}
              </p>
            )}
          </div>
        </div>
        <div className="flex max-w-full shrink-0 flex-wrap items-center gap-0.5 ml-auto">
          <UnderstandRecordButton
            familyId={familyId}
            source={{ kind: "document", id: doc.id }}
            excluded={doc.exclude_from_processing}
          />
          {servable && flag("imaging_viewer") && isDicom(doc) && (
            <CornerstoneViewer
              familyId={familyId}
              documentId={doc.id}
              name={doc.display_name ?? doc.filename}
              trigger={
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Advanced viewer for ${doc.display_name ?? doc.filename}`}
                  title="Advanced viewer"
                >
                  <Microscope />
                </Button>
              }
            />
          )}
          <WriteGate>
            {flag("lab_extraction") && canReparse && (
              <Button
                variant="ghost"
                size="icon"
                aria-label={`Re-parse ${doc.display_name ?? doc.filename}`}
                title="Re-parse (extract text, incl. OCR for scans)"
                disabled={preparation.state === "submitting"}
                onClick={() => void prepare()}
              >
                <RefreshCw className={preparation.state === "submitting" ? "animate-spin" : ""} />
              </Button>
            )}
            <RenameDocumentDialog familyId={familyId} doc={doc} />
            <TagsDialog familyId={familyId} doc={doc} />
            <ShareLinkDialog familyId={familyId} doc={doc} />
            {records && (
              <LinkRecordDialog familyId={familyId} document={doc} records={records} />
            )}
          </WriteGate>
          {(servable || scanPending) && (
            <Button
              variant="ghost"
              size="icon"
              aria-label={`Download ${doc.display_name ?? doc.filename}`}
              disabled={scanPending}
              aria-describedby={scanPending ? waitId : undefined}
              onClick={() => download()}
            >
              <Download />
            </Button>
          )}
          {scanPending && <ScanPendingDescription id={waitId} />}
          {onDelete && (
            <WriteGate>
              <Button
                variant="ghost"
                size="icon"
                aria-label={`Delete ${doc.display_name ?? doc.filename}`}
                onClick={onDelete}
              >
                <Trash2 />
              </Button>
            </WriteGate>
          )}
        </div>
      </CardContent>
    </Card>
  );
}


/** Edit a document's folder tags (comma-separated) — Tier-0 metadata that drives the
 *  Documents page's folder view. One dialog, opened from the row's tag button. */
function TagsDialog({ familyId, doc }: { familyId: string; doc: DocumentMeta }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState((doc.tags ?? []).join(", "));
  const save = useMutation({
    mutationFn: () =>
      api.updateDocument(familyId, doc.id, {
        tags: value
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean),
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["documents"] });
      setOpen(false);
    },
    onError: () => toast.error("Could not save tags."),
  });
  return (
    <>
      <Button
        variant="ghost"
        size="icon"
        aria-label={`Edit tags for ${doc.display_name ?? doc.filename}`}
        title="Edit tags (folders)"
        onClick={() => {
          setValue((doc.tags ?? []).join(", "));
          setOpen(true);
        }}
      >
        <Tag />
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Tags for {doc.display_name ?? doc.filename}</DialogTitle>
          </DialogHeader>
          <form
            className="space-y-3"
            onSubmit={(e) => {
              e.preventDefault();
              save.mutate();
            }}
          >
            <Field
              label="Tags"
              htmlFor="doc-tags"
              hint="Comma-separated, e.g. insurance, MRI. Documents sharing a tag group into a folder on the Documents page."
            >
              <Input
                id="doc-tags"
                value={value}
                onChange={(e) => setValue(e.target.value)}
                placeholder="insurance, MRI"
              />
            </Field>
            <Button type="submit" className="w-full" disabled={save.isPending}>
              Save tags
            </Button>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
