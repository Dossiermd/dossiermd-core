/**
 * Golden vectors for the regimen overlay.
 *
 * Mirrored byte-for-byte in android/app/src/test/java/com/dossiermd/TwinLogicTest.kt and
 * ios/DossierMDTests/TwinLogicTests.swift — if you change a number here, change it there.
 */
import { describe, expect, it } from "vitest";
import { defaultSchedule } from "./doseSchedule";
import {
  buildRegimenLanes,
  dayCell,
  isoDay,
  laneAriaLabel,
  laneDetailFor,
  lanesInView,
  type RegimenInput,
  type RegimenSupplement,
} from "./regimenOverlay";

const WIN = { startMs: dayCell("2026-01-01"), endMs: dayCell("2026-12-31") };
const NOW = dayCell("2026-08-25");

function input(over: Partial<RegimenInput> = {}): RegimenInput {
  return { supplements: [], intakes: [], doses: [], episodes: [], ...over };
}

const LISINOPRIL: RegimenSupplement = {
  id: "s1",
  name: "Lisinopril",
  kind: "medication",
  frequency: "daily",
  active: true,
  started_on: "2026-01-10",
  ended_on: null,
  dose: 10,
  dose_unit: "mg",
  spans: [{ started_on: "2026-01-10", ended_on: null }],
};

describe("dayCell", () => {
  it("round-trips across a DST boundary", () => {
    for (const d of ["2026-03-28", "2026-03-29", "2026-03-30", "2026-10-25"]) {
      expect(isoDay(dayCell(d))).toBe(d);
    }
  });
});

describe("buildRegimenLanes", () => {
  it("draws a medication started today before noon", () => {
    const now = dayCell("2026-07-20") - 3 * 3_600_000;
    const started = { ...LISINOPRIL, started_on: "2026-07-20", spans: [{ started_on: "2026-07-20", ended_on: null }] };
    const lanes = buildRegimenLanes(input({ supplements: [started] }), { startMs: dayCell("2026-06-20"), endMs: now }, { nowMs: now });
    expect(lanes[0].days?.map((d) => d.day)).toEqual([dayCell("2026-07-20")]);
    // A chart that ends on this morning's reading still draws the day.
    const [shown] = lanesInView(lanes, dayCell("2026-06-20"), now);
    expect([shown.days?.[0].day, shown.marks[0].at, shown.spans[0].start]).toEqual([now, now, now]);
    // A logged dose keeps its time: this evening's is not drawn at the morning edge.
    const dose = { ...lanes[0], marks: [{ at: now + 5 * 3_600_000, type: "dose" as const, label: "insulin" }] };
    expect(lanesInView([dose], dayCell("2026-06-20"), now)[0].marks).toEqual(dose.marks);
    expect(lanesInView(lanes, dayCell("2026-06-20"), now - 86_400_000)[0].days?.[0].day).toBe(dayCell("2026-07-20"));
  });

  it("builds one lane per supplement, labelled with its dose", () => {
    const lanes = buildRegimenLanes(input({ supplements: [LISINOPRIL] }), WIN, { nowMs: NOW });
    expect(lanes).toHaveLength(1);
    expect(lanes[0].id).toBe("sup:s1");
    expect(lanes[0].label).toBe("Lisinopril 10 mg");
    expect(lanes[0].kind).toBe("medication");
    expect(lanes[0].approximate).toBe(false);
  });

  it("keeps a stop-then-restart as TWO spans — the reason the span history exists", () => {
    const restarted: RegimenSupplement = {
      ...LISINOPRIL,
      spans: [
        { started_on: "2026-01-10", ended_on: "2026-03-15" },
        { started_on: "2026-08-01", ended_on: null },
      ],
    };
    const lanes = buildRegimenLanes(input({ supplements: [restarted] }), WIN, { nowMs: NOW });
    expect(lanes[0].spans).toHaveLength(2);
    expect(lanes[0].spans[0].end).toBe(dayCell("2026-03-15"));
    expect(lanes[0].spans[1].end).toBeNull();
  });

  it("falls back to the single date pair and flags the lane approximate when spans are absent", () => {
    const legacy: RegimenSupplement = { ...LISINOPRIL, spans: undefined };
    const lanes = buildRegimenLanes(input({ supplements: [legacy] }), WIN, { nowMs: NOW });
    expect(lanes[0].spans).toHaveLength(1);
    expect(lanes[0].approximate).toBe(true);
  });

  it("leaves an open span open and emits a start mark but no stop", () => {
    const lanes = buildRegimenLanes(input({ supplements: [LISINOPRIL] }), WIN, { nowMs: NOW });
    expect(lanes[0].spans[0].end).toBeNull();
    expect(lanes[0].marks.some((m) => m.type === "start")).toBe(true);
    expect(lanes[0].marks.some((m) => m.type === "stop")).toBe(false);
  });

  it("closes an inactive item at its last dose rather than drawing to today", () => {
    const stopped: RegimenSupplement = {
      ...LISINOPRIL,
      active: false,
      ended_on: null,
      spans: [{ started_on: "2026-01-10", ended_on: null }],
    };
    const lanes = buildRegimenLanes(
      input({
        supplements: [stopped],
        intakes: [{ supplement_id: "s1", taken_on: "2026-02-20" }],
      }),
      WIN,
      { nowMs: NOW },
    );
    expect(lanes[0].spans[0].end).toBe(dayCell("2026-02-20"));
    expect(lanes[0].approximate).toBe(true);
  });

  it("excludes private items by default and includes them only on request", () => {
    const priv: RegimenSupplement = {
      ...LISINOPRIL,
      id: "s2",
      name: "Estradiol",
      exclude_from_processing: true,
    };
    expect(buildRegimenLanes(input({ supplements: [priv] }), WIN, { nowMs: NOW })).toHaveLength(0);
    const shown = buildRegimenLanes(input({ supplements: [priv] }), WIN, {
      nowMs: NOW,
      includePrivate: true,
    });
    expect(shown).toHaveLength(1);
    expect(shown[0].isPrivate).toBe(true);
  });

  // TWIN: native TwinLogicTest(s). Family ownership never sets includePrivate.
  it("keeps another person's private chart lanes out for every household role", () => {
    const source = input({ supplements: [{ ...LISINOPRIL, exclude_from_processing: true }] });
    for (const role of ["owner", "admin", "member", "viewer"]) {
      for (const isSelf of [false, true]) {
        const lanes = buildRegimenLanes(source, WIN, { nowMs: NOW, includePrivate: isSelf });
        expect(lanes.length, role).toBe(isSelf ? 1 : 0);
      }
    }
    // The archive is the authorized copy of record, with no live self association.
    expect(buildRegimenLanes(source, WIN, { nowMs: NOW, includePrivate: true })).toHaveLength(1);
  });

  it("marks a missed day incomplete and a met day full", () => {
    const lanes = buildRegimenLanes(
      input({
        supplements: [LISINOPRIL],
        intakes: [
          { supplement_id: "s1", taken_on: "2026-01-10" },
          // 2026-01-11 deliberately missing
          { supplement_id: "s1", taken_on: "2026-01-12" },
        ],
      }),
      { startMs: dayCell("2026-01-10"), endMs: dayCell("2026-01-12") },
      { nowMs: NOW },
    );
    expect((lanes[0].days ?? []).map((d) => d.level)).toEqual(["full", "incomplete", "full"]);
  });

  it("gives a twice-daily day with one dose 'incomplete'", () => {
    const bd: RegimenSupplement = { ...LISINOPRIL, frequency: "twice_daily" };
    const lanes = buildRegimenLanes(
      input({ supplements: [bd], intakes: [{ supplement_id: "s1", taken_on: "2026-01-10" }] }),
      { startMs: dayCell("2026-01-10"), endMs: dayCell("2026-01-10") },
      { nowMs: NOW },
    );
    expect(lanes[0].days?.[0].level).toBe("incomplete");
  });

  it("gives a weekly item per-day cells: its dose day is full or missed, every other day off", () => {
    const monOnly: RegimenSupplement = {
      ...LISINOPRIL,
      id: "w",
      frequency: "weekly",
      schedule: { ...defaultSchedule(null), pattern: "weekdays", weekdays: [0] },
    };
    const lanes = buildRegimenLanes(
      input({ supplements: [monOnly], intakes: [{ supplement_id: "w", taken_on: "2026-01-12" }] }),
      // Mon 2026-01-12 … Tue 2026-01-20
      { startMs: dayCell("2026-01-12"), endMs: dayCell("2026-01-20") },
      { nowMs: NOW },
    );
    expect((lanes[0].days ?? []).map((d) => d.level)).toEqual([
      "full", "off", "off", "off", "off", "off", "off", "incomplete", "off",
    ]);
    expect(laneAriaLabel(lanes)).toContain("1 day missed");
  });

  it("reads a pre-schedule weekly row through legacySchedule — its start date's weekday", () => {
    // started_on 2026-01-10 is a Saturday; no stored schedule (an archive that predates it).
    const weekly: RegimenSupplement = { ...LISINOPRIL, id: "w", frequency: "weekly" };
    const lanes = buildRegimenLanes(
      input({ supplements: [weekly] }),
      { startMs: dayCell("2026-01-10"), endMs: dayCell("2026-01-17") },
      { nowMs: NOW },
    );
    expect((lanes[0].days ?? []).map((d) => d.level)).toEqual([
      "incomplete", "off", "off", "off", "off", "off", "off", "incomplete",
    ]);
  });

  it("gives as_needed NO per-day cells — there is nothing to be adherent to", () => {
    const prn: RegimenSupplement = { ...LISINOPRIL, id: "p", frequency: "as_needed" };
    const stored: RegimenSupplement = {
      ...LISINOPRIL,
      id: "q",
      frequency: "as_needed",
      schedule: { ...defaultSchedule(null), pattern: "as_needed", slots: [] },
    };
    const lanes = buildRegimenLanes(input({ supplements: [prn, stored] }), WIN, { nowMs: NOW });
    expect(lanes.find((l) => l.id === "sup:p")?.days).toBeNull();
    expect(lanes.find((l) => l.id === "sup:q")?.days).toBeNull();
  });

  it("an extra dose on a non-dose day shows as taken, never as a miss", () => {
    const monOnly: RegimenSupplement = {
      ...LISINOPRIL,
      id: "w",
      frequency: "weekly",
      schedule: { ...defaultSchedule(null), pattern: "weekdays", weekdays: [0] },
    };
    const lanes = buildRegimenLanes(
      input({ supplements: [monOnly], intakes: [{ supplement_id: "w", taken_on: "2026-01-13" }] }),
      { startMs: dayCell("2026-01-13"), endMs: dayCell("2026-01-13") },
      { nowMs: NOW },
    );
    expect(lanes[0].days?.[0].level).toBe("full");
  });

  it("drops lanes whose spans never intersect the window", () => {
    const old: RegimenSupplement = {
      ...LISINOPRIL,
      spans: [{ started_on: "2020-01-01", ended_on: "2020-06-01" }],
    };
    expect(buildRegimenLanes(input({ supplements: [old] }), WIN, { nowMs: NOW })).toHaveLength(0);
  });

  it("groups ad-hoc doses into one lane per kind", () => {
    const lanes = buildRegimenLanes(
      input({
        doses: [
          { id: "d1", kind: "insulin", taken_at: "2026-03-01T08:00:00Z" },
          { id: "d2", kind: "insulin", taken_at: "2026-03-01T20:00:00Z" },
          { id: "d3", kind: "inhaler", taken_at: "2026-03-02T09:00:00Z" },
        ],
      }),
      WIN,
      { nowMs: NOW },
    );
    expect(lanes.map((l) => l.id).sort()).toEqual(["dose:inhaler", "dose:insulin"]);
    expect(lanes.find((l) => l.id === "dose:insulin")?.marks).toHaveLength(2);
  });

  it("puts dose changes on their own lane with the note verbatim", () => {
    const lanes = buildRegimenLanes(
      input({
        episodes: [
          {
            id: "e1",
            started_at: "2026-04-01T09:00:00Z",
            kind: "dose_change",
            notes: "Sertraline: 50 mg → 100 mg",
          },
          { id: "e2", started_at: "2026-04-02T09:00:00Z", kind: "migraine", notes: "ignore me" },
        ],
      }),
      WIN,
      { nowMs: NOW },
    );
    expect(lanes).toHaveLength(1);
    expect(lanes[0].id).toBe("changes");
    expect(lanes[0].marks[0].label).toBe("Sertraline: 50 mg → 100 mg");
  });

  it("caps the number of lanes, most-recently-started first", () => {
    const many: RegimenSupplement[] = Array.from({ length: 8 }, (_, i) => ({
      ...LISINOPRIL,
      id: `s${i}`,
      name: `Drug ${i}`,
      dose: null,
      dose_unit: null,
      spans: [{ started_on: `2026-0${i + 1}-01`, ended_on: null }],
    }));
    const lanes = buildRegimenLanes(input({ supplements: many }), WIN, { nowMs: NOW, cap: 5 });
    expect(lanes).toHaveLength(5);
    expect(lanes[0].label).toBe("Drug 7");
    expect(lanes[4].label).toBe("Drug 3");
  });
});

describe("laneDetailFor", () => {
  it("switches to density past 92 visible days", () => {
    expect(laneDetailFor(92)).toBe("dots");
    expect(laneDetailFor(93)).toBe("density");
  });
});

describe("laneAriaLabel", () => {
  it("names each lane and any omission", () => {
    const lanes = buildRegimenLanes(
      input({
        supplements: [LISINOPRIL],
        intakes: [{ supplement_id: "s1", taken_on: "2026-01-10" }],
      }),
      { startMs: dayCell("2026-01-10"), endMs: dayCell("2026-01-11") },
      { nowMs: NOW },
    );
    const label = laneAriaLabel(lanes, 2);
    expect(label).toContain("Lisinopril 10 mg");
    expect(label).toContain("1 day missed");
    expect(label).toContain("2 more not shown");
  });

  it("says so when nothing is overlaid", () => {
    expect(laneAriaLabel([])).toBe("No regimen overlay");
  });
});
