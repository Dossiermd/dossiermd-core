import { describe, expect, it } from "vitest";
import {
  errorDetailCode,
  LINK_UNAVAILABLE_MESSAGE,
  recoveryFrameDelaySeconds,
  recoveryRefusalDelaySeconds,
  REPORT_RETRY_LABEL,
  REPORT_UNAVAILABLE_MESSAGE,
  reportAvailabilityMessage,
  reportRetryDelaySeconds,
  RESTORE_GATE_BUSY_MESSAGE,
  RESTORE_REPLAY_MESSAGE,
  retryAfterHeaderSeconds,
} from "./reportAvailability";

// Twin vectors: Android ReportAvailabilityTest.kt ↔ iOS ReportAvailabilityTests.swift.
describe("reportAvailability", () => {
  it("pins the copy byte for byte", () => {
    expect(REPORT_UNAVAILABLE_MESSAGE).toBe("This report is unavailable.");
    expect(LINK_UNAVAILABLE_MESSAGE).toBe("This link has expired or is unavailable.");
    expect(RESTORE_REPLAY_MESSAGE).toBe("Your records are being restored. Please try again shortly.");
    expect(RESTORE_GATE_BUSY_MESSAGE).toBe("The service is busy. Please try again shortly.");
    expect(REPORT_RETRY_LABEL).toBe("Try again");
  });

  it.each([404, 410])("uses one withdrawal message for %s", (status) => {
    expect(reportAvailabilityMessage(status, null, true)).toBe(
      "This link has expired or is unavailable.",
    );
    expect(reportAvailabilityMessage(status, null, false)).toBe("This report is unavailable.");
  });

  it("maps only the exact recovery and busy codes", () => {
    // An authenticated replay refusal is a JSON 503 (keeps session/vault/queue).
    expect(reportAvailabilityMessage(503, "restore_replay_pending", false)).toBe(RESTORE_REPLAY_MESSAGE);
    expect(reportAvailabilityMessage(503, "restore_gate_busy", true)).toBe(RESTORE_GATE_BUSY_MESSAGE);
    expect(reportAvailabilityMessage(409, "restore_replay_pending", false)).toBeNull();
    expect(reportAvailabilityMessage(409, "restore_gate_busy", false)).toBeNull();
  });

  it("keeps unrelated conflicts distinct", () => {
    expect(reportAvailabilityMessage(409, "hub_version_conflict", false)).toBeNull();
    expect(reportAvailabilityMessage(409, "private_source", false)).toBeNull();
    expect(reportAvailabilityMessage(410, "file_blocked", false)).toBeNull();
    expect(reportAvailabilityMessage(503, null, false)).toBeNull();
    expect(reportAvailabilityMessage(503, "security_store_unavailable", false)).toBeNull();
    expect(reportAvailabilityMessage(401, null, true)).toBeNull();
    expect(reportAvailabilityMessage(403, null, false)).toBeNull();
  });

  it.each([
    [503, "restore_replay_pending", 7, 7],
    [503, "restore_replay_pending", 6.2, 7],
    [503, "restore_replay_pending", null, 5],
    [503, "restore_replay_pending", 0, 5],
    [503, "restore_replay_pending", -3, 5],
    [503, "restore_replay_pending", Number.NaN, 5],
    [503, "restore_replay_pending", Number.POSITIVE_INFINITY, 5],
    [503, "restore_gate_busy", 7, 7],
    [503, "restore_gate_busy", null, 1],
    [503, "restore_gate_busy", 0, 1],
  ] as const)("retry delay for %s %s with %s → %s", (status, code, header, expected) => {
    expect(reportRetryDelaySeconds(status, code, header)).toBe(expected);
  });

  it("offers no retry for terminal or unrelated failures", () => {
    expect(reportRetryDelaySeconds(404, null, 7)).toBeNull();
    expect(reportRetryDelaySeconds(410, null, 7)).toBeNull();
    expect(reportRetryDelaySeconds(503, null, 7)).toBeNull();
    expect(reportRetryDelaySeconds(409, "hub_version_conflict", 7)).toBeNull();
  });

  it.each([
    ["7", 7],
    [" 7 ", 7],
    ["0", 0],
    [null, null],
    ["", null],
    ["-1", null],
    ["1.5", null],
    ["Wed, 21 Oct 2026 07:28:00 GMT", null],
    ["7s", null],
    ["٧", null],
  ] as const)("Retry-After %j parses as %s", (header, expected) => {
    expect(retryAfterHeaderSeconds(header)).toBe(expected);
  });

  it("reads a structured or bare detail code", () => {
    expect(errorDetailCode({ code: "restore_gate_busy", message: "x" })).toBe("restore_gate_busy");
    expect(errorDetailCode("file_blocked")).toBe("file_blocked");
    expect(errorDetailCode({ code: 7 })).toBeNull();
    expect(errorDetailCode(undefined)).toBeNull();
  });
});

// Twin vectors: Android ReportAvailabilityTest.kt
// `recoveryFrameDelaySecondsVectors` ↔ iOS ReportAvailabilityTests.swift
// `testRecoveryFrameDelaySecondsVectors`.
describe("stream recovery floors", () => {
  it("reads only the two exact frame codes, with a positive delay or the fallback", () => {
    expect(recoveryFrameDelaySeconds('{"code":"restore_replay_pending","retry_after_seconds":5}')).toBe(5);
    expect(recoveryFrameDelaySeconds('{"code":"restore_gate_busy","retry_after_seconds":1}')).toBe(1);
    expect(recoveryFrameDelaySeconds('{"code":"restore_replay_pending","retry_after_seconds":7.2}')).toBe(8);
    expect(recoveryFrameDelaySeconds('{"code":"restore_replay_pending"}')).toBe(5);
    expect(recoveryFrameDelaySeconds('{"code":"restore_gate_busy","retry_after_seconds":0}')).toBe(1);
    expect(recoveryFrameDelaySeconds('{"code":"restore_gate_busy","retry_after_seconds":-3}')).toBe(1);
    expect(recoveryFrameDelaySeconds('{"code":"restore_gate_busy","retry_after_seconds":"9"}')).toBe(1);
    expect(recoveryFrameDelaySeconds('{"code":"private_source","retry_after_seconds":5}')).toBeNull();
    expect(recoveryFrameDelaySeconds("not json")).toBeNull();
    expect(recoveryFrameDelaySeconds("null")).toBeNull();
  });

  it("reads a ticket refusal's floor only for the exact recovery and busy 503s", () => {
    const replay = { code: "restore_replay_pending", message: "m" };
    const busy = { code: "restore_gate_busy", message: "m" };
    expect(recoveryRefusalDelaySeconds({ status: 503, detail: replay, retryAfterSeconds: 7 })).toBe(7);
    expect(recoveryRefusalDelaySeconds({ status: 503, detail: replay })).toBe(5);
    expect(recoveryRefusalDelaySeconds({ status: 503, detail: busy })).toBe(1);
    expect(recoveryRefusalDelaySeconds({ status: 409, detail: replay })).toBeNull();
    expect(recoveryRefusalDelaySeconds({ status: 409, detail: { code: "private_source" } })).toBeNull();
    expect(recoveryRefusalDelaySeconds({ status: 401, detail: replay })).toBeNull();
  });
});
