/**
 * Regimen overlay — turns a person's medication / supplement regimen into lanes drawn
 * beneath a measurement chart, so a reading can be read against what was being taken.
 *
 * TWIN: android/app/src/main/java/com/dossiermd/ui/RegimenOverlay.kt
 *     ↔ ios/DossierMD/UI/RegimenOverlay.swift
 * Golden vectors are pinned identically in regimenOverlay.test.ts ↔ TwinLogicTest.kt
 * ↔ DossierMDTests/TwinLogicTests.swift — change one, change all three.
 * Each day's target is `expectedDoses(scheduleOf(s))` from lib/doseSchedule.ts (itself a twin of
 * app/services/dose_schedule.py ↔ ui/DoseSchedule.kt ↔ UI/DoseSchedule.swift), the same
 * per-day expectation the server's `compute_adherence` sums — so a non-dose day is neutral.
 *
 * PURE. No api, no prefs, no providers, no React. The offline archive viewer imports this
 * file by SOURCE (viewer/vite.config.ts aliases @ → ../web/src) and its build HARD-FAILS on
 * a forbidden import (viewer/build/plugins.ts). Keep I/O in lib/useRegimenOverlay.ts.
 *
 * Days are anchored at noon in the display zone (`dayCell`), the same anchor `bucketToPoint`
 * uses for day buckets in lib/rollup.ts, so a lane cell lines up with a day-grain point.
 * Adherence levels come from `adherenceDayLevel`, which compares ISO date STRINGS and is
 * therefore timezone-free.
 *
 * This is DESCRIPTIVE, not inferential. A lane says "this was on the regimen", never "this
 * caused that" — the statistical claim lives in the MedChangeCard interrupted-time-series.
 */
import { type DoseSchedule, scheduleOf } from "@/lib/doseSchedule";
import { adherenceDayLevel, doseTarget, isTaken, underEarlierSchedule } from "@/lib/supplements";
import { civilNoonIso, effectiveTimeZone, isoDateInZone } from "@/lib/utils";

/** Render cap, not a fetch cap — the caller fetches once per member and clips here. */
export const DEFAULT_LANE_CAP = 5;

/**
 * Above this many visible days a per-day cell is sub-pixel, so cells switch to a weekly
 * density bar. The decision is made from the chart's VISIBLE window (which drag-to-zoom
 * changes after the caller rendered), never from the caller's preset.
 */
export const DOT_MAX_DAYS = 92;

const DAY_MS = 86_400_000;

export type LaneKind = "medication" | "supplement" | "dose_log" | "dose_change";
export type LaneLevel = "full" | "incomplete" | "off";
export type LaneMarkType = "start" | "stop" | "change" | "dose";
export type LaneDetail = "dots" | "density";

export type LaneSpan = { start: number; end: number | null };
export type LaneMark = { at: number; type: LaneMarkType; label: string };
export type LaneDay = { day: number; level: LaneLevel };

export type RegimenLane = {
  /** Opaque and stable: "sup:<uuid>" | "dose:<kind>" | "changes". Never a label — this is
   *  what a device preference persists, and a label would put a drug name in localStorage. */
  id: string;
  label: string;
  kind: LaneKind;
  spans: LaneSpan[];
  marks: LaneMark[];
  /** null for an as-needed item — it has no schedule to be adherent to. */
  days: LaneDay[] | null;
  isPrivate: boolean;
  /** True when the spans were inferred from the single mutable date pair rather than read
   *  from recorded history — the UI and the accessible text must say so. */
  approximate: boolean;
};

/** Deliberately narrower than `Supplement`: archive rows carry none of the server-derived
 *  fields (adherence_30d, target_per_day, course_complete…), so the lane math must not
 *  depend on them. */
export type RegimenSupplement = {
  id: string;
  name: string;
  kind?: string | null;
  frequency: string;
  // Absent on archives that predate it — `scheduleOf` then derives it from `frequency` (+
  // `reminder_times`), so never read either field directly.
  schedule?: DoseSchedule | null;
  reminder_times?: string[];
  active?: boolean;
  started_on: string | null;
  ended_on: string | null;
  dose?: number | null;
  dose_unit?: string | null;
  exclude_from_processing?: boolean | null;
  spans?: { started_on: string; ended_on: string | null }[];
  schedule_from?: string | null;
};

export type RegimenIntake = { supplement_id: string; taken_on: string; status?: string | null };
export type RegimenDose = { id: string; kind: string; taken_at: string };
export type RegimenEpisode = {
  id: string;
  started_at: string;
  kind?: string | null;
  notes?: string | null;
};

export type RegimenInput = {
  supplements: RegimenSupplement[];
  intakes: RegimenIntake[];
  doses: RegimenDose[];
  episodes: RegimenEpisode[];
};

export type RegimenWindow = { startMs: number; endMs: number };

export type BuildOptions = {
  /** Fail closed. Only an `is_self` caller passes true; the archive viewer passes true
   *  deliberately, because a copy-of-record that omitted a medication would be lying. */
  includePrivate?: boolean;
  /** Epoch ms of "now". The viewer passes the archive's created_at — an archive must never
   *  draw a lane past the day it was exported. */
  nowMs?: number;
  cap?: number;
};

/** Noon of an ISO date in the display zone. */
export function dayCell(iso: string): number {
  return Date.parse(civilNoonIso(iso.slice(0, 10)));
}

/** The day an instant falls on in the display zone. */
export function isoDay(ms: number): string {
  return isoDateInZone(ms, effectiveTimeZone()) ?? "";
}

/** Lanes for a chart showing [startMs, endMs]: what stands at noon of the first or last shown day is
 *  moved onto the edge when that noon lies past it, so a chart that ends on a morning reading still
 *  draws that day. A logged dose or a change keeps its real time. */
export function lanesInView(lanes: RegimenLane[], startMs: number, endMs: number): RegimenLane[] {
  const first = isoDay(startMs);
  const last = isoDay(endMs);
  const at = (ms: number) =>
    ms > endMs && isoDay(ms) === last ? endMs : ms < startMs && isoDay(ms) === first ? startMs : ms;
  return lanes.map((lane) => ({
    ...lane,
    spans: lane.spans.map((s) => ({ start: at(s.start), end: s.end == null ? null : at(s.end) })),
    marks: lane.marks.map((m) => (m.type === "start" || m.type === "stop" ? { ...m, at: at(m.at) } : m)),
    days: lane.days && lane.days.map((d) => ({ ...d, day: at(d.day) })),
  }));
}

export function laneDetailFor(spanDays: number): LaneDetail {
  return spanDays <= DOT_MAX_DAYS ? "dots" : "density";
}

/** Inclusive ISO day range. Walks UTC midnights, so it is DST-proof by construction. */
function eachDay(fromIso: string, toIso: string): string[] {
  const out: string[] = [];
  let t = Date.parse(`${fromIso}T00:00:00Z`);
  const end = Date.parse(`${toIso}T00:00:00Z`);
  while (t <= end && out.length < 4000) {
    out.push(new Date(t).toISOString().slice(0, 10));
    t += DAY_MS;
  }
  return out;
}

function laneLabel(s: RegimenSupplement): string {
  if (s.dose == null) return s.name;
  return s.dose_unit ? `${s.name} ${s.dose} ${s.dose_unit}` : `${s.name} ${s.dose}`;
}

function spansOf(
  s: RegimenSupplement,
  firstIntake: string | null,
  lastIntake: string | null,
): { spans: LaneSpan[]; approximate: boolean } {
  const recorded = s.spans ?? [];
  let spans: LaneSpan[];
  let approximate: boolean;

  if (recorded.length > 0) {
    spans = recorded.map((sp) => ({
      start: dayCell(sp.started_on),
      end: sp.ended_on ? dayCell(sp.ended_on) : null,
    }));
    approximate = false;
  } else {
    // Rows written before an earlier migration, and archives exported before spans existed.
    const start = s.started_on ?? firstIntake;
    if (!start) return { spans: [], approximate: true };
    spans = [{ start: dayCell(start), end: s.ended_on ? dayCell(s.ended_on) : null }];
    approximate = true;
  }

  // An item that is no longer active must never draw an open-ended bar running to today —
  // that would claim an exposure which stopped. With no recorded end, the last logged dose
  // is the best evidence of when it actually stopped; failing that, close at its own start.
  const last = spans[spans.length - 1];
  if (s.active === false && last && last.end == null) {
    last.end = lastIntake ? dayCell(lastIntake) : last.start;
    approximate = true;
  }

  return { spans, approximate };
}

function overlaps(spans: LaneSpan[], win: RegimenWindow, nowMs: number): boolean {
  // By whole days: a span stands at noon, which a window ending now has not reached every morning.
  const first = isoDay(win.startMs);
  const last = isoDay(win.endMs);
  return spans.some((sp) => {
    const end = sp.end ?? Math.max(nowMs, win.startMs);
    return isoDay(end) >= first && isoDay(sp.start) <= last;
  });
}

/** Sort key: an open lane counts as active now; ties break on the most recent start. */
function activityRank(lane: RegimenLane, nowMs: number): [number, number] {
  const ends = lane.spans.map((s) => s.end ?? nowMs);
  const starts = lane.spans.map((s) => s.start);
  const markAt = lane.marks.map((m) => m.at);
  return [
    Math.max(0, ...ends, ...markAt),
    Math.max(0, ...starts, ...markAt),
  ];
}

export function buildRegimenLanes(
  input: RegimenInput,
  win: RegimenWindow,
  opts: BuildOptions = {},
): RegimenLane[] {
  const { includePrivate = false, nowMs = Date.now(), cap = DEFAULT_LANE_CAP } = opts;
  const todayIso = isoDay(nowMs);

  // Per-supplement, per-day dose counts.
  const counts = new Map<string, Map<string, number>>();
  for (const it of input.intakes.filter(isTaken)) {
    const day = it.taken_on.slice(0, 10);
    const m = counts.get(it.supplement_id) ?? new Map<string, number>();
    m.set(day, (m.get(day) ?? 0) + 1);
    counts.set(it.supplement_id, m);
  }

  const lanes: RegimenLane[] = [];

  for (const s of input.supplements) {
    const isPrivate = !!s.exclude_from_processing;
    if (isPrivate && !includePrivate) continue;

    const dayCounts = counts.get(s.id) ?? new Map<string, number>();
    const intakeDays = [...dayCounts.keys()].sort();
    const firstIntake = intakeDays[0] ?? null;
    const lastIntake = intakeDays[intakeDays.length - 1] ?? null;
    const { spans, approximate } = spansOf(s, firstIntake, lastIntake);
    if (spans.length === 0) continue;
    if (!overlaps(spans, win, nowMs)) continue;

    const label = laneLabel(s);
    const marks: LaneMark[] = [];
    for (const sp of spans) {
      marks.push({ at: sp.start, type: "start", label: `Started ${label}` });
      if (sp.end != null) marks.push({ at: sp.end, type: "stop", label: `Stopped ${label}` });
    }

    // Per-day cells for every scheduled item, each day judged against that day's own
    // expectation (0 on a non-dose day → never a miss). as_needed has no schedule at all.
    const sched = scheduleOf(s, todayIso);
    let days: LaneDay[] | null = null;
    if (sched.pattern !== "as_needed") {
      days = [];
      const effStart = isoDay(spans[0].start);
      const lastEnd = spans[spans.length - 1].end;
      const from = isoDay(Math.max(win.startMs, spans[0].start));
      const to = isoDay(Math.min(win.endMs, nowMs));
      if (from <= to) {
        for (const day of eachDay(from, to)) {
          const inASpan = spans.some(
            (sp) => day >= isoDay(sp.start) && (sp.end == null || day <= isoDay(sp.end)),
          );
          days.push({
            day: dayCell(day),
            level: inASpan && !underEarlierSchedule(s, day)
              ? adherenceDayLevel(day, dayCounts.get(day) ?? 0, {
                  asNeeded: false,
                  target: doseTarget(s, sched, day) ?? 0,
                  effStart,
                  endedOn: lastEnd == null ? null : isoDay(lastEnd),
                  today: todayIso,
                })
              : "off",
          });
        }
      }
    }

    lanes.push({
      id: `sup:${s.id}`,
      label,
      kind: s.kind === "medication" ? "medication" : "supplement",
      spans,
      marks,
      days,
      isPrivate,
      approximate,
    });
  }

  // Ad-hoc doses: one lane per kind. `inhaler` is shipped in all three client pickers even
  // though the schema comment only lists insulin/medication/other, so never hard-code a map.
  const byKind = new Map<string, RegimenDose[]>();
  for (const d of input.doses) {
    const t = Date.parse(d.taken_at);
    if (Number.isNaN(t) || t < win.startMs || t > win.endMs) continue;
    byKind.set(d.kind, [...(byKind.get(d.kind) ?? []), d]);
  }
  for (const [kind, rows] of byKind) {
    lanes.push({
      id: `dose:${kind}`,
      label: kind.charAt(0).toUpperCase() + kind.slice(1),
      kind: "dose_log",
      spans: [],
      marks: rows.map((d) => ({
        at: Date.parse(d.taken_at),
        type: "dose" as const,
        label: kind,
      })),
      days: null,
      isPrivate: false,
      approximate: false,
    });
  }

  // Dose changes get their OWN lane: the episode carries no supplement id, and the drug name
  // exists only inside free-text notes (MedChangeCard builds "Sertraline: 50 mg → 100 mg").
  // Attributing a mark to a drug would mean parsing that string, so show it verbatim instead.
  const changeMarks = input.episodes
    .filter((e) => (e.kind ?? "") === "dose_change")
    .map((e) => ({
      at: Date.parse(e.started_at),
      type: "change" as const,
      label: e.notes ?? "Dose change",
    }))
    .filter((m) => !Number.isNaN(m.at) && m.at >= win.startMs && m.at <= win.endMs);
  if (changeMarks.length > 0) {
    lanes.push({
      id: "changes",
      label: "Dose changes",
      kind: "dose_change",
      spans: [],
      marks: changeMarks,
      days: null,
      isPrivate: false,
      approximate: false,
    });
  }

  // Most-recently-active first, then cap. The cap is a RENDER cap.
  lanes.sort((a, b) => {
    const [ae, as_] = activityRank(a, nowMs);
    const [be, bs] = activityRank(b, nowMs);
    return be - ae || bs - as_;
  });
  return lanes.slice(0, cap);
}

/** The strip's accessible name. Names the lanes AND any omission — a silently capped or
 *  privacy-filtered strip would otherwise misrepresent the regimen. */
export function laneAriaLabel(lanes: RegimenLane[], hidden = 0): string {
  if (lanes.length === 0) return "No regimen overlay";
  const parts = lanes.map((l) => {
    const approx = l.approximate ? ", period approximate" : "";
    if (!l.days) return `${l.label}${approx}`;
    const missed = l.days.filter((d) => d.level === "incomplete").length;
    return `${l.label}${approx}, ${missed} day${missed === 1 ? "" : "s"} missed`;
  });
  const tail = hidden > 0 ? `; ${hidden} more not shown` : "";
  return `Regimen overlay: ${parts.join("; ")}${tail}`;
}
