import { describe, expect, it } from "vitest";
import { importLeftOut, importSummary } from "./archiveImport";

// TWIN vectors: Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
describe("importLeftOut", () => {
  it.each([
    [0, 0, null],
    [1, 0, "Left out 1 impossible date."],
    [0, 1, "Left out 1 relationship that contradicts the family tree."],
    [
      2,
      3,
      "Left out 2 impossible dates and 3 relationships that contradict the family tree.",
    ],
  ])("%i dates, %i relationships", (dates, relationships, text) => {
    expect(
      importLeftOut({ life_dates_skipped: dates, relationships_skipped: relationships }),
    ).toBe(text);
  });

  it("names changed schedules and duplicate reminders", () => {
    expect(importLeftOut({ schedule_zones_dropped: 1 })).toBe(
      "1 medication or supplement schedule had an unknown time zone. Check its reminder times.",
    );
    expect(importLeftOut({ schedules_unreadable: 1 })).toBe(
      "1 medication or supplement schedule couldn't be read. Set its times and reminders again.",
    );
    expect(importLeftOut({ life_dates_skipped: 1, duplicate_reminders_off: 1 })).toBe(
      "Left out 1 impossible date. Reminders are off for 1 copied medication or supplement, because this family already gets the same ones.",
    );
    expect(
      importLeftOut({
        schedule_zones_dropped: 2,
        schedules_unreadable: 2,
        duplicate_reminders_off: 2,
      }),
    ).toBe(
      "2 medication or supplement schedules had an unknown time zone. Check their reminder times. 2 medication or supplement schedules couldn't be read. Set their times and reminders again. Reminders are off for 2 copied medications or supplements, because this family already gets the same ones.",
    );
  });

  it("says nothing when the server didn't count them", () => {
    expect(importLeftOut({ members: 3 })).toBeNull();
  });
});

// TWIN vectors: Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
describe("importSummary", () => {
  it("counts what was added and says what was left out", () => {
    expect(importSummary({ members: 1, records: 2 })).toBe("Imported 3 items");
    expect(importSummary({ members: 1, duplicate_reminders_off: 1 })).toBe(
      "Imported 1 item. Reminders are off for 1 copied medication or supplement, because this family already gets the same ones.",
    );
  });

  it("never counts what was left out as an item", () => {
    const counts = {
      life_dates_skipped: 1,
      relationships_skipped: 1,
      schedule_zones_dropped: 1,
      schedules_unreadable: 1,
      duplicate_reminders_off: 1,
      record_document_links_dropped: 1,
      meal_photos_dropped_malware: 1,
      record_explanations_skipped_no_file: 1,
    };
    expect(importSummary(counts)).toMatch(/^Imported 0 items\. Left out 1 impossible date and /);
  });
});
