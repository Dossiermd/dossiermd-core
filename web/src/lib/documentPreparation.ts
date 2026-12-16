// Explicit document preparation. A review preview reads STORED extraction
// only; a document without it answers 409 `extraction_not_ready`, and the user prepares it
// with one explicit action (`POST …/reparse`), which queues ONE durable server job.
// Twins: Android ui/DocumentPreparation.kt ↔ iOS UI/DocumentPreparation.swift — the copy is
// byte-identical and `documentPreparationRequired` matches status AND code exactly.
import { ApiError } from "./api";

export const EXTRACTION_NOT_READY_CODE = "extraction_not_ready";
export const EXTRACTION_NOT_READY = "Text is not ready. Prepare this document to extract readings.";
export const PREPARE_DOCUMENT = "Prepare this document";
export const DOCUMENT_PREPARING = "Preparing this document. You can come back when it is ready.";
export const PREPARE_FAILED = "Could not prepare this document. Try again.";

/** idle → submitting → queued (or failed). Keyed by session + family + document. */
export type PreparationState = "idle" | "submitting" | "queued" | "failed";

/** Exactly a 409 whose structured detail carries `extraction_not_ready` — never a scan,
 *  private-source or any other refusal. */
export function documentPreparationRequired(status: number, detail: unknown): boolean {
  return (
    status === 409 &&
    !!detail &&
    typeof detail === "object" &&
    (detail as { code?: unknown }).code === EXTRACTION_NOT_READY_CODE
  );
}

/** The same decision over a thrown request error; only DossierMD's own JSON answer counts. */
export function isExtractionNotReady(error: unknown): boolean {
  return error instanceof ApiError && error.isApiResponse && documentPreparationRequired(error.status, error.detail);
}

/** The sentence a preparation notice shows for its state. */
export function preparationMessage(state: PreparationState, documentPending: boolean): string {
  if (state === "queued" || documentPending) return DOCUMENT_PREPARING;
  if (state === "failed") return PREPARE_FAILED;
  return EXTRACTION_NOT_READY;
}
