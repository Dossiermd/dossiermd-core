// Twins: Android DocumentExtractionNoteTest.kt ↔ iOS DocumentExtractionNoteTests.swift, on
// tests/fixtures/document_extraction_note_v1.json.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { documentExtractionNote } from "./DocumentExtractionNote";
import type { DocumentMeta } from "@/lib/types";

interface NoteCase {
  id: string; document_type: string; parse_status: string; extracted_count: number;
  exclude_from_processing: boolean; reviewed: boolean; method: string | null; expected: string | null;
}
const fixture = JSON.parse(readFileSync(resolve(process.cwd(), "../tests/fixtures/document_extraction_note_v1.json"), "utf8")) as { cases: NoteCase[] };

describe("documentExtractionNote", () => {
  it.each(fixture.cases.map((c) => [c.id, c] as const))("%s", (_id, c) => {
    const doc = {
      id: "d1", document_type: c.document_type, parse_status: c.parse_status, extracted_count: c.extracted_count,
      exclude_from_processing: c.exclude_from_processing,
      extraction_reviewed_at: c.reviewed ? "2026-09-02T10:00:00Z" : null,
      extraction_review_method: c.method,
    } as unknown as DocumentMeta;
    expect(documentExtractionNote(doc)).toBe(c.expected);
  });
});
