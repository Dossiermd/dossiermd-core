import { calendarEventPath } from "@/lib/calendarRoutes";
import { regimenItemPath } from "@/lib/linkedItem";
import { eventTypeLabel } from "@/lib/schedule";
import {
  APPOINTMENT_TYPES,
  diffSignals,
  inputAsOf,
  shiftDate,
  sweepSignals,
  type Signal,
  type SignalDomain,
  type SignalInput,
  type SignalSeverity,
} from "@/lib/signals";

/**
 * The home timeline ("Everyone, over time"): the signal sweep laid out on a date axis, one lane
 * per person — or, for a one-person record, one lane per kind of record.
 *
 * Nothing here is a new judgement. Every finding is one the sweep (lib/signals.ts) already makes;
 * this only answers WHEN, by replaying the sweep as of each past day (`inputAsOf`) and noting the
 * first and last day a finding was raised. So a bar that starts on the 24th means the record,
 * read as it stood on the 24th, first said so then — not a guess at clinical onset.
 *
 * What changed and the timeline must never disagree, so the page feeds this the SAME
 * `diffSignals` result it counts from: a finding is drawn as cleared exactly when it is counted
 * as cleared.
 *
 * Pure: no queries, no React. Web-only by the user's decision.
 */

export type Lookback = 7 | 30 | 90;
export const LOOKBACKS: readonly Lookback[] = [7, 30, 90];

/** The least history the line shows, whatever the look-back — a week alone is too thin to read
 *  a trend's start against. */
export const MIN_PAST_DAYS = 21;
/** How far ahead the line reaches. */
export const AHEAD_DAYS = 21;
/** The most lanes drawn before the rest fold into "Show everyone". */
export const LANE_CAP = 6;
/** Below this many markers the line is mostly empty axis — the page says it in a sentence instead. */
export const MIN_TIMELINE_MARKERS = 3;

export type MarkerKind = "flag" | "overdue" | "cleared" | "upcoming" | "course";
export type LaneDomain = "readings" | "regimen" | "labs" | "appointments";

export interface TimelineMarker {
  id: string;
  kind: MarkerKind;
  /** The sweep's own sentence (or the event's / course's name). */
  label: string;
  /** ISO day the marker starts. */
  start: string;
  /** ISO day a bar ends (a finding still open ends today). Absent for a single day. */
  end?: string;
  severity?: SignalSeverity;
  memberId: string;
  domain: LaneDomain | null;
  /** The finding this marker draws, so the page can link it to its card. */
  signalId?: string;
  to?: string;
}

export interface TimelineLane {
  key: string;
  label: string;
  memberId?: string;
  markers: TimelineMarker[];
  /** The worst severity still open in the lane (null when nothing is). */
  worst: SignalSeverity | null;
  /** Open findings that need someone (urgent + attention). */
  needs: number;
  /** Open findings to keep an eye on. */
  watch: number;
}

export interface Timeline {
  mode: "people" | "domains";
  from: string;
  today: string;
  to: string;
  lookback: Lookback;
  lanes: TimelineLane[];
  /** Lanes with something, past the cap. */
  overflow: TimelineLane[];
  /** Lanes with nothing in the window, by label ("Cy", or "Labs"). */
  quiet: string[];
  markerCount: number;
}

const FLAG_SEVERITIES: ReadonlySet<SignalSeverity> = new Set(["urgent", "attention", "watch"]);
/** A finding worth drawing as a flag: not an "info" reminder, not a "good" trend. */
export const isFlag = (s: Signal): boolean => FLAG_SEVERITIES.has(s.severity);

const RANK: Record<SignalSeverity, number> = { urgent: 0, attention: 1, watch: 2, info: 3, good: 4 };

const DOMAIN_ORDER: readonly LaneDomain[] = ["readings", "regimen", "labs", "appointments"];
export const DOMAIN_LABEL: Record<LaneDomain, string> = {
  readings: "Readings",
  regimen: "Regimen",
  labs: "Labs",
  appointments: "Appointments",
};
const SIGNAL_DOMAIN: Record<SignalDomain, LaneDomain | null> = {
  measurements: "readings",
  regimen: "regimen",
  labs: "labs",
  calendar: "appointments",
  reminders: "appointments",
  documents: null,
};

export function pastDaysFor(lookback: Lookback): number {
  return Math.max(MIN_PAST_DAYS, lookback);
}

const later = (a: string, b: string) => (a > b ? a : b);
const earlier = (a: string, b: string) => (a < b ? a : b);

/** Days between two ISO days (b − a). */
function daysBetween(a: string, b: string): number {
  return Math.round((new Date(`${b}T00:00:00`).getTime() - new Date(`${a}T00:00:00`).getTime()) / 86_400_000);
}

/** Sample days from `from` to `today`, `today` always included. */
function sampleDays(from: string, today: string, step: number): string[] {
  const out: string[] = [];
  for (let d = from; d < today; d = shiftDate(d, step)) out.push(d);
  out.push(today);
  return out;
}

/**
 * The first and last sampled day each finding was raised, replaying the sweep as of each day.
 * Daily up to a month back; every third day beyond, which keeps a 90-day look-back to ~30 sweeps
 * (each is the same pure pass the home already runs once).
 */
function flagSpans(
  input: SignalInput,
  from: string,
  today: string,
): { spans: Map<string, { first: string; last: string }>; step: number } {
  const step = daysBetween(from, today) > 30 ? 3 : 1;
  const spans = new Map<string, { first: string; last: string }>();
  for (const d of sampleDays(from, today, step)) {
    for (const s of sweepSignals(inputAsOf(input, d))) {
      if (!isFlag(s)) continue;
      const span = spans.get(s.id);
      if (span) span.last = d;
      else spans.set(s.id, { first: d, last: d });
    }
  }
  return { spans, step };
}

function flagMarker(
  s: Signal,
  kind: MarkerKind,
  start: string,
  end: string,
): TimelineMarker {
  return {
    id: s.id,
    kind,
    label: s.headline,
    start,
    end,
    severity: s.severity,
    memberId: s.memberId,
    domain: SIGNAL_DOMAIN[s.domain],
    signalId: s.id,
    to: s.action?.to,
  };
}

function laneOf(key: string, label: string, markers: TimelineMarker[], memberId?: string): TimelineLane {
  const open = markers.filter((m) => (m.kind === "flag" || m.kind === "overdue") && m.severity);
  const worst = open.reduce<SignalSeverity | null>(
    (w, m) => (w == null || RANK[m.severity!] < RANK[w] ? m.severity! : w),
    null,
  );
  return {
    key,
    label,
    memberId,
    markers: [...markers].sort((a, b) => (a.start < b.start ? -1 : a.start > b.start ? 1 : 0)),
    worst,
    needs: open.filter((m) => m.severity === "urgent" || m.severity === "attention").length,
    watch: open.filter((m) => m.severity === "watch").length,
  };
}

export function buildTimeline(
  input: SignalInput,
  opts: {
    today: string;
    lookback: Lookback;
    /** `diffSignals(input, lookback)` — the same result What changed counts from. */
    current: Signal[];
    resolved: Signal[];
    /** The signed-in person's member id, whose lane reads "You". */
    selfId?: string;
  },
): Timeline {
  const { today, lookback, current, resolved, selfId } = opts;
  const from = shiftDate(today, -pastDaysFor(lookback));
  const to = shiftDate(today, AHEAD_DAYS);
  const { spans, step } = flagSpans(input, from, today);

  const markers: TimelineMarker[] = [];

  for (const s of current) {
    if (!isFlag(s)) continue;
    // An overdue appointment's bar is the time it has been overdue: from its due date.
    const overdue = s.id.startsWith("event:");
    const raised = overdue ? s.at : spans.get(s.id)?.first;
    markers.push(flagMarker(s, overdue ? "overdue" : "flag", later(raised ?? today, from), today));
  }

  for (const s of resolved) {
    const span = spans.get(s.id);
    if (!span) continue;
    markers.push(
      flagMarker(s, "cleared", later(span.first, from), earlier(shiftDate(span.last, step), today)),
    );
  }

  for (const e of input.events ?? []) {
    if (e.status !== "scheduled" || !APPOINTMENT_TYPES.includes(e.event_type)) continue;
    if (e.scheduled_for < today || e.scheduled_for > to) continue;
    markers.push({
      id: `event:${e.id}`,
      kind: "upcoming",
      label: e.title || eventTypeLabel(e.event_type),
      start: e.scheduled_for,
      memberId: e.member_id,
      domain: "appointments",
      to: calendarEventPath(e.id),
    });
  }

  for (const s of input.supplements ?? []) {
    if (!s.active || s.course_complete || !s.ended_on) continue;
    if (s.ended_on < today || s.ended_on > to) continue;
    markers.push({
      id: `course:${s.id}`,
      kind: "course",
      label: s.name,
      start: later(s.started_on ?? from, from),
      end: s.ended_on,
      memberId: s.member_id,
      domain: "regimen",
      to: regimenItemPath(s),
    });
  }

  const base = { from, today, to, lookback, markerCount: markers.length };

  if (input.members.length <= 1) {
    const lanes: TimelineLane[] = [];
    const quiet: string[] = [];
    for (const d of DOMAIN_ORDER) {
      const mine = markers.filter((m) => m.domain === d);
      if (mine.length) lanes.push(laneOf(d, DOMAIN_LABEL[d], mine));
      else quiet.push(DOMAIN_LABEL[d]);
    }
    return { ...base, mode: "domains", lanes, overflow: [], quiet };
  }

  const all = input.members.map((m, i) => ({
    i,
    lane: laneOf(
      m.id,
      m.id === selfId ? "You" : m.display_name,
      markers.filter((x) => x.memberId === m.id),
      m.id,
    ),
  }));
  const busy = all
    .filter((x) => x.lane.markers.length > 0)
    .sort(
      (a, b) =>
        (a.lane.worst ? RANK[a.lane.worst] : 9) - (b.lane.worst ? RANK[b.lane.worst] : 9) ||
        b.lane.needs - a.lane.needs ||
        b.lane.markers.length - a.lane.markers.length ||
        a.i - b.i,
    )
    .map((x) => x.lane);
  return {
    ...base,
    mode: "people",
    lanes: busy.slice(0, LANE_CAP),
    overflow: busy.slice(LANE_CAP),
    quiet: all.filter((x) => x.lane.markers.length === 0).map((x) => x.lane.label),
  };
}

/**
 * The look-back the line opens on when nobody has picked one: 7 days, unless nothing is flagged
 * now and the only thing worth showing is something that cleared further back — then the
 * narrowest window that holds it. A person can still pick 7 and be told plainly it's empty.
 */
export function autoLookback(input: SignalInput, today: string): Lookback {
  const at = { ...input, now: today };
  if (sweepSignals(at).some(isFlag)) return 7;
  for (const lookback of LOOKBACKS) {
    if (diffSignals(at, lookback).resolved.length > 0) return lookback;
  }
  return 7;
}
