import { FileText, Folder } from "lucide-react";
import { useId } from "react";
import { Link } from "react-router-dom";
import { FileScanBadge } from "@/components/FileScanBadge";
import { PrivateOmittedLine } from "@/components/PrivateOmittedLine";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { documentName } from "@/lib/documents";
import { visibleRecordDocuments } from "@/lib/documentLinks";
import { linkedDocumentsOf, usePrivateOmitted } from "@/lib/privateOmitted";
import { useFeatureFlags } from "@/lib/featureFlags";
import { useFeatureQuery } from "@/lib/useFeatureQuery";

export const LINKED_DOCUMENTS_ERROR = "Could not load linked documents. Try again.";
export const NO_LINKED_DOCUMENTS = "No linked documents.";

/**
 * The record-side half of the record ↔ document association: every document and
 * whole collection linked to one record, metadata only — each opens its own detail page; no
 * byte, parse or extraction call is ever made here. A study's directly linked slices collapse
 * into the study. A failed read says so with Retry, never "No linked documents."
 * Read-only: linking/unlinking stays on the document and collection pages.
 */
export function RecordDocumentLinks({ familyId, recordId }: { familyId: string; recordId: string }) {
  const flag = useFeatureFlags();
  const headingId = useId();
  const links = useFeatureQuery(["documents"], {
    queryKey: ["record-document-links", familyId, recordId],
    queryFn: ({ signal }) => api.recordDocumentLinks(familyId, recordId, signal),
  });
  const leftOut = usePrivateOmitted([linkedDocumentsOf(recordId)], null, familyId);
  if (!flag("documents")) return null;

  const collections = links.data?.collections ?? [];
  const documents = visibleRecordDocuments(links.data?.documents ?? [], collections);
  return (
    <section aria-labelledby={headingId} className="mt-4 space-y-2">
      <h3 id={headingId} className="text-sm font-semibold">
        Linked documents
      </h3>
      <PrivateOmittedLine resources={[linkedDocumentsOf(recordId)]} familyId={familyId} />
      {links.isError ? (
        <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-destructive">
          {LINKED_DOCUMENTS_ERROR}
          <Button variant="outline" size="sm" onClick={() => void links.refetch()}>
            Retry
          </Button>
        </div>
      ) : !links.isSuccess ? (
        <Spinner className="size-4" />
      ) : collections.length === 0 && documents.length === 0 ? (
        !leftOut && <p className="text-sm text-muted-foreground">{NO_LINKED_DOCUMENTS}</p>
      ) : (
        <ul className="space-y-1.5 text-sm">
          {collections.map((c) => (
            <li key={`c-${c.id}`} className="flex items-center gap-2">
              <Folder className="size-4 shrink-0 text-muted-foreground" aria-hidden />
              <Link to={`/collections/${c.id}`} className="truncate font-medium hover:text-primary">
                {c.name}
              </Link>
              <span className="text-xs text-muted-foreground">
                {c.document_count === 1 ? "1 file" : `${c.document_count} files`}
              </span>
            </li>
          ))}
          {documents.map((d) => (
            <li key={`d-${d.id}`} className="flex items-center gap-2">
              <FileText className="size-4 shrink-0 text-muted-foreground" aria-hidden />
              <Link to={`/documents/${d.id}`} className="truncate font-medium hover:text-primary">
                {documentName(d)}
              </Link>
              <FileScanBadge status={d.scan_status} fileAvailable={d.file_available} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
