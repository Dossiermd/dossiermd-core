import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { eventChronologicalOrder, isReminderDue, reminderDueOrder, reminderTimeNote } from "./schedule";
import type { CalendarEvent } from "./types";
import { adoptZoneLabel } from "./zoneNote";

// Shared with Android ui/ReminderDueTest.kt and iOS ReminderDueTests.swift.
const fixture = JSON.parse(readFileSync("../tests/fixtures/reminder_due_v1.json", "utf8")) as {
  today: string;
  events: CalendarEvent[];
  chronological: string[];
  buckets: { now: string; due: string[]; upcoming: string[] }[];
  notes: Record<string, string>;
  adopt_zone: { zone: string; label: string };
};
const ids = (events: CalendarEvent[]) => events.map((e) => e.id);

describe("reminder due vectors", () => {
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

  it("notes an untimed reminder today and one whose zone is unknown", () => {
    const notes = fixture.events.map((e) => [e.id, reminderTimeNote(e, fixture.today)]).filter(([, note]) => note);
    expect(Object.fromEntries(notes)).toEqual(fixture.notes);
    expect(adoptZoneLabel(fixture.adopt_zone.zone)).toBe(fixture.adopt_zone.label);
  });
});
