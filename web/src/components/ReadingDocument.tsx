import { ReadingDocumentLink } from "@/components/ReadingDocumentLink";
import { api, ApiError } from "@/lib/api";
import { documentName } from "@/lib/documents";
import { useFeatureFlags } from "@/lib/featureFlags";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Where a reading saved from document review came from, beside its source label. Render it only
 * for a reading with a `document_id`. Without the name (still loading, or the read failed) the
 * link says "From a document"; a document deleted since the readings were loaded has no link. Twin: Android `ReadingDocumentLink` in ui/MeasurementsScreen.kt ↔
 * iOS `ReadingDocumentLink` in Screens/MeasurementsScreen.swift.
 */
export function ReadingDocument({ documentId }: { documentId: string }) {
  const { activeUnit } = useUnit();
  const shown = useFeatureFlags()("documents");
  const familyId = activeUnit?.id ?? "";
  const document = useFeatureQuery(["documents"], {
    queryKey: ["document", familyId, documentId],
    queryFn: ({ signal }) => api.getDocument(familyId, documentId, signal),
    enabled: !!familyId,
  });
  if (!shown || (document.error instanceof ApiError && document.error.status === 404)) return null;
  return <ReadingDocumentLink documentId={documentId} name={document.data ? documentName(document.data) : null} />;
}
