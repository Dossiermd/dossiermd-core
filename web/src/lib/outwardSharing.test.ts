/** Pins the outward-sharing copy byte-for-byte to the fixture's `copy` block (twin of Android
 *  `OutwardSharingTest.kt` and iOS `OutwardSharingTests.swift`). */
import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/outward_sharing_v1.json";
import * as copy from "./outwardSharing";

const { server_key_prompt: serverKeyPrompt, ...strings } = fixture.copy;

describe("outward sharing copy", () => {
  it("matches every string in the fixture, and only those", () => {
    for (const [key, text] of Object.entries(strings)) {
      expect((copy as unknown as Record<string, unknown>)[key], key).toBe(text);
    }
    expect(copy.SERVER_KEY_PROMPT).toEqual(serverKeyPrompt);
  });

  it("fills each placeholder once", () => {
    expect(copy.asOfLine("5 Dec 2026, 09:30")).toBe("As of 5 Dec 2026, 09:30");
    expect(copy.snapshotNote("5 Dec 2026")).toBe(strings.SNAPSHOT_NOTE.replace("{date}", "5 Dec 2026"));
    expect(copy.scheduleNotPrepared("dr@example.com")).toBe(strings.SCHEDULE_NOT_PREPARED.replace("{recipient}", "dr@example.com"));
    expect(copy.scheduleSkipped("dr@example.com")).toBe(strings.SCHEDULE_SKIPPED.replace("{recipient}", "dr@example.com"));
    expect(copy.emergencyStale("1 Dec")).toBe(strings.EMERGENCY_STALE.replace("{date}", "1 Dec"));
    expect(copy.emergencyNoneContact("Alex")).toBe(strings.EMERGENCY_NONE_CONTACT.replace("{owner}", "Alex"));
    expect(copy.emergencyReleasedNote("1 Dec")).toBe(strings.EMERGENCY_RELEASED_NOTE.replace("{date}", "1 Dec"));
    expect(copy.filesHeading(1)).toBe(strings.FILES_HEADING_ONE);
    expect(copy.safetyCodeContactHint("Smith family")).toBe(copy.SAFETY_CODE_CONTACT_HINT.replace("{family}", "Smith family"));
    expect(copy.emergencyReviewRequired("Alex")).toBe(copy.EMERGENCY_REVIEW_REQUIRED.replace("{person}", "Alex"));
    expect(copy.filesHeading(3)).toBe(strings.FILES_HEADING_MANY.replace("{count}", "3"));
  });

  it("names the sealed schedule statuses and nothing else", () => {
    expect(copy.sealedScheduleStatus("not_prepared", "a@b.c")).toBe(copy.scheduleNotPrepared("a@b.c"));
    expect(copy.sealedScheduleStatus("skipped_not_prepared", "a@b.c")).toBe(copy.scheduleSkipped("a@b.c"));
    expect(copy.sealedScheduleStatus("reseal_required", "a@b.c")).toBe(copy.RESEAL_REQUIRED);
    expect(copy.sealedScheduleStatus("sent", "a@b.c")).toBeNull();
    expect(copy.sealedScheduleStatus(null, "a@b.c")).toBeNull();
  });

  it("says none, stale or nothing about an emergency copy", () => {
    const now = Date.parse("2026-12-10T00:00:00Z");
    const fmt = (iso: string) => iso.slice(0, 10);
    expect(copy.emergencyCopyLine(null, fmt, now)).toBe(copy.EMERGENCY_NONE_OWNER);
    expect(copy.emergencyCopyLine("2026-12-09T00:00:00Z", fmt, now)).toBeNull();
    expect(copy.emergencyCopyLine("2026-12-01T00:00:00Z", fmt, now)).toBe(copy.emergencyStale("2026-12-01"));
  });
});

describe("copy the client lanes added (not yet in the fixture)", () => {
  // Byte-identical on Android `ui/OutwardSharing.kt` and iOS `UI/OutwardSharing.swift`.
  it("pins each string", () => {
    expect(copy.OUTWARD_SCOPE_MISMATCH).toBe(
      "DossierMD answered for something other than what you chose, so nothing was shared. Try again.",
    );
    expect(copy.EMERGENCY_PREPARE_ACTION).toBe("Prepare emergency copy");
    expect(copy.FAMILY_KEYS_LOCKED).toBe("This device can't unlock this family's keys right now.");
  });
});

describe("safety code and emergency approval copy", () => {
  it("pins each string to the spec's wording", () => {
    expect(copy.SAFETY_CODE_LABEL).toBe("Safety code");
    expect(copy.SAFETY_CODE_OWN_HINT).toBe(
      "Your family's safety code. Read it to a family you set up emergency access with, so they can check it matches what they see.",
    );
    expect(copy.SAFETY_CODE_CONTACT_HINT).toBe(
      "{family}'s safety code. Ask them to read you theirs. If it doesn't match, don't save.",
    );
    expect(copy.EMERGENCY_REVIEW_REQUIRED).toBe(
      "Emergency access for {person} needs your review before a copy can be prepared.",
    );
    expect(copy.EMERGENCY_REVIEW_ACTION).toBe("Review");
    expect(copy.EMERGENCY_SETTINGS_MISMATCH).toBe(
      "The saved settings don't match what you entered. Nothing was prepared. Try again.",
    );
    expect(copy.EMERGENCY_COPY_NOT_PREPARED).toBe(
      "Emergency access was saved, but its emergency copy isn't prepared yet. It will be tried again while you're signed in.",
    );
  });
});
