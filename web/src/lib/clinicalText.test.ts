// Twin vectors: Android ClinicalTextTest.kt ↔ iOS ClinicalTextTests.swift ↔ tests/test_read_budgets.py.
import { describe, expect, it } from "vitest";
import {
  CLINICAL_TEXT_MAX_BYTES,
  CLINICAL_TEXT_MESSAGE,
  IMMUNIZATION_TEXT_FIELDS,
  clinicalTextError,
  clinicalTextFieldErrors,
  clinicalTextTooLarge,
} from "./clinicalText";

describe("clinicalTextTooLarge", () => {
  it("counts UTF-8 bytes, not characters", () => {
    expect(CLINICAL_TEXT_MAX_BYTES).toBe(16384);
    expect(clinicalTextTooLarge("a".repeat(16_384))).toBe(false);
    expect(clinicalTextTooLarge("a".repeat(16_385))).toBe(true);
    expect(clinicalTextTooLarge("💊".repeat(4_096))).toBe(false);
    expect(clinicalTextTooLarge("💊".repeat(4_096) + "a")).toBe(true);
    expect(clinicalTextTooLarge("é".repeat(8_193))).toBe(true);
  });

  it("never refuses an absent value", () => {
    expect(clinicalTextTooLarge(null)).toBe(false);
    expect(clinicalTextTooLarge(undefined)).toBe(false);
    expect(clinicalTextTooLarge("")).toBe(false);
  });

  it("pins the sentence", () => {
    expect(CLINICAL_TEXT_MESSAGE).toBe("This field is too long. Use 16 KiB or less.");
    expect(clinicalTextError("a".repeat(16_385))).toBe(CLINICAL_TEXT_MESSAGE);
    expect(clinicalTextError("ok")).toBeNull();
  });
});

describe("clinicalTextFieldErrors", () => {
  it("checks all four immunisation fields and nothing else", () => {
    const big = "a".repeat(16_385);
    expect(IMMUNIZATION_TEXT_FIELDS).toEqual(["lot", "provider", "site", "notes"]);
    const body = { lot: big, provider: "ok", site: big, notes: big, vaccine_code: big };
    expect(clinicalTextFieldErrors(body, IMMUNIZATION_TEXT_FIELDS)).toEqual({
      lot: CLINICAL_TEXT_MESSAGE, site: CLINICAL_TEXT_MESSAGE, notes: CLINICAL_TEXT_MESSAGE,
    });
    expect(clinicalTextFieldErrors({ lot: null, provider: "x" }, IMMUNIZATION_TEXT_FIELDS)).toEqual({});
  });
});
