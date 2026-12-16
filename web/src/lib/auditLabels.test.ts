import { describe, expect, it } from "vitest";
import { humanAuditAction } from "./auditLabels";

describe("humanAuditAction", () => {
  it("maps well-known write actions to patient-friendly labels", () => {
    expect(humanAuditAction("record_create")).toBe("Added a record");
    expect(humanAuditAction("document_create")).toBe("Uploaded a document");
    expect(humanAuditAction("measurement_create")).toBe("Logged a reading");
    expect(humanAuditAction("supplement_log")).toBe("Logged a dose");
    expect(humanAuditAction("event_resolve")).toBe("Marked event done");
  });

  it("fronts a tail verb in the snake_case fallback", () => {
    // Unknown action ending in a verb → verb comes first, rest is the subject.
    expect(humanAuditAction("supplement_reminder_set")).toBe("Set supplement reminder");
    expect(humanAuditAction("foo_bar_update")).toBe("Updated foo bar");
  });

  it("sentence-cases an unknown action without a tail verb", () => {
    expect(humanAuditAction("mystery_thing")).toBe("Mystery thing");
    expect(humanAuditAction("solo")).toBe("Solo");
  });
});
