import { useFileSaveOwner } from "@/lib/useFileSaveOwner";
import { isFileServable } from "@/lib/fileScan";
import { Download, Images, Microscope, Trash2 } from "lucide-react";
import { useId } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { CornerstoneViewer } from "@/components/CornerstoneViewer";
import { DicomSeriesViewer } from "@/components/DicomSeriesViewer";
import { FileScanBadge, ScanPendingDescription } from "@/components/FileScanBadge";
import { LinkRecordDialog } from "@/components/LinkRecordDialog";
import { ShareLinkDialog } from "@/components/ShareLinkDialog";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { IconTile } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import { documentTypeIcon, documentTypeLabel, formatBytes, isScanCollection } from "@/lib/documents";
import { useFeatureFlags } from "@/lib/featureFlags";
import type { DocumentCollection, MedicalRecord } from "@/lib/types";
import { downloadGeneratedFile, formatDate } from "@/lib/utils";
import { useFormatPreferences } from "@/lib/formatPreferences";

/**
 * The one scan-collection row, used by the Documents page and a person's Documents
 * tab so they never diverge (mirrors {@link DocumentRow}). `records` enables linking
 * to any record; `ownerName`/`ownerHref` show the owner link; `onDelete` the
 * delete action.
 */
export function CollectionRow({
  familyId,
  collection: c,
  records,
  ownerName,
  ownerHref,
  onDelete,
  scanStatus,
}: {
  familyId: string;
  collection: DocumentCollection;
  records?: MedicalRecord[];
  ownerName?: string;
  ownerHref?: string;
  onDelete?: () => void;
  /** The collection DTO carries no scan status of its own, so this row can only gate on one a
   *  caller derived (e.g. from the slices); "pending" disables viewers/share/download. */
  scanStatus?: string | null;
}) {
  useFormatPreferences();
  // The in-app DICOM viewers are gateable (plan-tiered) and only for a scan study — a filed
  // email is a collection too, and opens its page instead. Download always works.
  const flag = useFeatureFlags();
  const waitId = useId();
  const checking = !isFileServable(scanStatus);
  const scan = isScanCollection(c.document_type);
  const imaging = scan && flag("imaging_viewer");
  const canView = imaging && !checking;
  const TileIcon = scan ? Images : documentTypeIcon(c.document_type);
  const saveCurrent = useFileSaveOwner(`${familyId}|${c.id}|${scanStatus}`);
  const download = async () => {
    try {
      const blob = await api.downloadCollection(familyId, c.id);
      if (saveCurrent()) downloadGeneratedFile(c.id, "zip", blob);
    } catch (err) {
      // The mapped 409/410 scan copy reaches the user; anything else stays generic.
      toast.error(err instanceof ApiError ? err.message : "Download failed");
    }
  };

  return (
    <Card className="overflow-hidden">
      <CardContent className="flex flex-wrap items-center gap-x-3 gap-y-2 p-4">
        <div className="flex min-w-0 grow basis-64 items-center gap-3">
          <IconTile tone="steel" size={44}>
            <TileIcon />
          </IconTile>
          <div className="min-w-0 flex-1">
            {canView ? (
              <DicomSeriesViewer
                familyId={familyId}
                collectionId={c.id}
                name={c.name}
                trigger={
                  <button
                    title={c.name}
                    className="block w-full truncate text-left font-medium hover:text-primary hover:underline"
                  >
                    {c.name}
                  </button>
                }
              />
            ) : (
              // Not a scan, or the viewer is gated (plan-tiered) — the title opens the collection page.
              <Link
                to={`/collections/${c.id}`}
                title={c.name}
                className="block w-full truncate text-left font-medium hover:text-primary hover:underline"
              >
                {c.name}
              </Link>
            )}
            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
              <Badge variant="secondary">{documentTypeLabel(c.document_type)}</Badge>
              {ownerName && ownerHref && (
                <Link
                  to={ownerHref}
                  className="font-medium text-foreground hover:text-primary hover:underline"
                >
                  {ownerName}
                </Link>
              )}
              <FileScanBadge status={scanStatus} />
              <span>
                {`${c.document_count} ${scan ? "image" : "file"}${c.document_count === 1 ? "" : "s"}`}
                {c.collection_date ? ` · ${formatDate(c.collection_date)}` : ""}
                {` · ${formatBytes(c.size_bytes)}`}
              </span>
            </div>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-0.5 ml-auto">
          {checking && imaging && (
            <Button
              variant="ghost"
              size="icon"
              disabled
              aria-label={`Advanced viewer for ${c.name}`}
              aria-describedby={waitId}
            >
              <Microscope />
            </Button>
          )}
          {canView && (
            <CornerstoneViewer
              familyId={familyId}
              collectionId={c.id}
              name={c.name}
              trigger={
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Advanced viewer for ${c.name}`}
                  title="Advanced viewer"
                >
                  <Microscope />
                </Button>
              }
            />
          )}
          <WriteGate>
            <ShareLinkDialog familyId={familyId} collection={c} scanStatus={scanStatus} />
            {records && (
              <LinkRecordDialog familyId={familyId} collection={c} records={records} />
            )}
          </WriteGate>
          <Button
            variant="ghost"
            size="icon"
            aria-label={`Download ${c.name}`}
            title="Download as .zip"
            disabled={checking}
            aria-describedby={checking ? waitId : undefined}
            onClick={() => download()}
          >
            <Download />
          </Button>
          {checking && <ScanPendingDescription id={waitId} />}
          {onDelete && (
            <WriteGate>
              <Button
                variant="ghost"
                size="icon"
                aria-label={`Delete ${c.name}`}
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
