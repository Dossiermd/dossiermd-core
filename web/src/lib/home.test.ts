import { describe, expect, it } from "vitest";
import { comingUp, homeAnswer, runningLowRows, todayDoses } from "./home";
import type { DoseSchedule } from "./doseSchedule";
import type { CalendarEvent, Supplement } from "./types";

const TODAY = "2026-09-26"; // a Saturday
const SATURDAY = new Date("2026-09-26T12:00:00Z");
const plus = (n: number) => {
  const d = new Date(`${TODAY}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
};

describe("homeAnswer — the one line the home leads with", () => {
  const sources = ["readings"] as const;

  it("counts what needs you, says how much is new, and that nothing is urgent", () => {
    expect(homeAnswer({ needs: 2, fresh: 1, urgent: 0, failed: false, sources, lookback: 7 })).toBe(
      "Two things need you, one of them new this week. Nothing is urgent.",
    );
  });

  it("reads naturally for one thing and for all-new", () => {
    expect(homeAnswer({ needs: 1, fresh: 1, urgent: 0, failed: false, sources, lookback: 7 })).toBe(
      "One thing needs you, new this week. Nothing is urgent.",
    );
    expect(homeAnswer({ needs: 2, fresh: 2, urgent: 0, failed: false, sources, lookback: 30 })).toBe(
      "Two things need you, both new in the last 30 days. Nothing is urgent.",
    );
    expect(homeAnswer({ needs: 3, fresh: 3, urgent: 0, failed: false, sources, lookback: 90 })).toBe(
      "Three things need you, all new in the last 90 days. Nothing is urgent.",
    );
  });

  it("says how many are urgent instead of claiming nothing is", () => {
    expect(homeAnswer({ needs: 3, fresh: 0, urgent: 1, failed: false, sources, lookback: 7 })).toBe(
      "Three things need you. One is urgent.",
    );
  });

  it("never says nothing is urgent when a read failed", () => {
    expect(homeAnswer({ needs: 1, fresh: 0, urgent: 0, failed: true, sources, lookback: 7 })).toBe(
      "One thing needs you. Some records couldn't be checked.",
    );
    expect(homeAnswer({ needs: 0, fresh: 0, urgent: 0, failed: true, sources, lookback: 7 })).toBe(
      "We couldn't check everything just now.",
    );
  });

  it("only calls it clear as far as something was checked", () => {
    expect(homeAnswer({ needs: 0, fresh: 0, urgent: 0, failed: false, sources: [], lookback: 7 })).toBe(
      "Not enough logged to check yet.",
    );
    expect(
      homeAnswer({ needs: 0, fresh: 0, urgent: 0, failed: false, sources: ["labs"], lookback: 7 }),
    ).toBe("Nothing needs you right now. Nothing flagged in lab results from the last 120 days.");
  });

  it("writes large counts as digits", () => {
    expect(homeAnswer({ needs: 12, fresh: 0, urgent: 0, failed: false, sources, lookback: 7 })).toBe(
      "12 things need you. Nothing is urgent.",
    );
  });
});

function event(over: Partial<CalendarEvent>): CalendarEvent {
  return {
    id: "e1",
    member_id: "p1",
    record_id: null,
    event_type: "appointment",
    scheduled_for: TODAY,
    scheduled_time: null,
    status: "scheduled",
    completed_on: null,
    recurrence_interval: null,
    recurrence_unit: null,
    recurrence_weekdays: null,
    recurrence_until: null,
    recurrence_count: null,
    reminder_days_before: 1,
    title: "",
    notes: null,
    location: null,
    metric_type: null,
    custom_metric: null,
    questionnaire_key: null,
    created_at: TODAY,
    ...over,
  } as CalendarEvent;
}

function supplement(over: Partial<Supplement>): Supplement {
  return {
    id: "s1",
    member_id: "p1",
    active: true,
    kind: "supplement",
    name: "Vitamin D",
    frequency: "daily",
    is_course: false,
    course_complete: false,
    days_remaining: null,
    started_on: plus(-30),
    ended_on: null,
    schedule: null,
    reminder_times: [],
    doses_today: 0,
    target_per_day: 1,
    taken_today: false,
    adherence_30d: 0.9,
    exclude_from_processing: false,
    ...over,
  } as Supplement;
}

describe("comingUp — today, this week, later", () => {
  it("keeps today's repeating treatment when last week's was never resolved", () => {
    const weekly = event({
      id: "infusion", event_type: "treatment", scheduled_for: plus(-7), recurrence_interval: 1, recurrence_unit: "week",
    });
    const g = comingUp({ events: [weekly], supplements: [], today: TODAY });
    expect(g.today.map((i) => [i.id, i.date, i.kind])).toEqual([["event:infusion", TODAY, "event"]]);
  });

  it("groups appointments by how soon they are, soonest first", () => {
    const g = comingUp({
      events: [
        event({ id: "later", scheduled_for: plus(12), title: "Cardiology" }),
        // "This week" is the calendar week, Monday to Sunday: from Saturday that is Sunday
        // alone, and Monday's appointment already belongs to "later".
        event({ id: "week", scheduled_for: plus(1), title: "Dentist" }),
        event({ id: "next-week", scheduled_for: plus(2), title: "Optician" }),
        event({ id: "today-late", scheduled_for: TODAY, scheduled_time: "18:00", title: "Physio" }),
        event({ id: "today-early", scheduled_for: TODAY, scheduled_time: "09:00", title: "Bloods" }),
      ],
      supplements: [],
      today: TODAY,
    });
    expect(g.today.map((i) => i.title)).toEqual(["Bloods", "Physio"]);
    expect(g.week.map((i) => i.title)).toEqual(["Dentist"]);
    expect(g.later.map((i) => i.title)).toEqual(["Optician", "Cardiology"]);
    expect(g.week[0].to).toBe("/calendar/week");
  });

  it("shows a self-log reminder today but not on the days after — it repeats", () => {
    const g = comingUp({
      events: [
        event({ id: "bp", event_type: "measurement", scheduled_for: TODAY }),
        event({ id: "bp2", event_type: "measurement", scheduled_for: plus(1) }),
      ],
      supplements: [],
      today: TODAY,
    });
    expect(g.today).toHaveLength(1);
    expect(g.today[0].title).toBe("Measurement reminder");
    expect(g.week).toHaveLength(0);
  });

  it("leaves out what's done, what's past and what's beyond a month", () => {
    const g = comingUp({
      events: [
        event({ id: "done", scheduled_for: plus(2), status: "completed" }),
        event({ id: "past", scheduled_for: plus(-1) }),
        event({ id: "far", scheduled_for: plus(31) }),
      ],
      supplements: [],
      today: TODAY,
    });
    expect([...g.today, ...g.week, ...g.later]).toHaveLength(0);
  });

  it("lists the last day of a course", () => {
    const g = comingUp({
      events: [],
      supplements: [
        supplement({ id: "amox", name: "Amoxicillin", kind: "medication", is_course: true, ended_on: plus(1) }),
        supplement({ id: "over", name: "Old course", is_course: true, ended_on: plus(2), course_complete: true }),
      ],
      today: TODAY,
    });
    expect(g.week.map((i) => [i.title, i.date, i.to])).toEqual([
      ["Amoxicillin finishes", plus(1), "/medications/p1?item=amox"],
    ]);
  });
});

const weekdaysOnly: DoseSchedule = {
  pattern: "weekdays",
  every: 1,
  weekdays: [0, 1, 2, 3, 4],
  month_day: null,
  cycle_on: null,
  cycle_off: null,
  anchor_date: "2026-09-07",
  slots: [{ time: "08:00", label: null }],
  remind: true,
  tz: "Europe/London",
};

describe("todayDoses — the home's dose ring", () => {
  it("counts only what is due today, capping each item at its target", () => {
    const d = todayDoses(
      [
        supplement({ id: "a", name: "Lisinopril", doses_today: 1, target_per_day: 1 }),
        supplement({ id: "b", name: "Omega-3", doses_today: 1, target_per_day: 2 }),
        supplement({ id: "c", name: "Vitamin D", doses_today: 0, target_per_day: 1 }),
        supplement({ id: "d", name: "Extra", doses_today: 3, target_per_day: 1 }),
      ],
      TODAY,
      SATURDAY,
    );
    expect(d.done).toBe(3);
    expect(d.due).toBe(5);
    expect(d.rows.map((r) => [r.item.name, r.state])).toEqual([
      ["Vitamin D", "due"],
      ["Omega-3", "partial"],
      ["Extra", "done"],
      ["Lisinopril", "done"],
    ]);
  });

  it("asks for no more once every dose is taken or skipped, and counts a skipped one as not taken", () => {
    const d = todayDoses(
      [
        supplement({ id: "a", name: "All skipped", doses_today: 0, skipped_today: 1, target_per_day: 1 }),
        supplement({ id: "b", name: "One left", doses_today: 0, skipped_today: 1, target_per_day: 2 }),
        supplement({ id: "c", name: "Both", doses_today: 1, skipped_today: 1, target_per_day: 2 }),
      ],
      TODAY,
      SATURDAY,
    );
    expect(d.rows.map((r) => [r.item.name, r.state])).toEqual([["One left", "partial"], ["All skipped", "skipped"], ["Both", "skipped"]]);
    expect([d.done, d.due]).toEqual([1, 5]);
  });

  it("owes nothing for an item that isn't due today and leaves it out of the ring", () => {
    const d = todayDoses(
      [supplement({ id: "m", name: "Metformin", frequency: "custom", schedule: weekdaysOnly })],
      TODAY,
      SATURDAY,
    );
    expect(d.rows[0].state).toBe("off");
    expect(d.due).toBe(0);
  });

  it("keeps as-needed items out of the ring", () => {
    const prn = supplement({
      id: "prn",
      name: "Ibuprofen",
      frequency: "as_needed",
      schedule: { ...weekdaysOnly, pattern: "as_needed", weekdays: [], slots: [], remind: false },
      target_per_day: null,
    });
    const d = todayDoses([prn], TODAY, SATURDAY);
    expect(d.rows[0].state).toBe("off");
    expect(d.due).toBe(0);
  });

  it("marks a dose taken on a day nothing was owed, without counting it in the ring", () => {
    const prn = supplement({
      id: "prn",
      name: "Ibuprofen",
      frequency: "as_needed",
      schedule: { ...weekdaysOnly, pattern: "as_needed", weekdays: [], slots: [], remind: false },
      target_per_day: null,
      doses_today: 1,
    });
    const skipped = supplement({
      id: "m",
      name: "Metformin",
      frequency: "custom",
      schedule: weekdaysOnly,
      doses_today: 1,
    });
    const untaken = supplement({ ...prn, id: "other", name: "Antacid", doses_today: 0 });
    const d = todayDoses([untaken, skipped, prn], TODAY, SATURDAY);
    expect(d.rows.map((r) => [r.item.name, r.state])).toEqual([
      ["Ibuprofen", "logged"],
      ["Metformin", "logged"],
      ["Antacid", "off"],
    ]);
    expect(d.done).toBe(0);
    expect(d.due).toBe(0);
  });

  it("ignores stopped items and finished courses", () => {
    const d = todayDoses(
      [supplement({ id: "x", active: false }), supplement({ id: "y", course_complete: true })],
      TODAY,
      SATURDAY,
    );
    expect(d.rows).toHaveLength(0);
  });
});

describe("runningLowRows — the doses card's Running low block", () => {
  const supply = (status: string, days_left: number | null, on_hand: number | null) => ({
    unit: "tablet", per_dose: 1, pack_size: 30, warn_days: 7, warn_left: 5, on_hand, status,
    as_needed: false, runs_out_on: null, enough_until: "2026-09-30", days_left, beyond_horizon: false,
    counted_at: null, last_refill_at: null, as_of: TODAY,
  }) as Supplement["supply"];

  it("lists only low and out items, in runningLow order, each labelled name · card line", () => {
    const rows = runningLowRows([
      supplement({ id: "a", name: "Vitamin D", supply: supply("ok", 30, 60) }),
      supplement({ id: "b", name: "Lisinopril", supply: supply("low", 5, 5) }),
      supplement({ id: "c", name: "Metformin", supply: supply("out", 0, 0) }),
      supplement({ id: "d", name: "Omega-3", supply: null }),
      supplement({ id: "e", name: "Private one", exclude_from_processing: true, supply: supply("low", 2, 2) }),
    ]);
    expect(rows.map((r) => [r.item.id, r.label])).toEqual([
      ["c", "Metformin · Out of supply · refill or update the count"],
      ["e", "Private one · Running low · about 2 days left"],
      ["b", "Lisinopril · Running low · about 5 days left"],
    ]);
  });
});
