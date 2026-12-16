import { Eye } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { UnderstandRecordButton } from "@/components/record-explanations/UnderstandRecordButton";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { useFeatureFlags } from "@/lib/featureFlags";
import { documentTypeLabel } from "@/lib/documents";
import type { DocumentMeta } from "@/lib/types";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { formatDate } from "@/lib/utils";
import { DocumentPreview } from "./DocumentPreview";
export { DocumentPreview } from "./DocumentPreview";

export function DocumentViewer({
  familyId,
  doc,
  trigger,
}: {
  familyId: string;
  doc: DocumentMeta;
  trigger?: ReactNode;
}) {
  useFormatPreferences();
  const [open, setOpen] = useState(false);
  // Authed in-app dialog — honours the (plan-tierable) imaging_viewer flag for DICOM.
  const flag = useFeatureFlags();

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        {trigger ?? (
          <Button variant="ghost" size="icon" aria-label={`View ${doc.display_name ?? doc.filename}`}>
            <Eye />
          </Button>
        )}
      </DialogTrigger>
      <DialogContent className="flex h-[80vh] max-w-4xl flex-col overflow-hidden">
        <DialogHeader>
          <DialogTitle className="truncate pr-8">{doc.display_name ?? doc.filename}</DialogTitle>
          <p className="text-sm text-muted-foreground">
            {documentTypeLabel(doc.document_type)}
            {doc.document_date ? ` · ${formatDate(doc.document_date)}` : ""}
          </p>
          <UnderstandRecordButton
            familyId={familyId}
            source={{ kind: "document", id: doc.id }}
            excluded={doc.exclude_from_processing}
          />
        </DialogHeader>
        {/* Radix only mounts content when open, so this lazy-loads on first open. */}
        {open && (
          <DocumentPreview familyId={familyId} doc={doc} fill allowDicom={flag("imaging_viewer")} />
        )}
      </DialogContent>
    </Dialog>
  );
}
