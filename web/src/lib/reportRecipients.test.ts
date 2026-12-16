// Every vector of tests/fixtures/report_recipients_v1.json.
// Twins: Android ReportRecipientsTest.kt ↔ iOS ReportScheduleValidationTests.swift.
import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/report_recipients_v1.json";
import { ApiError } from "@/lib/api";
import { recipientValidationError, REPORT_RECIPIENT_ERROR, reportRecipientError } from "./reportRecipients";

describe("reportRecipientError", () => {
  it("uses the fixture's error sentence", () => {
    expect(REPORT_RECIPIENT_ERROR).toBe(fixture.error);
  });

  it.each(fixture.local.map((v) => [JSON.stringify(v.value), v.required, v.error] as const))(
    "%s (required %s) → %s",
    (value, required, error) => {
      expect(reportRecipientError(JSON.parse(value), required)).toBe(error);
    },
  );

  it.each(fixture.whitespace)("trims U+%s and refuses it inside an address", (cp) => {
    const ws = String.fromCodePoint(cp);
    const control = cp <= 0x1f || cp === 0x7f;
    expect(reportRecipientError(`${ws}doctor@example.test${ws}`, true)).toBe(control ? REPORT_RECIPIENT_ERROR : null);
    expect(reportRecipientError(`doc${ws}tor@example.test`, true)).toBe(REPORT_RECIPIENT_ERROR);
    expect(reportRecipientError(ws, false)).toBe(control ? REPORT_RECIPIENT_ERROR : null);
  });

  it("never treats a code point outside the set as whitespace", () => {
    // U+180E and U+200B are not in JavaScript's \s set any more: they are ordinary characters.
    expect(reportRecipientError("​doctor@example.test", true)).toBeNull();
    expect(reportRecipientError("᠎doctor@example.test", true)).toBeNull();
  });
});

describe("recipientValidationError", () => {
  it.each(fixture.server.map((v) => [v.name, v] as const))("%s", (_name, v) => {
    const error = new ApiError(v.status, "RAW_SENTINEL", v.detail ?? undefined, v.json);
    expect(recipientValidationError(error)).toBe(v.error);
  });

  it("maps only the recipient location without displaying server inputs", () => {
    const error = new ApiError(422, "validation", [
      { loc: ["body", "recipient_email"], input: "SECRET_SENTINEL", msg: "RAW_SENTINEL" },
    ], true);
    expect(recipientValidationError(error)).toBe(REPORT_RECIPIENT_ERROR);
    expect(recipientValidationError(new ApiError(422, "proxy", undefined, false))).toBeNull();
    expect(recipientValidationError(new Error("network"))).toBeNull();
    expect(recipientValidationError(null)).toBeNull();
  });
});
