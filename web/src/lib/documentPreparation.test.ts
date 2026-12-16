// Twin vectors: Android DocumentPreparationTest.kt ↔ iOS DocumentPreparationTests.swift.
import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import {
  DOCUMENT_PREPARING,
  EXTRACTION_NOT_READY,
  PREPARE_DOCUMENT,
  PREPARE_FAILED,
  documentPreparationRequired,
  isExtractionNotReady,
  preparationMessage,
} from "./documentPreparation";

describe("document preparation twin", () => {
  it("matches the exact status and code only", () => {
    expect(documentPreparationRequired(409, { code: "extraction_not_ready" })).toBe(true);
    expect(documentPreparationRequired(409, { code: "file_scan_pending" })).toBe(false);
    expect(documentPreparationRequired(409, { code: "private_source" })).toBe(false);
    expect(documentPreparationRequired(503, { code: "extraction_not_ready" })).toBe(false);
    expect(documentPreparationRequired(409, "extraction_not_ready")).toBe(false);
    expect(documentPreparationRequired(409, null)).toBe(false);
  });

  it("pins the copy byte for byte", () => {
    expect(EXTRACTION_NOT_READY).toBe("Text is not ready. Prepare this document to extract readings.");
    expect(PREPARE_DOCUMENT).toBe("Prepare this document");
    expect(DOCUMENT_PREPARING).toBe("Preparing this document. You can come back when it is ready.");
    expect(PREPARE_FAILED).toBe("Could not prepare this document. Try again.");
  });

  it("reads only DossierMD's own JSON refusal", () => {
    const detail = { code: "extraction_not_ready", message: EXTRACTION_NOT_READY };
    expect(isExtractionNotReady(new ApiError(409, EXTRACTION_NOT_READY, detail, true))).toBe(true);
    expect(isExtractionNotReady(new ApiError(409, EXTRACTION_NOT_READY, detail, false))).toBe(false);
    expect(isExtractionNotReady(new ApiError(409, "x", { code: "file_scan_pending" }, true))).toBe(false);
    expect(isExtractionNotReady(new Error(EXTRACTION_NOT_READY))).toBe(false);
  });

  it("chooses the sentence for each state", () => {
    expect(preparationMessage("idle", false)).toBe(EXTRACTION_NOT_READY);
    expect(preparationMessage("submitting", false)).toBe(EXTRACTION_NOT_READY);
    expect(preparationMessage("queued", false)).toBe(DOCUMENT_PREPARING);
    expect(preparationMessage("idle", true)).toBe(DOCUMENT_PREPARING);
    expect(preparationMessage("failed", false)).toBe(PREPARE_FAILED);
  });
});
