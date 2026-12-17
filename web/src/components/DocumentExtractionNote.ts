import type { DocumentMeta } from "@/lib/types";
import { reviewStatusLabel } from "@/lib/documentReview";

export const TEXT_READ = "Text read";
export const TEXT_UNREADABLE = "We couldn't read the text";
export const LAB_REPORT_UNREADABLE = "We couldn't read this document. Try reading it again.";

// Twins: Android Documents.kt / iOS DocumentRows.swift extractionNote. All three read
// tests/fixtures/document_extraction_note_v1.json. The note says what happened to the document
// (review first, then whether its text was read) and never claims a lab result is missing:
// a suggestion count of zero does not prove a report holds no results.
export function documentExtractionNote(doc: DocumentMeta): string | null {
  if (doc.exclude_from_processing) return null;
  const review = reviewStatusLabel(doc);
  if (review) return review;
  if (doc.parse_status === "failed") return doc.document_type === "lab_report" ? LAB_REPORT_UNREADABLE : TEXT_UNREADABLE;
  if (doc.parse_status === "parsed") return TEXT_READ;
  return null;
}
