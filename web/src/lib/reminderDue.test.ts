import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { eventChronologicalOrder, isEventOverdue, isReminderDue, isReminderEvent, reminderDueOrder, reminderLapses, reminderTimeNote, showsInReminders } from "./schedule";
import type { CalendarEvent } from "./types";
import { adoptZoneHint, adoptZoneLabel } from "./zoneNote";

// Shared with Android ui/ReminderDueTest.kt and iOS ReminderDueTests.swift.
const fixture = JSON.parse(readFileSync("../tests/fixtures/reminder_due_v1.json", "utf8")) as {
  today: string;
  kinds: (Pick<CalendarEvent, "event_type" | "is_reminder" | "status" | "scheduled_for" | "recurrence_interval"> & { reminder: boolean; listed: boolean; lapses: boolean })[];
  off: (Pick<CalendarEvent, "event_type" | "is_reminder" | "status" | "remind"> & { off: boolean })[];
  events: CalendarEvent[];
  chronological: string[];
  buckets: { now: string; due: string[]; upcoming: string[] }[];
  notes: Record<string, string>;
  adopt_zone: { zone: string; label: string; hint: string };
};
const ids = (events: CalendarEvent[]) => events.map((e) => e.id);

describe("reminder due vectors", () => {
  it.each(fixture.kinds)("$event_type, custom reminder $is_reminder, $status, $scheduled_for", (e) => {
    expect(isReminderEvent(e)).toBe(e.reminder);
    expect(showsInReminders(e, fixture.today)).toBe(e.listed);
    expect(reminderLapses(e)).toBe(e.lapses);
  });

  it("orders events by day, clock time and id", () => {
    expect(ids([...fixture.events].sort(eventChronologicalOrder))).toEqual(fixture.chronological);
    expect(ids([...fixture.events].reverse().sort(eventChronologicalOrder))).toEqual(fixture.chronological);
  });

  it.each(fixture.buckets)("buckets by the due instant at $now", ({ now, due, upcoming }) => {
    const at = Date.parse(now);
    const open = fixture.events.filter((e) => e.status === "scheduled").sort(reminderDueOrder);
    expect(ids(open.filter((e) => isReminderDue(e, at)))).toEqual(due);
    expect(ids(open.filter((e) => !isReminderDue(e, at)))).toEqual(upcoming);
    expect(fixture.events.filter((e) => e.status !== "scheduled" && isReminderDue(e, at))).toEqual([]);
  });

  it.each(fixture.off)("a reminder that is off is never due: $event_type, $status, on $remind", (row) => {
    const event = { ...fixture.events[0], ...row };
    expect(isReminderDue(event, Date.parse("2100-01-01"))).toBe(row.remind !== false && row.status === "scheduled");
  });

  it("calls a reminder overdue only once it is due, wherever its zone is", () => {
    const event = (event_type: string) => ({ id: "x", event_type, status: "scheduled", scheduled_for: "2026-06-21", reminder_due_at: "2026-06-22T03:00:00Z" }) as CalendarEvent;
    expect(isEventOverdue(event("measurement"), Date.parse("2026-06-22T00:00:00Z"))).toBe(false);
    expect(isEventOverdue(event("measurement"), Date.parse("2026-06-22T03:00:00Z"))).toBe(true);
    expect(isEventOverdue(event("appointment"), Date.parse("2026-06-22T00:00:00Z"))).toBe(true);
  });

  it("notes an untimed reminder today and one whose zone is unknown", () => {
    const notes = fixture.events.map((e) => [e.id, reminderTimeNote(e, fixture.today)]).filter(([, note]) => note);
    expect(Object.fromEntries(notes)).toEqual(fixture.notes);
    expect(adoptZoneLabel(fixture.adopt_zone.zone)).toBe(fixture.adopt_zone.label);
    expect(adoptZoneHint(fixture.adopt_zone.zone)).toBe(fixture.adopt_zone.hint);
  });
});
