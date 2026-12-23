import { calendarEventPath } from "@/lib/calendarRoutes";
import { documentName, documentReviewPath } from "@/lib/documents";
import { regimenItemPath } from "@/lib/linkedItem";
import { referenceText, refSourceSuffix, resultValue } from "@/lib/labs";
import {
  bpBandStatus,
  drawableBand,
  type GoodDirection,
  isCumulativeMetric,
  measurementSeriesKey,
  metricGoodDirection,
  seriesLabel,
  trendTone,
} from "@/lib/schedule";
import { eventTypeLabel } from "@/lib/schedule";
import { rangeVerdictLabel } from "@/lib/ranges";
import { bucketToPoint } from "@/lib/rollup";
import type {
  CalendarEvent,
  DocumentMeta,
  LabPanel,
  MeasurementDaily,
  Member,
  MetricRange,
  MetricType,
  ResultFlag,
  SeriesSummary,
  Supplement,
} from "@/lib/types";
import { addDaysIso, effectiveTimeZone, formatDate, formatDateTime, today, zonedIso } from "@/lib/utils";

/**
 * THE signal layer — "what actually matters right now", across every domain and person.
 *
 * The app has excellent per-domain judgement (analyzeSeries, effectiveRange, bpCategory,
 * metricGoodDirection/trendTone, adherence_30d, lab result flags) but it only ever ran
 * one-metric-at-a-time, behind a page + a picker + a disclosure. Nothing ever swept everything
 * and said "this is the bit you should look at." That's what this does: run the existing
 * detectors across the whole record, rank the results, and write a SENTENCE for each.
 *
 * Rules that keep this honest and useful:
 *  - Every signal states a fact with its evidence. No signal is advice, and none of them
 *    diagnose — they point at a number and where to look. (See the medical disclaimer: this is
 *    a record, not a clinician.)
 *  - Silence is a result. When nothing is wrong we say so explicitly (`allClear`) rather than
 *    rendering an empty container — an app that can say "you're fine" is one you can stop
 *    checking. But only as far as `signalCoverage` says anything was actually checked: with
 *    nothing logged (or a failed read) the honest answer is "not enough to say", not "fine".
 *  - Detection is CLIENT-SIDE by necessity: measurement values, supplement names and lab
 *    results are Tier-1 (encrypted), so the server cannot rank them. The Tier-0-only detectors
 *    (overdue events, unreviewed extractions) could also run server-side later for an email
 *    digest without opening the crypto boundary (tracked as an issue).
 *  - Pure functions over already-fetched data: no queries in here, so it's trivially testable
 *    and the caller controls fetching.
 *
 * TWIN: this is destined to be mirrored in Android `ui/Signals.kt` + iOS `Signals.swift` once
 * the shape settles on web (same rule as the other web↔Android↔iOS logic twins in CLAUDE.md).
 */

/** Fixed wording for the coded urgent-reading trigger (never a diagnosis). The strings are mirrored in
 *  Android `HomeDashboard.kt` (blood pressure only; glucose and iOS Home have no such signal) — there
 *  is no `URGENT_READING_COPY` symbol on the other clients. */
export const URGENT_READING_COPY = {
  bp_very_high: "Very high reading (180/120 or above). If you feel unwell, get medical help.",
  glucose_very_low: "Very low reading (below 3.0 mmol/L). If you feel unwell, get medical help.",
} as const;

/** An urgent reading older than this is history, not a prompt (Android mirrors the 48 h rule). */
export const URGENT_MAX_AGE_HOURS = 48;

/** Is the urgent reading recent enough to prompt? Age runs to `Date.now()`, or — when the caller
 *  pins `now` (an ISO day) — to the end of that day in the account zone. */
function urgentReadingIsFresh(observedAt: string, pinnedNow?: string): boolean {
  const observed = new Date(observedAt).getTime();
  if (Number.isNaN(observed)) return false;
  const ref = pinnedNow
    ? new Date(zonedIso(addDaysIso(pinnedNow, 1), "00:00", effectiveTimeZone())).getTime()
    : Date.now();
  return ref - observed <= URGENT_MAX_AGE_HOURS * 3_600_000;
}

export type SignalSeverity = "urgent" | "attention" | "watch" | "good" | "info";

export type SignalDomain =
  | "reminders"
  | "measurements"
  | "regimen"
  | "labs"
  | "documents"
  | "calendar";

export interface Signal {
  /** Stable across renders and reloads — used to dedupe and to mark a signal as seen. */
  id: string;
  severity: SignalSeverity;
  domain: SignalDomain;
  memberId: string;
  memberName: string;
  /** A full sentence, in plain language. This is the whole point — not a label + a number. */
  headline: string;
  /** The number behind the headline, so the claim is checkable. */
  evidence?: string;
  action?: { label: string; to: string };
  /** ISO date of the underlying event — drives the "what changed this week" window. */
  at?: string;
  /** The shape behind the claim, for an inline sparkline. A trend asserted in words and not
   *  drawn is strictly worse than the picture — populated for measurement signals. */
  spark?: number[];
  /** The reference band, so "out of range" can be SHOWN behind the line, not just stated. */
  band?: { low?: number; high?: number };
  /** The headline number on its own, so a hero can typeset it large. */
  value?: string;
  /** Structured supporting rows for signals with no time-series to draw (a lab panel's flagged
   *  analytes, say). Lets the hero show the actual findings instead of a bare sentence. */
  details?: { label: string; value: string; note?: string }[];
  /**
   * A comparable quantity for this signal, so the digest can report CHANGE rather than state.
   *
   * This is the difference between "your glucose is above range (16.3)" — which someone with
   * T1D already knows — and "out of range 68% of the week, up from 41%", which is the thing
   * they can act on. `goodDirection` lets the delta be toned semantically (more time in range
   * is good; more days overdue is bad).
   */
  metric?: { value: number; suffix?: string; goodDirection: GoodDirection };
}

/** How a signal relates to the previous equivalent window — the thing that makes a digest a
 *  digest rather than a status page. */
export type SignalChange = "new" | "ongoing" | "resolved";

export interface ChangedSignal extends Signal {
  change: SignalChange;
  /** Movement in `metric` since the same sweep a window ago — the "up from 41%" clause. */
  delta?: { value: number; label: string; tone: "good" | "bad" | "neutral" };
}

/** Rank order: what a person should look at first. */
const SEVERITY_RANK: Record<SignalSeverity, number> = {
  urgent: 0,
  attention: 1,
  watch: 2,
  info: 3,
  good: 4,
};

export const SEVERITY_LABEL: Record<SignalSeverity, string> = {
  urgent: "Needs attention",
  attention: "Worth a look",
  watch: "Keep an eye on",
  info: "Coming up",
  good: "Going well",
};

/** Everything a sweep needs. All optional so a caller can run a partial sweep. */
export interface SignalInput {
  members: Member[];
  events?: CalendarEvent[];
  /** Day buckets of the same fourteen days. Drawing input only (sparklines); never a verdict. */
  dailyReadings?: MeasurementDaily[];
  ranges?: MetricRange[];
  /** Complete server summaries of the CURRENT fourteen account days, every person and series. */
  measurementSummaries?: SeriesSummary[];
  /** The same for the preceding, disjoint fourteen account days — what "What changed" compares. */
  previousMeasurementSummaries?: SeriesSummary[];
  supplements?: Supplement[];
  labPanels?: LabPanel[];
  documents?: DocumentMeta[];
  /** Automatic extraction may be unavailable on this plan; manual lab entry remains available. */
  extractionAvailable?: boolean;
  /** Defaults to today; injectable so tests and the digest can pin a date. */
  now?: string;
}

const dayDiff = (a: string, b: string): number =>
  Math.round((new Date(`${a}T00:00:00`).getTime() - new Date(`${b}T00:00:00`).getTime()) / 86400000);


/** "Steps" takes a plural verb, "Heart rate" a singular one — without this, headlines read
 *  "Steps is trending down". Heuristic on the label, since metric names are user-visible text. */
const verbFor = (label: string): "is" | "are" =>
  /[^s]s$/i.test(label.trim()) ? "are" : "is";

/** Big numbers (step counts) read absurd with a decimal; small ones (HRV, glucose) need it. */
const tidy = (n: number): string =>
  Math.abs(n) >= 100 ? String(Math.round(n)) : String(Math.round(n * 10) / 10);

/** Time-in-range thresholds. Below WATCH is worth mentioning; below ATTENTION is "more often
 *  than not". Deliberately forgiving — a band is a guide, and nobody sits inside one always. */
const OUT_OF_RANGE_WATCH = 85;
const OUT_OF_RANGE_ATTENTION = 50;

/** Movement below this many percentage points is sampling noise, not a change worth reporting. */
const DELTA_NOISE_POINTS = 5;

/** A measurement series thinner than this is too thin to say anything about. */
export const MIN_SERIES_READINGS = 3;

/** Only lab panels collected this recently are actionable. */
export const LAB_WINDOW_DAYS = 120;

/** How far back the sweep fetches measurements (lib/useSignals.ts). Lives here so the coverage
 *  sentence names the same window the fetch uses. */
export const MEASUREMENT_WINDOW_DAYS = 14;

/** Event types that count as real appointments for the overdue/upcoming detectors. Daily
 *  self-log nudges (measurement/supplement/sleep/journal) roll themselves forward and are noise,
 *  and a missed fitness class is not a missed visit. A custom "other" event counts unless the person
 *  made it as a reminder.
 *  TWIN: app/services/digest.py `appointment_sql` (the caregiver overview and both digests). */
const APPOINTMENT_TYPES: readonly string[] = [
  "appointment", "test", "screening", "vaccination", "treatment", "review",
];

export function isAppointment(e: Pick<CalendarEvent, "event_type" | "is_reminder">): boolean {
  return APPOINTMENT_TYPES.includes(e.event_type) || (e.event_type === "other" && !e.is_reminder);
}

// ── detectors ────────────────────────────────────────────────────────────────────────────────
// Each returns Signals for one domain. Adding a domain = one function + a call in sweepSignals.

/** Scheduled things whose date has passed and that nobody resolved. */
export function overdueEvents(input: SignalInput, name: (id: string) => string): Signal[] {
  const now = input.now ?? today();
  const out: Signal[] = [];
  for (const e of input.events ?? []) {
    if (e.status !== "scheduled" || e.scheduled_for >= now) continue;
    const late = dayDiff(now, e.scheduled_for);
    // Daily self-log nudges (measurement/supplement/sleep/journal) roll themselves forward and
    // are noise here — only appointments count as overdue.
    if (!isAppointment(e)) continue;
    if (late < 1) continue;
    out.push({
      id: `event:${e.id}`,
      severity: late >= 30 ? "urgent" : "attention",
      domain: "reminders",
      memberId: e.member_id,
      memberName: name(e.member_id),
      headline: `${e.title || eventTypeLabel(e.event_type)} was due ${
        late === 1 ? "yesterday" : `${late} days ago`
      }`,
      evidence: `Scheduled for ${formatDate(e.scheduled_for)}`,
      action: { label: "Open", to: calendarEventPath(e.id) },
      at: e.scheduled_for,
    });
  }
  return out;
}

/** Appointments and tests landing in the next week. */
export function upcomingEvents(input: SignalInput, name: (id: string) => string): Signal[] {
  const now = input.now ?? today();
  const out: Signal[] = [];
  for (const e of input.events ?? []) {
    if (e.status !== "scheduled" || e.scheduled_for < now) continue;
    if (!isAppointment(e)) continue;
    const inDays = dayDiff(e.scheduled_for, now);
    if (inDays > 7) continue;
    out.push({
      id: `upcoming:${e.id}`,
      severity: "info",
      domain: "calendar",
      memberId: e.member_id,
      memberName: name(e.member_id),
      headline: `${e.title || eventTypeLabel(e.event_type)} ${
        inDays === 0 ? "is today" : inDays === 1 ? "is tomorrow" : `in ${inDays} days`
      }`,
      evidence: [formatDate(e.scheduled_for), e.location].filter(Boolean).join(" · "),
      action: { label: "Details", to: calendarEventPath(e.id) },
      at: e.scheduled_for,
    });
  }
  return out;
}

/**
 * Per measurement series — judged ONLY from the complete server summaries of the
 * current fourteen account days (`measurementSummaries`). The out-of-range share, the
 * blood-pressure category, the window trend and every band are the response's, under its
 * server-resolved policy (personal → eligible condition → general — including the CGM target
 * for a person with diabetes). The day buckets are drawing input only (`spark`); they
 * never supply a verdict, a share or a trend. No summary → no measurement verdict.
 */
export function measurementSignals(input: SignalInput, name: (id: string) => string): Signal[] {
  const out: Signal[] = [];
  const sparks = new Map<string, number[]>();
  for (const d of [...(input.dailyReadings ?? [])].sort((a, b) => a.day.localeCompare(b.day))) {
    const point = bucketToPoint(d, isCumulativeMetric(d.metric_type, d.custom_metric));
    if (!point) continue;
    const key = `${d.member_id}|${measurementSeriesKey({ metric_type: d.metric_type, custom_metric: d.custom_metric ?? null })}|${d.metric_type === "other" ? (d.unit ?? "") : ""}`;
    const line = sparks.get(key);
    if (line) line.push(point.value);
    else sparks.set(key, [point.value]);
  }

  for (const s of input.measurementSummaries ?? []) {
    if (s.complete !== true || s.policy_version !== 1 || s.canonical_version !== 1 || !s.member_id) continue;
    const memberId = s.member_id;
    const metric = s.metric_type as MetricType;
    const custom = s.custom_metric ?? null;
    const seriesKey = measurementSeriesKey({ metric_type: metric, custom_metric: custom });
    const key = `${memberId}|${seriesKey}|${metric === "other" ? (s.unit ?? "") : ""}`;
    const signalSeriesKey = metric === "other" ? `${seriesKey}:${JSON.stringify(s.unit ?? "")}` : seriesKey;
    const label = seriesLabel(seriesKey);
    const unit = s.unit ? ` ${s.unit}` : "";
    const latestAt = s.latest?.measured_at ?? s.end ?? undefined;
    const at = latestAt?.slice(0, 10);
    const excluded = s.excluded_unconvertible ?? 0;
    if (excluded) {
      out.push({ id: `excluded:${key}`, severity: "info", domain: "measurements", memberId, memberName: name(memberId),
        headline: s.latest_observation_excluded ? `${label} latest unavailable` : `${excluded} readings excluded from calculations`,
        evidence: `${excluded} excluded · Unit needs review — excluded from calculations`, at });
    }
    // A coded urgent LATEST reading (fixed safety limits, kept regardless of any range): fixed,
    // non-diagnostic wording. The server computes `urgency` over the 14-day window's latest reading,
    // so it can be up to 13 days old: the prompt is shown only while that reading is at most
    // URGENT_MAX_AGE_HOURS old, and its date-time (account zone/format) is always in the evidence.
    if (s.urgency && urgentReadingIsFresh(s.urgency.observed_at, input.now)) {
      out.push({ id: `urgent:${memberId}:${s.urgency.trigger}`, severity: "urgent", domain: "measurements", memberId,
        memberName: name(memberId), headline: URGENT_READING_COPY[s.urgency.trigger],
        evidence: `latest ${tidy(s.urgency.value ?? 0)}${s.urgency.value2 != null ? `/${tidy(s.urgency.value2)}` : ""}${unit} · ${formatDateTime(s.urgency.observed_at)}`,
        action: { label: "See the chart", to: `/measurements?member=${memberId}&metric=${encodeURIComponent(seriesKey)}` },
        at: s.urgency.observed_at.slice(0, 10) });
    }
    if (s.n < MIN_SERIES_READINGS || s.analytics_tier !== "full") continue; // too thin to say anything
    const band = drawableBand(s.resolved_range);
    const bandProp = band.low != null || band.high != null ? { low: band.low, high: band.high } : undefined;
    const spark = sparks.get(key) ?? [];
    const action = { label: "See the chart", to: `/measurements?member=${memberId}&metric=${encodeURIComponent(seriesKey)}` };

    // Blood pressure: a verdict ONLY against the person's own, COMPLETE paired range (systolic and
    // diastolic edges, `resolved_range` is personal-only), judged on the server's window means and
    // worded in range terms — never "normal" and never a hypertension stage. No range of their own
    // → no signal here (the very-high urgency above still applies).
    if (metric === "blood_pressure") {
      const meanVerdict = (s.verdicts ?? []).some((v) => v.basis === "window_mean");
      const paired = band.low != null && band.high != null && band.value2Low != null && band.value2High != null;
      if (paired && meanVerdict && s.mean != null && s.value2?.mean != null) {
        const sys = Math.round(s.mean);
        const dia = Math.round(s.value2.mean);
        const verdict = bpBandStatus(s.mean, s.value2.mean, s.resolved_range);
        const latest = s.latest;
        if (verdict) {
          const outside = verdict !== "normal";
          out.push({
            id: `bp:${memberId}`,
            severity: outside ? "attention" : "good",
            domain: "measurements",
            memberId,
            memberName: name(memberId),
            headline: `Blood pressure has been ${rangeVerdictLabel(verdict).toLowerCase()}`,
            evidence: `${s.n} readings · 14-day average ${sys}/${dia}${latest ? ` · latest ${latest.value}/${latest.value2 ?? "—"}` : ""}`,
            value: `${sys}/${dia}`,
            ...(s.percentages?.within != null
              ? { metric: { value: Math.round(s.percentages.within), suffix: "% in range", goodDirection: "higher" as const } }
              : {}),
            spark,
            band: bandProp,
            action: { label: "See the chart", to: `/measurements?member=${memberId}&metric=blood_pressure` },
            at,
          });
        }
      }
      continue;
    }

    // How OFTEN is this series out of its server-resolved target, over the whole window?
    const within = s.percentages ? Math.round(s.percentages.within) : null;
    if (within != null && within < OUT_OF_RANGE_WATCH) {
      const above = s.percentages!.above;
      const below = s.percentages!.below;
      const dir = above > below ? "above" : below > above ? "below" : "outside";
      const often = within < OUT_OF_RANGE_ATTENTION;
      out.push({
        id: `oor:${memberId}:${signalSeriesKey}`,
        severity: often ? "attention" : "watch",
        domain: "measurements",
        memberId,
        memberName: name(memberId),
        headline: often
          ? `${label} ${verbFor(label)} out of range more often than not`
          : `${label} ${verbFor(label)} regularly ${dir} your range`,
        evidence: `${s.n} readings · ${(s.resolved_range?.label ?? "your range").toLowerCase()} ${band.low ?? "–"}–${band.high ?? "–"}${unit}${s.latest ? ` · latest ${tidy(s.latest.value)}${unit}` : ""}`,
        value: `${within}% in range`,
        metric: { value: within, suffix: "% in range", goodDirection: "higher" },
        spark,
        band: bandProp,
        action,
        at,
      });
      continue;
    }

    // Drifting the wrong way while still inside the target → a "watch", from the server trend.
    const trend = s.trend;
    const mean = s.daily_totals ? s.daily_totals.mean : s.mean;
    if (trend && Math.abs(trend.delta) > 0.001 && mean != null) {
      const dir = trend.delta > 0 ? "up" : "down";
      const tone = trendTone(metricGoodDirection(metric, custom), dir);
      const magnitude = Math.abs(trend.delta);
      const relative = mean !== 0 ? magnitude / Math.abs(mean) : 0;
      if (relative >= 0.05 && (tone === "bad" || tone === "good")) {
        const good = tone === "good";
        out.push({
          id: `${good ? "trend-good" : "trend"}:${memberId}:${signalSeriesKey}`,
          severity: good ? "good" : "watch",
          domain: "measurements",
          memberId,
          memberName: name(memberId),
          headline: good ? `${label} ${verbFor(label)} moving in the right direction` : `${label} ${verbFor(label)} trending ${dir}`,
          evidence: `${tidy(magnitude)}${unit} ${dir} on the earlier half of the 14 days${good || s.percentages?.within == null ? "" : " · still in range"}`,
          value: `${tidy(mean)}${unit}`,
          spark,
          band: bandProp,
          action,
          at,
        });
      }
    }
  }
  return out;
}

/** Adherence that has slipped, and courses about to end. Uses the server-derived fields. */
export function regimenSignals(input: SignalInput, name: (id: string) => string): Signal[] {
  const out: Signal[] = [];
  for (const s of input.supplements ?? []) {
    if (!s.active || s.course_complete) continue;
    const regimenPath = regimenItemPath(s);

    if (s.is_course && s.days_remaining != null && s.days_remaining <= 2) {
      out.push({
        id: `course:${s.id}`,
        severity: "info",
        domain: "regimen",
        memberId: s.member_id,
        memberName: name(s.member_id),
        headline:
          s.days_remaining === 0
            ? `${s.name} finishes today`
            : `${s.name} finishes in ${s.days_remaining} day${s.days_remaining === 1 ? "" : "s"}`,
        evidence: s.ended_on ? `Last day ${formatDate(s.ended_on)}` : undefined,
        action: { label: "Open", to: regimenPath },
      });
    }

    // adherence_30d is null for as-needed items (nothing to be adherent to) AND for a
    // scheduled regimen the server declined to score for want of history. Neither can
    // be "missed", so this one guard is correct for both — but they are NOT the same state,
    // and anything that RENDERS the null has to tell them apart (see lib/supplements.ts).
    if (s.adherence_30d != null && s.adherence_30d < 0.7) {
      const pct = Math.round(s.adherence_30d * 100);
      out.push({
        id: `adherence:${s.id}`,
        severity: s.adherence_30d < 0.5 ? "attention" : "watch",
        domain: "regimen",
        memberId: s.member_id,
        memberName: name(s.member_id),
        headline: `${s.name} is being missed more often than not`,
        evidence: `${pct}% of expected doses logged in the last 30 days`,
        action: { label: "Review", to: regimenPath },
      });
    }
  }
  return out;
}

/** Result flags that mean "not normal". Mirrors ResultFlag in the generated contract — note
 *  criticals are split low/high, and `indeterminate` is deliberately NOT abnormal. */
const ABNORMAL_FLAGS: ResultFlag[] = ["low", "high", "critical_low", "critical_high", "abnormal"];

/** Abnormal analytes on recent panels. One signal per panel, not per analyte — don't spam. */
export function labSignals(input: SignalInput, name: (id: string) => string): Signal[] {
  const now = input.now ?? today();
  const out: Signal[] = [];

  // One signal per person per PANEL TYPE, newest first. Someone with a quarterly blood count
  // otherwise gets the same headline repeated once per panel, which buries everything else —
  // the repeat isn't new information, it's the same finding still true.
  const newestByType = new Map<string, LabPanel>();
  for (const p of input.labPanels ?? []) {
    if (dayDiff(now, p.collected_on) > LAB_WINDOW_DAYS) continue; // only recent panels are actionable
    const key = `${p.member_id}|${p.panel_type}`;
    const seen = newestByType.get(key);
    if (!seen || p.collected_on > seen.collected_on) newestByType.set(key, p);
  }

  for (const p of newestByType.values()) {
    const flagged = p.results.filter((r) => ABNORMAL_FLAGS.includes(r.flag));
    if (flagged.length === 0) continue;
    const critical = flagged.some((r) => r.flag === "critical_low" || r.flag === "critical_high");
    out.push({
      id: `lab:${p.id}`,
      severity: critical ? "urgent" : "attention",
      domain: "labs",
      memberId: p.member_id,
      memberName: name(p.member_id),
      headline: `${flagged.length} result${flagged.length === 1 ? "" : "s"} outside the reference range on ${
        p.panel_name || p.panel_type
      }`,
      evidence: `${p.lab_name ? `${p.lab_name} · ` : ""}${formatDate(p.collected_on)}`,
      // The actual out-of-range analytes, so a hero can show the findings rather than restate
      // the headline. Value + reference range is what a person would look for anyway.
      details: flagged.slice(0, 4).map((r) => ({
        label: r.analyte,
        value: resultValue(r),
        note:
          r.ref_low != null || r.ref_high != null
            ? `ref ${referenceText(r)}${refSourceSuffix(r.ref_source)}`
            : (r.ref_text ?? undefined),
      })),
      action: { label: "Open panel", to: `/labs?member=${p.member_id}&panel=${p.id}` },
      at: p.collected_on,
    });
  }
  return out;
}

/** Documents the parser read but nobody has reviewed yet — data sitting one tap from being
 *  useful. One row per document, so "Review" opens THAT document's review rather than a list. */
export function documentSignals(input: SignalInput, name: (id: string) => string): Signal[] {
  return (input.documents ?? [])
    .filter((d) => d.parse_status === "parsed" && d.extracted_count > 0 && !d.extraction_reviewed_at)
    .map((d) => ({
      id: `extract:${d.id}`,
      severity: "info",
      domain: "documents",
      memberId: d.member_id,
      memberName: name(d.member_id),
      headline: input.extractionAvailable === false
        ? "You can add lab results from this document by hand"
        : `${d.extracted_count} reading${d.extracted_count === 1 ? " found in a document is" : "s found in a document are"} waiting for you to confirm`,
      evidence: documentName(d),
      action: input.extractionAvailable === false
        ? { label: "Add lab results", to: `/documents/${encodeURIComponent(d.id)}` }
        : { label: "Review", to: documentReviewPath(d.id, d.member_id) },
      at: d.created_at?.slice(0, 10),
    }) satisfies Signal);
}

// ── the sweep ────────────────────────────────────────────────────────────────────────────────

/** Run every detector and rank the result. This is the one entry point callers use. */
export function sweepSignals(input: SignalInput): Signal[] {
  const nameOf = new Map(input.members.map((m) => [m.id, m.display_name]));
  const name = (id: string) => nameOf.get(id) ?? "Someone";

  const all = [
    ...overdueEvents(input, name),
    ...labSignals(input, name),
    ...measurementSignals(input, name),
    ...regimenSignals(input, name),
    ...upcomingEvents(input, name),
    ...documentSignals(input, name),
  ];

  return all.sort((a, b) => {
    const s = SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity];
    if (s !== 0) return s;
    // Within a severity: most recent underlying event first, then stable by id.
    if (a.at && b.at && a.at !== b.at) return a.at < b.at ? 1 : -1;
    return a.id < b.id ? -1 : 1;
  });
}

/** True when nothing needs the user — the "you're fine" case, which we state out loud. */
export function allClear(signals: Signal[]): boolean {
  return !signals.some((s) => s.severity === "urgent" || s.severity === "attention");
}

// ── coverage ─────────────────────────────────────────────────────────────────────────────────

/** A kind of record the sweep could actually judge. */
export type CoverageSource = "readings" | "labs" | "regimen" | "appointments";

export interface SignalCoverage {
  /** Every source checked for anyone, in COVERAGE_ORDER. Empty = nothing to check. */
  sources: CoverageSource[];
  /** The same, per person. Every member in the input has an entry (possibly empty). */
  byMember: Record<string, CoverageSource[]>;
}

const COVERAGE_ORDER: readonly CoverageSource[] = ["readings", "labs", "regimen", "appointments"];

const COVERAGE_LABEL: Record<CoverageSource, string> = {
  readings: `readings from the last ${MEASUREMENT_WINDOW_DAYS} days`,
  labs: `lab results from the last ${LAB_WINDOW_DAYS} days`,
  regimen: "medication and supplement adherence",
  appointments: "scheduled appointments",
};

/**
 * What the sweep could actually CHECK — the honest half of "nothing needs you".
 *
 * An empty sweep used to be reported as "everything tracked is where it should be", including
 * on an account with nothing logged and for series too thin for any detector to judge. Coverage
 * uses the detectors' own thresholds (MIN_SERIES_READINGS, LAB_WINDOW_DAYS, adherence_30d,
 * isAppointment), so "nothing flagged in X" only names what really was looked at. It names
 * sources and never counts readings: the measurement payload is max_points-decimated, so any
 * count would be a payload size, not how much was logged.
 */
export function signalCoverage(input: SignalInput, todayIso: string): SignalCoverage {
  const found = new Map<string, Set<CoverageSource>>();
  const add = (memberId: string, source: CoverageSource) => {
    const set = found.get(memberId) ?? new Set<CoverageSource>();
    set.add(source);
    found.set(memberId, set);
  };

  // Readings were checked where a complete summary held enough of them.
  for (const s of input.measurementSummaries ?? []) {
    if (s.complete === true && s.member_id && s.n >= MIN_SERIES_READINGS && s.analytics_tier === "full") add(s.member_id, "readings");
  }
  for (const p of input.labPanels ?? []) {
    if (dayDiff(todayIso, p.collected_on) <= LAB_WINDOW_DAYS) add(p.member_id, "labs");
  }
  for (const s of input.supplements ?? []) {
    // adherence_30d is null for as-needed items — the detector has nothing to judge there.
    if (s.active && !s.course_complete && s.adherence_30d != null) add(s.member_id, "regimen");
  }
  for (const e of input.events ?? []) {
    if (e.status === "scheduled" && isAppointment(e)) {
      add(e.member_id, "appointments");
    }
  }

  const ordered = (set: ReadonlySet<CoverageSource>) => COVERAGE_ORDER.filter((s) => set.has(s));
  const byMember: Record<string, CoverageSource[]> = {};
  for (const m of input.members) byMember[m.id] = [];
  const everyone = new Set<CoverageSource>();
  for (const [memberId, set] of found) {
    byMember[memberId] = ordered(set);
    for (const s of set) everyone.add(s);
  }
  return { sources: ordered(everyone), byMember };
}

/** "a", "a and b", "a, b and c" — the plain-English list the reassurance copy is written in. */
export function joinPhrases(parts: readonly string[]): string {
  if (parts.length <= 1) return parts[0] ?? "";
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

/** The checked sources as a phrase: "readings from the last 90 days and lab results from …". */
export function coverageSummary(sources: readonly CoverageSource[]): string {
  return joinPhrases(sources.map((s) => COVERAGE_LABEL[s]));
}

/** Shift a sweep back in time: drop everything that hadn't happened yet, and move `now`.
 *  This is what lets the digest say "new" and "cleared up" rather than just listing state, and
 *  what the home timeline (lib/homeTimeline.ts) replays day by day to find when a finding began. */
export function inputAsOf(input: SignalInput, asOf: string): SignalInput {
  return {
    ...input,
    now: asOf,
    dailyReadings: (input.dailyReadings ?? []).filter((d) => d.day <= asOf),
    // A current summary cannot be sliced into a historical verdict: an earlier day
    // replays its day buckets and non-measurement findings only.
    measurementSummaries: asOf >= (input.now ?? today()) ? input.measurementSummaries : [],
    previousMeasurementSummaries: [],
    labPanels: (input.labPanels ?? []).filter((p) => p.collected_on <= asOf),
    documents: (input.documents ?? []).filter((d) => (d.created_at ?? "").slice(0, 10) <= asOf),
    // A row carries only its CURRENT status, so a completed appointment would look like it was
    // never overdue and "you cleared this" would never appear. `completed_on` lets us put it
    // back the way it was: if it was resolved after the cutoff, it was still open at the cutoff.
    events: (input.events ?? []).map((e) =>
      e.completed_on && e.completed_on > asOf
        ? ({ ...e, status: "scheduled", completed_on: null } as CalendarEvent)
        : e,
    ),
  };
}

/** Movement in a signal's headline quantity since the previous window, phrased and toned.
 *  A number with no comparison is state; a number with a comparison is news. */
function deltaBetween(
  now: Signal,
  before: Signal | undefined,
): ChangedSignal["delta"] | undefined {
  if (!now.metric || !before?.metric) return undefined;
  const diff = now.metric.value - before.metric.value;
  const isPct = now.metric.suffix?.startsWith("%") ?? false;
  // A couple of percentage points of time-in-range is sampling noise, not news — reporting it
  // as movement trains people to ignore the number.
  if (Math.abs(diff) < (isPct ? DELTA_NOISE_POINTS : 1)) {
    return { value: 0, label: "unchanged on last window", tone: "neutral" };
  }
  const rose = diff > 0;
  const tone = trendTone(now.metric.goodDirection, rose ? "up" : "down");
  const n = Math.abs(diff);
  const magnitude = isPct
    ? `${tidy(n)} point${Math.round(n) === 1 ? "" : "s"}`
    : `${tidy(n)}${now.metric.suffix ?? ""}`;
  return {
    value: diff,
    label: `${rose ? "up" : "down"} ${magnitude} on last window`,
    tone,
  };
}

/** `iso` moved by `days` calendar days — `addDaysIso`, which parses and formats in the same
 *  calendar (a UTC-formatted local midnight landed a day early under any positive offset). */
export function shiftDate(iso: string, days: number): string {
  return addDaysIso(iso, days);
}

/**
 * Compare the current sweep against the same sweep run `days` ago and tag every signal
 * new / ongoing, plus surface what RESOLVED — findings that were true then and aren't now.
 *
 * "Cleared up" is the most valuable thing here and no other surface in the app can tell you it:
 * being told your blood pressure came back into range is the one message that rewards having
 * kept the record at all.
 *
 * Caveat: adherence signals ride a server-derived 30-day snapshot that can't be recomputed
 * historically, so they compare against themselves and always read "ongoing" — correct in
 * spirit (a lapse is a state, not an event) but never "new" (tracked as an issue).
 */
export function diffSignals(
  input: SignalInput,
  days: number,
): { current: ChangedSignal[]; resolved: Signal[] } {
  const now = input.now ?? today();
  const current = sweepSignals({ ...input, now });
  // Measurement findings compare the two supplied, disjoint account-day windows.
  const previous = sweepSignals({
    ...inputAsOf(input, shiftDate(now, -days)),
    measurementSummaries: input.previousMeasurementSummaries ?? [],
  });

  const prevById = new Map(previous.map((s) => [s.id, s]));
  const currIds = new Set(current.map((s) => s.id));

  return {
    current: current.map((s) => {
      const before = prevById.get(s.id);
      return {
        ...s,
        change: (before ? "ongoing" : "new") as SignalChange,
        delta: deltaBetween(s, before),
      };
    }),
    // Only count something as resolved if it was worth raising in the first place — an
    // "upcoming appointment" ageing out of the window isn't good news, it's just time passing.
    resolved: previous.filter(
      (s) => !currIds.has(s.id) && (s.severity === "urgent" || s.severity === "attention" || s.severity === "watch"),
    ),
  };
}

/** Signals whose underlying event falls inside the last `days` — powers the weekly digest. */
export function signalsSince(signals: Signal[], days: number, now?: string): Signal[] {
  const from = new Date(`${now ?? today()}T00:00:00`);
  from.setDate(from.getDate() - days);
  const cutoff = from.toISOString().slice(0, 10);
  return signals.filter((s) => !s.at || s.at >= cutoff);
}

/** Group by member, preserving rank order — the digest reads person-by-person. */
export function groupByMember(signals: Signal[]): { memberId: string; memberName: string; signals: Signal[] }[] {
  const groups = new Map<string, { memberId: string; memberName: string; signals: Signal[] }>();
  for (const s of signals) {
    const g = groups.get(s.memberId);
    if (g) g.signals.push(s);
    else groups.set(s.memberId, { memberId: s.memberId, memberName: s.memberName, signals: [s] });
  }
  return [...groups.values()];
}
