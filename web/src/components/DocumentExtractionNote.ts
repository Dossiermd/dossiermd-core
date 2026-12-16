import type { DocumentMeta } from "@/lib/types";

// Twins: Android Documents.kt / iOS DocumentRows.swift extractionNote.
export function documentExtractionNote(doc: DocumentMeta, enabled = true): string | null {
  if (doc.exclude_from_processing || doc.parse_status !== "parsed") return null;
  if (doc.extraction_reviewed_at) return doc.extracted_count === 0 ? "Results reviewed" : null;
  if (!enabled) return "Automatic suggestions aren't available here. You can add lab results by hand.";
  if (doc.extracted_count === 0) return "Text read. No results recognised. You can add lab results by hand.";
  return null;
}
