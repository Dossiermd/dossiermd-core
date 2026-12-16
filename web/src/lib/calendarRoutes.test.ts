import { describe, expect, it } from "vitest";
import { calendarEventPath, calendarPath, calendarReminderPath, remindersPath } from "./calendarRoutes";

describe("calendar person-context routes", () => {
  it("builds canonical member-filtered calendar and reminder URLs", () => {
    expect(calendarPath("person/2")).toBe("/calendar?member=person%2F2");
    expect(remindersPath("person/2")).toBe("/reminders?member=person%2F2");
    expect(calendarPath()).toBe("/calendar");
    expect(remindersPath()).toBe("/reminders");
  });

  it("builds the supported route for a specific event", () => {
    expect(calendarEventPath("event/2")).toBe("/calendar/event%2F2");
  });

  it("prefers a specific event and otherwise keeps the reminder's person", () => {
    expect(calendarReminderPath("event-1", "person-2")).toBe("/calendar/event-1");
    expect(calendarReminderPath(null, "person-2")).toBe("/calendar?member=person-2");
  });
});
