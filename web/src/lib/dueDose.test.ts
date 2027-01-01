import { expect, it } from "vitest";
import { demoSupplements } from "../../.storybook/withApp";
import { legacySchedule } from "./doseSchedule";
import { openReminder } from "./dueDose";
import type { ReminderNotification } from "./types";

const item = { ...demoSupplements[0], schedule: { ...legacySchedule("daily", "2026-06-01", ["08:00"]), tz: "Asia/Kathmandu" } };
const note = (id: string, patch: Partial<ReminderNotification> = {}) => ({
  id, kind: "reminder", event_type: "supplement", supplement_id: item.id, member_id: item.member_id,
  due_on: "2026-06-23", scheduled_time: "08:00", ...patch,
}) as ReminderNotification;
// 00:05 on 23 June in Kathmandu.
const now = new Date("2026-06-22T18:20:00Z");

it("a dose answers today's earliest open reminder for that person's item", () => {
  expect(openReminder(item, [
    note("evening", { scheduled_time: "20:00" }),
    note("yesterday", { due_on: "2026-06-22" }),
    note("other item", { supplement_id: "other", scheduled_time: "06:00" }),
    note("other person", { member_id: "other", scheduled_time: "06:00" }),
    note("not a dose", { event_type: "appointment", scheduled_time: "06:00" }),
    note("morning"),
  ], now)?.id).toBe("morning");
  expect(openReminder(item, [note("yesterday", { due_on: "2026-06-22" })], now)).toBeUndefined();
});
