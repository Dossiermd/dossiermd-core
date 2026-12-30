// Twin vectors: Android ForegroundAdmissionTest.kt ↔ iOS ForegroundAdmissionTests.swift.
import { describe, expect, it } from "vitest";
import { authWaitMessage, retryWaitText, SECURITY_STORE_UNAVAILABLE } from "./authMessages";
import { parseAuthRetry } from "@dossiermd/shared/authRetry";
import {
  exportJobErrorMessage,
  foregroundJobMessage,
  foregroundRetry,
  foregroundRetryFromError,
  foregroundWaitMessage,
  remainingForegroundRetry,
} from "./foregroundAdmission";
import { RESTORE_GATE_BUSY_MESSAGE } from "./reportAvailability";

const NOW = 1792152000;

describe("foreground admission retries", () => {
  it.each(["5", "120"])("keeps busy and unavailable distinct at the same wait %s", (header) => {
    const busy = foregroundRetry(503, "parser_busy", header, null, NOW)!;
    const unavailable = foregroundRetry(503, "parser_unavailable", header, null, NOW)!;
    expect(busy.kind).toBe("busy");
    expect(unavailable.kind).toBe("unavailable");
    expect(busy.wait).toEqual(unavailable.wait);
    const duration = header === "5" ? "5 seconds" : "2 minutes";
    expect(foregroundWaitMessage(busy, "unused")).toBe(`This is busy. Try again in ${duration}.`);
    expect(foregroundWaitMessage(unavailable, "unused")).toBe(`This is temporarily unavailable. Try again in ${duration}.`);
    const remaining = remainingForegroundRetry(unavailable, NOW + 1);
    expect(remaining.kind).toBe("unavailable");
    expect(remaining.code).toBe("parser_unavailable");
    expect(remaining.wait.deadlineEpochSeconds).toBe(unavailable.wait.deadlineEpochSeconds);
  });

  it("treats the catalogue's busy refusal as a busy wait", () => {
    const busy = foregroundRetry(503, "catalogue_busy", "1", null, NOW)!;
    expect(busy.kind).toBe("busy");
    expect(busy.code).toBe("catalogue_busy");
    expect(foregroundWaitMessage(busy, "x")).toBe("This is busy. Try again in 1 second.");
    expect(foregroundRetry(422, "catalogue_busy", "1", null, NOW)).toBeUndefined();
  });

  it("pins the fixed example sentences", () => {
    expect(foregroundWaitMessage(foregroundRetry(503, "kdf_busy", "1", null, NOW)!, "x")).toBe("This is busy. Try again in 1 second.");
    expect(foregroundWaitMessage(foregroundRetry(503, "zip_busy", "120", null, NOW)!, "x")).toBe("This is busy. Try again in 2 minutes.");
    expect(foregroundWaitMessage(foregroundRetry(503, "parser_unavailable", "5", null, NOW)!, "x")).toBe(
      "This is temporarily unavailable. Try again in 5 seconds.",
    );
  });

  it("uses busy 1 s / unavailable 5 s only for an absent or malformed header", () => {
    for (const header of [null, "", "soon", "-3", "1.5"]) {
      expect(foregroundRetry(503, "kdf_busy", header, null, NOW)!.wait.retryAfterSeconds).toBe(1);
      expect(foregroundRetry(503, "parser_unavailable", header, null, NOW)!.wait.retryAfterSeconds).toBe(5);
    }
    // A valid 60-second header is never mistaken for the auth fallback.
    expect(foregroundRetry(503, "kdf_busy", "60", null, NOW)!.wait.retryAfterSeconds).toBe(60);
  });

  it("gives an HTTP-date the same deadline as the equivalent seconds", () => {
    const date = new Date((NOW + 30) * 1000).toUTCString();
    const dated = foregroundRetry(503, "zip_busy", date, new Date(NOW * 1000).toUTCString(), NOW)!;
    const seconds = foregroundRetry(503, "zip_busy", "30", null, NOW)!;
    expect(dated.wait.deadlineEpochSeconds).toBe(seconds.wait.deadlineEpochSeconds);
  });

  it("keeps the prefix on a long wait shown as a date", () => {
    const busy = foregroundRetry(503, "kdf_busy", String(2 * 86400), null, NOW)!;
    expect(foregroundWaitMessage(busy, "1 Oct 2026, 10:00")).toBe("This is busy. Try again after 1 Oct 2026, 10:00.");
    const unavailable = foregroundRetry(503, "parser_unavailable", String(2 * 86400), null, NOW)!;
    expect(foregroundWaitMessage(unavailable, "D")).toBe("This is temporarily unavailable. Try again after D.");
  });

  it("keeps the security-store sentence and its fixed five seconds", () => {
    const store = foregroundRetry(503, "security_store_unavailable", "99", null, NOW)!;
    expect(store.kind).toBe("security_store_unavailable");
    expect(store.wait.retryAfterSeconds).toBe(5);
    expect(foregroundWaitMessage(store, "x")).toBe(SECURITY_STORE_UNAVAILABLE);
  });

  it("maps the exact A6 restore gate onto its own sentence and delay", () => {
    const gate = foregroundRetry(503, "restore_gate_busy", "7", null, NOW)!;
    expect(gate.kind).toBe("busy");
    expect(gate.wait.deadlineEpochSeconds).toBe(NOW + 7);
    expect(foregroundWaitMessage(gate, "x")).toBe(RESTORE_GATE_BUSY_MESSAGE);
    expect(foregroundRetry(503, "restore_gate_busy", "Wed, 21 Oct 2026 07:28:00 GMT", null, NOW)!.wait.retryAfterSeconds).toBe(1);
  });

  it("recognizes nothing else", () => {
    expect(foregroundRetry(503, "something_else", "5", null, NOW)).toBeUndefined();
    expect(foregroundRetry(503, null, "5", null, NOW)).toBeUndefined();
    expect(foregroundRetry(429, "kdf_busy", "5", null, NOW)).toBeUndefined();
    expect(foregroundRetry(409, "extraction_not_ready", "5", null, NOW)).toBeUndefined();
    // An HTML/proxy 503 is not DossierMD's own answer.
    expect(foregroundRetryFromError({ status: 503, detail: { code: "kdf_busy" }, isApiResponse: false }, NOW)).toBeUndefined();
    expect(foregroundRetryFromError({ status: 503, detail: { code: "kdf_busy" }, isApiResponse: true }, NOW)?.kind).toBe("busy");
  });

  it("leaves the auth copy unchanged", () => {
    expect(authWaitMessage(parseAuthRetry("120", null, NOW), "x")).toBe("Too many attempts. Try again in 2 minutes.");
    expect(retryWaitText(parseAuthRetry("7", null, NOW), "x")).toBe("Try again in 7 seconds.");
    expect(parseAuthRetry(null, null, NOW).retryAfterSeconds).toBe(60);
    expect(parseAuthRetry(null, null, NOW, 1).retryAfterSeconds).toBe(1);
  });

  // Twin vectors (Android ForegroundAdmissionTest.kt ↔ iOS ForegroundAdmissionTests.swift).
  it("keeps the KMS busy deadline and copy", () => {
    const retry = foregroundRetry(503, "kms_busy", "120", null, NOW)!;
    expect(retry.kind).toBe("busy");
    expect(foregroundWaitMessage(retry, "unused")).toBe("This is busy. Try again in 2 minutes.");
    expect(remainingForegroundRetry(retry, NOW + 2).wait.deadlineEpochSeconds).toBe(retry.wait.deadlineEpochSeconds);
    const seven = foregroundRetry(503, "kms_busy", "7", null, NOW)!;
    expect(foregroundWaitMessage(seven, "unused")).toBe("This is busy. Try again in 7 seconds.");
    // Re-rendered 2 s after a 7 s receipt: 5 s remain, never 7 again.
    expect(foregroundWaitMessage(remainingForegroundRetry(seven, NOW + 2), "unused")).toBe(
      "This is busy. Try again in 5 seconds.",
    );
    const malformed = foregroundRetry(503, "kms_busy", "soon", null, NOW)!;
    expect(foregroundWaitMessage(malformed, "unused")).toBe("This is busy. Try again in 1 second.");
    expect(foregroundRetry(429, "kms_busy", "7", null, NOW)).toBeUndefined();
    expect(foregroundRetry(503, "kms_unknown", "7", null, NOW)).toBeUndefined();
  });

  it("gives a persisted busy job safe copy without a timer", () => {
    expect(foregroundJobMessage("kms_busy")).toBe("This is busy. Try again shortly.");
    expect(foregroundJobMessage("export_failed")).toBeUndefined();
    expect(foregroundJobMessage(null)).toBeUndefined();
  });

  // Android ForegroundAdmissionTest.kt ↔ iOS ForegroundAdmissionTests.swift.
  it.each([
    ["kms_busy", "This is busy. Try again shortly."],
    ["policy_denied", "This action is no longer available for this family."],
    ["zip_busy", "This is busy. Try again shortly."],
    // An older server stored the sentence: it reads as the same busy copy.
    ["Build is busy. Try again shortly.", "This is busy. Try again shortly."],
    ["export_authorization_changed", "Prepare a new archive."],
    ["recovery_cancelled", "Cancelled during a service restore. Try again."],
    ["archive_invalid", "This archive couldn't be read. Export a new archive and try again."],
    [
      "archive_unsupported",
      "This isn't an archive this version of DossierMD can import. Check you chose a DossierMD archive.",
    ],
    ["archive_too_large", "This archive is too large to import here. Ask your operator to raise the limit."],
    ["archive_source_gone", "The uploaded archive is no longer available. Upload it again."],
    ["export_too_large", "This is too large to prepare in the background. Download it directly, or ask your operator to raise the limit."],
    ["backup_too_large", "This family has more data than one backup can hold. Ask your operator for help."],
    [
      "member_limit_reached",
      "This family has reached its person limit. Remove a person you no longer track, or ask your operator to raise the limit.",
    ],
    [
      "storage_limit_reached",
      "This family has reached its storage limit. Free up space or ask your operator to raise the limit.",
    ],
    ["person_creation_limit", "You have reached today's limit of 20 new people."],
    // Only the quota refusals an import can raise.
    ["user_limit_reached", "This couldn't be completed. Try again."],
    ["Cancelled by recovery.", "This couldn't be completed. Try again."],
    ["export_failed", "This couldn't be completed. Try again."],
    ["RuntimeError: Alex's archive member 3 is corrupt", "This couldn't be completed. Try again."],
    ["", "This couldn't be completed. Try again."],
    [null, "This couldn't be completed. Try again."],
  ])("maps a failed job's stored error %j to fixed copy", (stored, copy) => {
    expect(exportJobErrorMessage(stored)).toBe(copy);
  });
});
