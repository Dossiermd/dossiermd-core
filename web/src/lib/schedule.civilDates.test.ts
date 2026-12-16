import { afterAll, beforeAll, describe, expect, it } from "vitest";
import type { CalendarEvent } from "./types";

// Literal dates from the server-generated vectors in schedule.test.ts and its native/backend twins.
describe.each([
  {
    zone: "America/Asuncion", skippedMidnight: "2023-10-01",
    anchor: "2023-08-31", end: "2023-11-30", until: "2023-10-31",
    expected: ["2023-08-31", "2023-10-31"], window: ["2023-10-31"],
  },
  {
    zone: "America/Havana", skippedMidnight: "2001-04-01",
    anchor: "2001-02-28", end: "2001-05-31", until: "2001-04-28",
    expected: ["2001-02-28", "2001-04-28"], window: ["2001-04-28"],
  },
])("recurrence civil dates in $zone", ({ zone, skippedMidnight, anchor, end, until, expected, window }) => {
  const originalZone = process.env.TZ;
  let occurrencesInRange: typeof import("./schedule").occurrencesInRange;
  let comingUp: typeof import("./home").comingUp;
  let monthGridCells: typeof import("../components/MonthGrid").monthGridCells;
  let isoOf: typeof import("../components/MonthGrid").isoOf;

  beforeAll(async () => {
    process.env.TZ = zone;
    ({ occurrencesInRange } = await import("./schedule"));
    ({ comingUp } = await import("./home"));
    ({ monthGridCells, isoOf } = await import("../components/MonthGrid"));
  });
  afterAll(() => {
    if (originalZone === undefined) delete process.env.TZ;
    else process.env.TZ = originalZone;
  });

  const event: CalendarEvent = {
    id: "event-1", member_id: "person-1", record_id: null, supplement_id: null,
    treatment_cycle_id: null, document_id: null, external_uid_hash: null,
    event_type: "measurement", scheduled_for: anchor, scheduled_time: null,
    status: "scheduled", completed_on: null, recurrence_interval: 2, recurrence_unit: "month",
    recurrence_weekdays: null, recurrence_until: null, recurrence_count: null,
    reminder_days_before: 1, title: "Synthetic reminder", notes: null, location: null,
    metric_type: null, custom_metric: null, questionnaire_key: null, created_at: anchor,
  };

  it("runs with a midnight that the local Date constructor moves to 01:00", () => {
    // Ensures the regression really exercises the host timezone, including in CI.
    expect(new Date(`${skippedMidnight}T00:00:00`).getHours()).toBe(1);
  });

  it("includes the monthly occurrence on recurrence_until", () => {
    expect(occurrencesInRange({ ...event, recurrence_until: until }, anchor, end)).toEqual(expected);
  });

  it("includes the monthly occurrence in a one-day window", () => {
    expect(occurrencesInRange(event, until, until)).toEqual(window);
  });

  it("keeps the due reminder in Home comingUp's Today list", () => {
    const result = comingUp({ events: [event], supplements: [], today: until });
    expect(result.today.map((item) => ({ id: item.id, date: item.date, kind: item.kind }))).toEqual([
      { id: "event:event-1", date: until, kind: "reminder" },
    ]);
    expect(result.week).toEqual([]);
    expect(result.later).toEqual([]);
  });

  it("keeps the occurrence inside the calendar month's ISO grid bounds", () => {
    const [year, month] = until.split("-").map(Number);
    const cells = monthGridCells(year, month - 1);
    const dates = occurrencesInRange({ ...event, recurrence_until: until }, isoOf(cells[0]), isoOf(cells[cells.length - 1]));
    expect(dates).toEqual(window);
  });

  if (zone === "America/Asuncion") {
    it("includes a yearly occurrence on recurrence_until", () => {
      const yearly = { ...event, scheduled_for: "2022-10-31", recurrence_unit: "year" as const,
        recurrence_interval: 1, recurrence_until: "2023-10-31" };
      expect(occurrencesInRange(yearly, "2022-10-31", "2023-11-30")).toEqual([
        "2022-10-31", "2023-10-31",
      ]);
    });

    it("includes a yearly occurrence in a one-day window", () => {
      const yearly = { ...event, scheduled_for: "2022-10-31", recurrence_unit: "year" as const,
        recurrence_interval: 1 };
      expect(occurrencesInRange(yearly, "2023-10-31", "2023-10-31")).toEqual(["2023-10-31"]);
    });
  }
});
