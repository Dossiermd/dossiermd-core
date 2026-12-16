import { useState } from "react";
import {
  BUCKET_MAX_DAYS,
  HOUR_MAX_DAYS,
  RAW_ANALYTICS_DAYS,
  RAW_ESCAPE_DAYS,
  RAW_MAX_DAYS,
  RAW_PROMOTE_MAX_READINGS,
  RAW_TIR_DAYS,
  SPARSE_READINGS,
  grainLabel,
  grainNoun,
  type Grain,
} from "@/lib/rollup";
import { TIME_RANGE_PRESETS, type MeasurementWindow, type TimeRangeSel } from "@/lib/timeRange";
import { Button, Field, Lab, Panel, Segmented, Status, TextInput, Toggle } from "../kit";
import { GRAIN_CASES, type GrainCase } from "./grainCases";
import { lastDays, routeChart, type CoverageState, type GrainInputs, type GrainRoute } from "./grainModel";
import { CHART_GRAIN } from "./grainSources";
import { literal, objectLiteral, shortDay } from "./model";
import { CallResult, Rule, SourceLinks } from "./parts";
import styles from "./logic.module.css";
import grainStyles from "./grain.module.css";

/** What the widget's form holds: text as typed, so a half-typed number can say what is wrong. */
type Form = {
  /** A TIME_RANGE_PRESETS key, or null when the reader typed a number of days. */
  preset: string | null;
  days: string;
  coverage: CoverageState;
  fetchFailed: boolean;
  mixedUnits: boolean;
  readings: string;
  total: string;
};

const presetDays = (key: string) => TIME_RANGE_PRESETS.find((p) => p.key === key)?.days ?? null;

function formOf(i: GrainInputs): Form {
  const preset = i.sel.preset === "custom" ? null : i.sel.preset;
  return {
    preset,
    days: preset ? String(presetDays(preset) ?? "") : "",
    coverage: i.coverage,
    fetchFailed: i.fetchFailed,
    mixedUnits: i.mixedUnits,
    readings: String(i.readings),
    total: i.total == null ? "" : String(i.total),
  };
}

const START = formOf(GRAIN_CASES[0].inputs);
const wholeNumber = (s: string): number | null => (/^\d+$/.test(s.trim()) ? Number(s.trim()) : null);

const GRAIN_NAME: Record<Grain, string> = { raw: "Raw readings", hour: "Hourly buckets", day: "Daily buckets" };
const COVERAGE: readonly { value: CoverageState; label: string }[] = [
  { value: "complete", label: "Complete" },
  { value: "rebuilding", label: "Rebuilding" },
  { value: "not-built", label: "Not built" },
];

export default function GrainLab() {
  const [form, setForm] = useState<Form>(START);
  return (
    <Lab
      title="Chart grain"
      summary="Pick a window and what the summary cache reports, and see whether the real rollup.ts draws raw readings, hourly buckets or daily buckets."
      onReset={() => setForm(START)}
    >
      {() => <GrainBody form={form} setForm={setForm} />}
    </Lab>
  );
}

function GrainBody({ form, setForm }: { form: Form; setForm: (f: Form) => void }) {
  const set = (patch: Partial<Form>) => setForm({ ...form, ...patch });
  const days = wholeNumber(form.days);
  const readings = wholeNumber(form.readings);
  const total = form.total.trim() === "" ? null : wholeNumber(form.total);
  const sel: TimeRangeSel | null = form.preset ? { preset: form.preset } : days != null && days >= 1 ? lastDays(days) : null;
  const daysError = form.preset == null && sel == null ? "Enter a whole number of days, 1 or more." : undefined;
  const readingsError = readings == null ? "Enter a whole number of readings." : undefined;
  const totalError = form.total.trim() !== "" && total == null ? "Enter a whole number, or leave it blank." : undefined;
  const inputs: GrainInputs | null =
    sel && readings != null && !totalError
      ? { sel, coverage: form.coverage, fetchFailed: form.fetchFailed, mixedUnits: form.mixedUnits, readings, total }
      : null;
  const routed = inputs ? routeChart(inputs) : null;
  const route = routed && typeof routed !== "string" ? routed : null;
  const active = GRAIN_CASES.find((c) => JSON.stringify(formOf(c.inputs)) === JSON.stringify(form));

  return (
    <>
      <Rule fn="grainForSpan(spanDays) · canRenderBuckets(coverage) · fallbackReason(…) · fallbackNote(…) · shouldPromoteToRaw(buckets) · sparseNudge(total)">
        A measurement chart picks its grain from the window's length: raw readings for a short window, hourly
        buckets for a longer one, daily buckets beyond that. Buckets are drawn only when the server says its
        summary cache is complete and nothing is being rebuilt; otherwise the chart falls back to raw readings
        over a bounded window and says why. A usable bucketed window that holds only a few readings is fetched
        raw again, because buckets would only blur it.
      </Rule>

      <Panel title="Pinned cases" hint="Each one runs through the real functions; the first is the regression the promotion rule was written for.">
        <div className={styles.presetRow} role="group" aria-label="Pinned cases">
          {GRAIN_CASES.map((c) => (
            <Button key={c.label} variant={active === c ? "primary" : "ghost"} aria-pressed={active === c} onClick={() => setForm(formOf(c.inputs))}>
              {c.label}
            </Button>
          ))}
        </div>
      </Panel>

      <div className={styles.split}>
        <Panel title="Window" hint="The presets are the app's own TIME_RANGE_PRESETS. Type a number to try any length.">
          <div className={styles.presetRow} role="group" aria-label="Window presets">
            {TIME_RANGE_PRESETS.map((p) => (
              <Button key={p.key} variant={form.preset === p.key ? "primary" : "ghost"} aria-pressed={form.preset === p.key} onClick={() => set({ preset: p.key, days: p.days == null ? "" : String(p.days) })}>
                {p.label}
              </Button>
            ))}
          </div>
          <Field
            label="Days in the window"
            hint={form.preset === "all" ? "All: no start date, so the span is unbounded." : route ? `${shortDay(route.win.startDate)} to ${shortDay(route.win.endDate)}` : undefined}
            error={daysError ?? (typeof routed === "string" ? `measurementFetchBounds threw: ${routed}` : undefined)}
          >
            {({ id, describedBy, invalid }) => (
              <TextInput
                id={id}
                inputMode="numeric"
                placeholder={form.preset === "all" ? "All" : undefined}
                value={form.days}
                aria-invalid={invalid}
                aria-describedby={describedBy}
                onChange={(e) => set({ preset: null, days: e.target.value })}
              />
            )}
          </Field>
          {route ? <SpanScale route={route} /> : null}
        </Panel>

        <Panel title="What the server answered" hint="Coverage is the envelope GET /measurements/daily sends with its buckets.">
          <Segmented label="Summary cache" options={COVERAGE} value={form.coverage} onChange={(v) => set({ coverage: v })} />
          <div className={styles.inline}>
            <Toggle label="The bucket request failed" checked={form.fetchFailed} onChange={(v) => set({ fetchFailed: v })} />
          </div>
          <div className={styles.inline}>
            <Toggle label="A bucket mixes units" hint="For example weight logged in kg and in lb." checked={form.mixedUnits} onChange={(v) => set({ mixedUnits: v })} />
          </div>
          <div className={`${styles.pair} ${styles.inline}`}>
            <Field label="Readings in the window" error={readingsError}>
              {({ id, describedBy, invalid }) => (
                <TextInput id={id} inputMode="numeric" value={form.readings} aria-invalid={invalid} aria-describedby={describedBy} onChange={(e) => set({ readings: e.target.value })} />
              )}
            </Field>
            <Field label="All-time total" hint={totalError ? undefined : "Blank: not known exactly."} error={totalError}>
              {({ id, describedBy, invalid }) => (
                <TextInput id={id} inputMode="numeric" value={form.total} aria-invalid={invalid} aria-describedby={describedBy} onChange={(e) => set({ total: e.target.value })} />
              )}
            </Field>
          </div>
        </Panel>
      </div>

      <Panel tone="focus" title="What the chart draws">
        <p className={styles.headline} aria-live="polite">
          {route ? GRAIN_NAME[route.grain] : "Enter a window and a reading count"}
        </p>
        {route && inputs ? <Outcome route={route} inputs={inputs} active={active} /> : null}
      </Panel>

      <Constants />

      {route ? (
        <details className={styles.details}>
          <summary>The windows passed in</summary>
          <CallResult
            label="MeasurementWindow"
            lines={[
              ["measurementFetchBounds(selection, \"UTC\", now)", windowLiteral(route.win)],
              ...(route.bucketWindow ? [[`clampMeasurementWindow(win, BUCKET_MAX_DAYS)`, windowLiteral(route.bucketWindow)] as [string, string]] : []),
              ...(route.fallbackWindow ? [[`clampMeasurementWindow(win, RAW_ANALYTICS_DAYS)`, windowLiteral(route.fallbackWindow)] as [string, string]] : []),
            ]}
          />
        </details>
      ) : null}

      <SourceLinks sources={CHART_GRAIN} />
    </>
  );
}

const windowLiteral = (w: MeasurementWindow) => objectLiteral({ startDate: w.startDate, endDate: w.endDate, calendarDays: w.calendarDays, tz: w.tz });

function Outcome({ route: r, inputs, active }: { route: GrainRoute; inputs: GrainInputs; active: GrainCase | undefined }) {
  const raw = r.grain === "raw";
  const label = grainLabel(r.grain);
  const drawn = r.promoted ? `${GRAIN_NAME.raw}, promoted from ${GRAIN_NAME[r.asked].toLowerCase()}` : r.reason ? `${GRAIN_NAME.raw}, as a fallback` : GRAIN_NAME[r.grain];
  const coverageLiteral = r.coverage ? `{ complete: ${r.coverage.complete}, rebuilding: ${r.coverage.rebuilding} }` : "null";
  const matches = active && active.shows.grain === r.grain && active.shows.reason === r.reason && active.shows.promoted === r.promoted;

  const lines: [string, string][] = [[`grainForSpan(${literal(r.spanDays)})`, literal(r.asked)]];
  if (r.bucketed) {
    lines.push([`canRenderBuckets(${coverageLiteral})`, literal(r.canRender)]);
    lines.push([`fallbackReason({ coverage, isError: ${inputs.fetchFailed}, mixedUnits: ${inputs.mixedUnits} })`, literal(r.reason)]);
    if (r.reason) {
      lines.push([`fallbackNote(${literal(r.reason)}, RAW_ANALYTICS_DAYS)`, literal(r.note)]);
      lines.push([`fallbackIsRecoverable(${literal(r.reason)})`, literal(r.recoverable)]);
    } else {
      lines.push([`shouldPromoteToRaw(${r.buckets.length ? `[{ count: ${r.buckets[0].count} }]` : "[]"})`, literal(r.promoted)]);
    }
  } else {
    lines.push(["canRenderBuckets(…), fallbackReason(…), shouldPromoteToRaw(…)", "(not called: a raw window fetches no buckets)"]);
  }
  lines.push([`grainLabel(${literal(r.grain)})`, literal(label)]);
  if (!raw) lines.push([`grainNoun(${literal(r.grain)})`, literal(grainNoun(r.grain))]);
  lines.push([`sparseNudge(${literal(inputs.total)})`, literal(r.nudge)]);

  return (
    <>
      {active ? (
        <p className={styles.verdict}>
          <span className={styles.muted}>
            The case expects grain <code>{literal(active.shows.grain)}</code>, fallback <code>{literal(active.shows.reason)}</code>, promoted{" "}
            <code>{literal(active.shows.promoted)}</code>
            {matches ? "; the real functions agree." : "; the real functions disagree."}
          </span>
        </p>
      ) : null}
      <dl className={grainStyles.facts}>
        <div>
          <dt>The span asks for</dt>
          <dd>{GRAIN_NAME[r.asked]}</dd>
        </div>
        <div>
          <dt>The chart draws</dt>
          <dd>{drawn}</dd>
        </div>
        <div>
          <dt>Chart label</dt>
          <dd>{label ? <q>{label}</q> : <span className={styles.muted}>None: the line is the readings themselves</span>}</dd>
        </div>
        <div>
          <dt>Its count n is of</dt>
          <dd>{raw ? "readings" : `${grainNoun(r.grain)}s, not readings`}</dd>
        </div>
        <div>
          <dt>Reading-level statistics from the chart's points</dt>
          <dd>{raw ? <Status tone="ok">Allowed</Status> : <Status tone="info">Hidden</Status>}</dd>
        </div>
        <div>
          <dt>Fallback</dt>
          <dd>
            {r.reason ? (
              <>
                <code>{r.reason}</code> <q>{r.note}</q>{" "}
                <span className={styles.muted}>{r.recoverable ? "Offers Show anyway." : "No Show anyway: a wider raw read would not help."}</span>
              </>
            ) : (
              <span className={styles.muted}>{r.bucketed ? "None: the buckets are usable." : "None: nothing to fall back from."}</span>
            )}
          </dd>
        </div>
        <div>
          <dt>Under the chart</dt>
          <dd>{r.nudge ? <q>{r.nudge}</q> : <span className={styles.muted}>No sparse nudge</span>}</dd>
        </div>
      </dl>
      <CallResult lines={lines} />
    </>
  );
}

/** Where a window length sits on the scale, as a percentage: log-scaled from 1 day to BUCKET_MAX_DAYS. */
const at = (days: number) => (Math.log(Math.min(Math.max(days, 1), BUCKET_MAX_DAYS)) / Math.log(BUCKET_MAX_DAYS)) * 100;

/** The three grains on one log-scaled line of window lengths, with this window marked. */
function SpanScale({ route: r }: { route: GrainRoute }) {
  const all = !Number.isFinite(r.spanDays);
  const bands: { grain: Grain; from: number; to: number; name: string }[] = [
    { grain: "raw", from: 1, to: RAW_MAX_DAYS, name: "Raw" },
    { grain: "hour", from: RAW_MAX_DAYS, to: HOUR_MAX_DAYS, name: "Hourly" },
    { grain: "day", from: HOUR_MAX_DAYS, to: BUCKET_MAX_DAYS, name: "Daily" },
  ];
  const alt =
    `Window lengths on a log scale: raw readings up to ${RAW_MAX_DAYS} days, hourly buckets up to ${HOUR_MAX_DAYS}, ` +
    `daily buckets beyond, and All with no start. This window, ${all ? "All" : `${r.spanDays} days`}, asks for ${GRAIN_NAME[r.asked].toLowerCase()}.`;
  return (
    <figure className={`${styles.chart} ${styles.inline}`}>
      <figcaption className={styles.chartTitle}>
        Where this window falls
        <span className={styles.chartNote}>grainForSpan's thresholds, read from rollup.ts.</span>
      </figcaption>
      <div role="img" aria-label={alt} className={grainStyles.scale}>
        <div className={grainStyles.track}>
          <div className={grainStyles.days}>
            {bands.map((b) => (
              <span key={b.grain} className={r.asked === b.grain && !all ? grainStyles.bandOn : grainStyles.band} style={{ left: `${at(b.from)}%`, width: `${at(b.to) - at(b.from)}%` }}>
                {b.name}
              </span>
            ))}
            {all ? null : <span className={grainStyles.marker} style={{ left: `${at(r.spanDays)}%` }} />}
          </div>
          <span className={all ? grainStyles.bandOn : grainStyles.band}>
            All
          </span>
        </div>
        <div className={grainStyles.ticks}>
          {[1, RAW_MAX_DAYS, HOUR_MAX_DAYS, BUCKET_MAX_DAYS].map((d) => (
            <span key={d} style={{ left: `${at(d)}%` }}>
              {d}
            </span>
          ))}
        </div>
        <p className={grainStyles.axisTitle}>Days in the window (log scale)</p>
      </div>
    </figure>
  );
}

const CONSTANTS: [name: string, value: number, meaning: string][] = [
  ["RAW_MAX_DAYS", RAW_MAX_DAYS, "Up to this many days, the chart plots raw readings."],
  ["HOUR_MAX_DAYS", HOUR_MAX_DAYS, "Up to this many days, hourly buckets; beyond it, daily buckets."],
  ["BUCKET_MAX_DAYS", BUCKET_MAX_DAYS, "The widest span the server serves buckets for; a wider fetch is clamped to it."],
  ["RAW_ANALYTICS_DAYS", RAW_ANALYTICS_DAYS, "The bounded raw window a fallback, and the reading-level analytics, read instead."],
  ["RAW_ESCAPE_DAYS", RAW_ESCAPE_DAYS, "The widest raw window Show anyway will read."],
  ["RAW_TIR_DAYS", RAW_TIR_DAYS, "The widest raw trace time-in-range reads; it is raw at every window."],
  ["SPARSE_READINGS", SPARSE_READINGS, "Below this many readings a series is sparse: key figures only, and the nudge under the chart."],
  ["RAW_PROMOTE_MAX_READINGS", RAW_PROMOTE_MAX_READINGS, "A usable bucketed window with 1 to this many readings is fetched raw again."],
];

function Constants() {
  return (
    <Panel title="The thresholds" hint="Read from rollup.ts at build time, so they are always the web app's current values.">
      <dl className={grainStyles.constants}>
        {CONSTANTS.map(([name, value, meaning]) => (
          <div key={name}>
            <dt>
              <code>{name}</code> <span className={grainStyles.value}>{value}</span>
            </dt>
            <dd>{meaning}</dd>
          </div>
        ))}
      </dl>
    </Panel>
  );
}
