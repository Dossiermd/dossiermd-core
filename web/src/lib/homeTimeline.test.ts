import { describe, expect, it } from "vitest";
import { diffSignals, type SignalInput } from "./signals";
import {
  AHEAD_DAYS,
  autoLookback,
  buildTimeline,
  LANE_CAP,
  pastDaysFor,
  type Lookback,
} from "./homeTimeline";
import type { CalendarEvent, LabPanel, Member, Supplement } from "./types";

// The home timeline draws what the signal sweep found, WHEN it found it. A wrong onset or a
// cleared finding drawn as still open would tell someone their record says something it doesn't,
// so the dates below are the contract, not incidental.

const NOW = "2026-03-15";
const DAY = 86_400_000;
const t = (daysAgo: number) => new Date(new Date(`${NOW}T12:00:00`).getTime() - daysAgo * DAY);
const iso = (daysAgo: number) => t(daysAgo).toISOString();
const day = (daysAgo: number) => iso(daysAgo).slice(0, 10);

const ADA = { id: "p1", display_name: "Ada" } as Member;
const BEN = { id: "p2", display_name: "Ben" } as Member;

function base(over: Partial<SignalInput> = {}): SignalInput {
  return { members: [ADA, BEN], now: NOW, ...over };
}

// Measurement findings now come only from the complete SERVER summary of the current window, which
// cannot be replayed into an earlier day (signals.ts inputAsOf), so "when did it start / clear"
// is exercised on a finding that is dated by its own rows: a flagged lab panel, cleared when a
// newer normal panel of the same type supersedes it.
function labPanel(id: string, daysAgo: number, flag: "high" | "normal"): LabPanel {
  return {
    id, member_id: "p1", panel_type: "lipid", panel_name: "Lipid panel", collected_on: day(daysAgo),
    results: [{ id: `${id}-r`, analyte: "LDL", flag, value: 4, unit: "mmol/L", ref_low: 0, ref_high: 3 }],
  } as unknown as LabPanel;
}

function event(over: Partial<CalendarEvent>): CalendarEvent {
  return {
    id: "e1",
    member_id: "p1",
    record_id: null,
    event_type: "appointment",
    scheduled_for: day(3),
    scheduled_time: null,
    status: "scheduled",
    completed_on: null,
    recurrence_interval: null,
    recurrence_unit: null,
    recurrence_weekdays: null,
    recurrence_until: null,
    recurrence_count: null,
    reminder_days_before: 1,
    title: "Cardiology",
    notes: null,
    location: null,
    metric_type: null,
    custom_metric: null,
    questionnaire_key: null,
    created_at: iso(60),
    ...over,
  } as CalendarEvent;
}

function course(over: Partial<Supplement>): Supplement {
  return {
    id: "s1",
    member_id: "p1",
    active: true,
    kind: "medication",
    name: "Amoxicillin",
    frequency: "daily",
    is_course: true,
    course_complete: false,
    days_remaining: 4,
    started_on: day(6),
    ended_on: day(-4),
    adherence_30d: null,
    doses_today: 0,
    target_per_day: 1,
    taken_today: false,
    schedule: null,
    reminder_times: [],
    exclude_from_processing: false,
    ...over,
  } as Supplement;
}

function timeline(input: SignalInput, lookback: Lookback = 7, selfId?: string) {
  const { current, resolved } = diffSignals(input, lookback);
  return buildTimeline(input, { today: NOW, lookback, current, resolved, selfId });
}

const allMarkers = (tl: ReturnType<typeof timeline>) =>
  [...tl.lanes, ...tl.overflow].flatMap((l) => l.markers);

describe("buildTimeline — the window", () => {
  it("always shows three weeks back and three weeks ahead, and more back when asked", () => {
    expect(pastDaysFor(7)).toBe(21);
    expect(pastDaysFor(30)).toBe(30);
    expect(pastDaysFor(90)).toBe(90);
    const tl = timeline(base());
    expect(tl.from).toBe(day(21));
    expect(tl.to).toBe(day(-AHEAD_DAYS));
    expect(tl.today).toBe(NOW);
  });
});

describe("buildTimeline — findings", () => {
  it("starts a new finding on the day the sweep first raised it and runs it to today", () => {
    // A flagged panel collected 2 days ago is a finding from that day, still open today.
    const tl = timeline(base({ labPanels: [labPanel("l1", 2, "high")] }));
    const flag = allMarkers(tl).find((m) => m.signalId === "lab:l1");
    expect(flag?.kind).toBe("flag");
    expect(flag?.start).toBe(day(2));
    expect(flag?.end).toBe(NOW);
  });

  it("draws an overdue appointment from its due date to today", () => {
    const tl = timeline(base({ events: [event({ scheduled_for: day(3) })] }));
    const overdue = allMarkers(tl).find((m) => m.kind === "overdue");
    expect(overdue?.start).toBe(day(3));
    expect(overdue?.end).toBe(NOW);
    expect(overdue?.label).toBe("Cardiology was due 3 days ago");
  });

  it("ends a finding that cleared up where it cleared, not at today", () => {
    // Flagged before the window opened (40 days ago), superseded 10 days ago: it was open at the
    // start of the 30-day window and cleared inside it.
    const labPanels = [labPanel("old", 40, "high"), labPanel("new", 10, "normal")];
    const tl = timeline(base({ labPanels }), 30);
    const cleared = allMarkers(tl).find((m) => m.kind === "cleared");
    expect(cleared).toBeDefined();
    expect(cleared!.end! < NOW).toBe(true);
    expect(cleared!.start >= tl.from).toBe(true);
  });

  it("never draws an informational item as a finding", () => {
    // An appointment in two days is an `upcoming:` info signal — it belongs ahead, not flagged.
    const tl = timeline(base({ events: [event({ scheduled_for: day(-2) })] }));
    expect(allMarkers(tl).some((m) => m.kind === "flag" || m.kind === "overdue")).toBe(false);
  });
});

describe("buildTimeline — ahead of today", () => {
  it("places appointments in the next three weeks and nothing beyond", () => {
    const tl = timeline(
      base({
        events: [
          event({ id: "soon", scheduled_for: day(-5), title: "Dentist" }),
          event({ id: "far", scheduled_for: day(-(AHEAD_DAYS + 3)), title: "Annual review" }),
        ],
      }),
    );
    const upcoming = allMarkers(tl).filter((m) => m.kind === "upcoming");
    expect(upcoming.map((m) => m.label)).toEqual(["Dentist"]);
    expect(upcoming[0].start).toBe(day(-5));
  });

  it("leaves self-log reminders off the line — they recur daily and would bury everything", () => {
    const tl = timeline(base({ events: [event({ event_type: "measurement", scheduled_for: day(-1) })] }));
    expect(allMarkers(tl)).toHaveLength(0);
  });

  it("draws a finite course as a bar to its last day", () => {
    const tl = timeline(base({ supplements: [course({})] }));
    const bar = allMarkers(tl).find((m) => m.kind === "course");
    expect(bar?.start).toBe(day(6));
    expect(bar?.end).toBe(day(-4));
    expect(bar?.label).toBe("Amoxicillin");
    expect(bar?.to).toBe("/medications/p1?item=s1");
  });
});

describe("buildTimeline — lanes", () => {
  it("gives each person with something a lane, most pressing first, and names who is quiet", () => {
    const tl = timeline(
      base({
        members: [ADA, BEN, { id: "p3", display_name: "Cy" } as Member],
        events: [
          event({ id: "a", member_id: "p1", scheduled_for: day(-5), title: "Dentist" }),
          event({ id: "b", member_id: "p2", scheduled_for: day(3) }),
        ],
      }),
    );
    expect(tl.mode).toBe("people");
    expect(tl.lanes.map((l) => l.label)).toEqual(["Ben", "Ada"]);
    expect(tl.lanes[0].worst).toBe("attention");
    expect(tl.lanes[0].needs).toBe(1);
    expect(tl.quiet).toEqual(["Cy"]);
  });

  it("labels the signed-in person's lane You", () => {
    const tl = timeline(base({ events: [event({ member_id: "p1", scheduled_for: day(3) })] }), 7, "p1");
    expect(tl.lanes[0].label).toBe("You");
  });

  it(`caps the lanes at ${LANE_CAP} and keeps the rest one click away`, () => {
    const members = Array.from({ length: 8 }, (_, i) => ({ id: `m${i}`, display_name: `P${i}` }) as Member);
    const events = members.map((m, i) => event({ id: `e${i}`, member_id: m.id, scheduled_for: day(3) }));
    const tl = timeline(base({ members, events }));
    expect(tl.lanes).toHaveLength(LANE_CAP);
    expect(tl.overflow).toHaveLength(2);
    expect(tl.markerCount).toBe(8);
  });

  it("splits a one-person record by kind of record instead of by person", () => {
    const tl = timeline(
      base({
        members: [ADA],
        events: [event({ scheduled_for: day(3) }), event({ id: "d", scheduled_for: day(-5), title: "Dentist" })],
        supplements: [course({})],
      }),
    );
    expect(tl.mode).toBe("domains");
    expect(tl.lanes.map((l) => l.key)).toEqual(["regimen", "appointments"]);
    expect(tl.lanes.map((l) => l.label)).toEqual(["Regimen", "Appointments"]);
    // Empty kinds collapse into one line rather than drawing empty rows.
    expect(tl.quiet).toEqual(["Readings", "Labs"]);
  });
});

describe("autoLookback", () => {
  it("stays on 7 days when something is flagged now", () => {
    expect(autoLookback(base({ events: [event({ scheduled_for: day(3) })] }), NOW)).toBe(7);
  });

  it("stays on 7 days when there is nothing to show anywhere", () => {
    expect(autoLookback(base(), NOW)).toBe(7);
  });

  it("reaches back to the narrowest window that holds something that cleared", () => {
    // Flagged 35 days ago and superseded by a normal panel 20 days ago: by a week ago it had
    // already cleared, so only the 30-day look-back holds it.
    const labPanels = [labPanel("old", 35, "high"), labPanel("new", 20, "normal")];
    expect(autoLookback(base({ labPanels }), NOW)).toBe(30);
  });
});
