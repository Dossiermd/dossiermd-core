import { useState } from "react";
import {
  FLAG_LABEL,
  REPORT_FLAG_NOT_MARKED,
  REPORT_FLAG_OPTIONS,
  canonicalUnit,
  convertLabValue,
  formatLabValue,
  labTrendSeries,
  rowFlag,
  unitNote,
} from "@/lib/labs";
import type { ResultFlag } from "@/lib/types";
import { parseNumber } from "@/lib/utils";
import fixture from "../../../../../tests/fixtures/lab_reference_ranges_v1.json";
import { Field, Lab, Panel, Select, Status, TextInput } from "../kit";
import { ANALYTES } from "./analytes";
import { literal, shortDay } from "./model";
import { CallResult, Rule, SourceLinks } from "./parts";
import { LAB_UNITS } from "./sources";
import styles from "./logic.module.css";

const DATES = ["2026-03-02", "2026-06-01", "2026-09-01"];
type Row = { value: string; unit: string };
const rowsFor = (key: string): Row[] => {
  const a = ANALYTES.find((x) => x.key === key) ?? ANALYTES[0];
  return [
    { value: a.canonical[0], unit: a.canonical[1] },
    { value: a.other[0], unit: a.other[1] },
    { value: "", unit: "" },
  ];
};

type FlagCase = (typeof fixture.row_flag)[number];
const FLAG_CASES: FlagCase[] = fixture.row_flag;
const DEFAULT_FLAG = FLAG_CASES.find((c) => c.name === "on the edge is inside") ?? FLAG_CASES[0];
type FlagInputs = { value: string; low: string; high: string; valueText: string; refText: string; report: string };
const flagInputs = (c: FlagCase): FlagInputs => ({
  value: c.value == null ? "" : String(c.value),
  low: c.ref_low == null ? "" : String(c.ref_low),
  high: c.ref_high == null ? "" : String(c.ref_high),
  valueText: c.value_text ?? "",
  refText: c.ref_text ?? "",
  report: c.report_flag ?? "",
});

export default function LabUnitsLab() {
  const [analyte, setAnalyte] = useState("hba1c");
  const [rows, setRows] = useState<Row[]>(rowsFor("hba1c"));
  const [flag, setFlag] = useState<FlagInputs>(flagInputs(DEFAULT_FLAG));
  const [caseName, setCaseName] = useState<string>(DEFAULT_FLAG.name);
  const reset = () => {
    setAnalyte("hba1c");
    setRows(rowsFor("hba1c"));
    setFlag(flagInputs(DEFAULT_FLAG));
    setCaseName(DEFAULT_FLAG.name);
  };
  return (
    <Lab
      title="Lab units and the flag preview"
      summary="Put results recorded in different units on one trend with the real labTrendSeries, and preview the flag a result will carry with the real rowFlag."
      onReset={reset}
    >
      {() => (
        <>
          <Rule fn="convertLabValue · canonicalUnit · labTrendSeries · unitNote">
            A trend chart never plots two units on one axis. Each result is converted into the analyte's
            canonical unit with a copied factor, and a result in a unit the table does not know is left out
            and counted, never guessed.
          </Rule>
          <TrendPanel
            analyte={analyte}
            rows={rows}
            setAnalyte={(k) => {
              setAnalyte(k);
              setRows(rowsFor(k));
            }}
            setRows={setRows}
          />
          <Rule fn="rowFlag(reportFlag, value, refLow, refHigh, valueText, refText)">
            While a result is typed, its flag compares the value with that result's own range, or repeats the
            flag printed on the report. Without a range there is no verdict: a false "normal" is the one
            outcome that must not happen.
          </Rule>
          <FlagPanel
            inputs={flag}
            setInputs={(f) => {
              setFlag(f);
              setCaseName("");
            }}
            caseName={caseName}
            chooseCase={(name) => {
              const c = FLAG_CASES.find((x) => x.name === name);
              if (!c) return;
              setCaseName(c.name);
              setFlag(flagInputs(c));
            }}
          />
          <SourceLinks sources={LAB_UNITS} />
        </>
      )}
    </Lab>
  );
}

function TrendPanel({ analyte, rows, setAnalyte, setRows }: { analyte: string; rows: Row[]; setAnalyte: (k: string) => void; setRows: (r: Row[]) => void }) {
  const unitTarget = canonicalUnit(analyte, rows.map((r) => r.unit || null));
  const results = rows
    .map((r, i) => ({ collected_on: DATES[i], panel_id: `panel-${i + 1}`, value: parseNumber(r.value), unit: r.unit || null }))
    .filter((r) => r.value != null);
  const plot = labTrendSeries(analyte, results);
  const note = unitNote(plot.converted, plot.excluded, plot.unit);
  const label = ANALYTES.find((a) => a.key === analyte)?.label ?? analyte;
  const plotted = new Map(plot.points.map((p) => [p.point.panel_id, p.value]));
  const setRow = (i: number, patch: Partial<Row>) => setRows(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const resultsLiteral = `[\n${results.map((r) => `  { collected_on: ${literal(r.collected_on)}, value: ${literal(r.value)}, unit: ${literal(r.unit)} },`).join("\n")}\n]`;

  return (
    <Panel title="Three results, one axis" hint="Values are read with the app's strict decimal parser, parseNumber: a dot or a comma, no thousands separators.">
      <div className={styles.controls}>
        <Field label="Analyte">
          {({ id }) => (
            <Select id={id} value={analyte} onChange={(e) => setAnalyte(e.target.value)}>
              {ANALYTES.map((a) => (
                <option key={a.key} value={a.key}>
                  {a.label}
                </option>
              ))}
            </Select>
          )}
        </Field>
      </div>
      <div className={styles.tableWrap}>
        <table className={styles.table}>
          <caption className={styles.srOnly}>{label} results and what the trend plots</caption>
          <thead>
            <tr>
              <th scope="col">Collected</th>
              <th scope="col">Value</th>
              <th scope="col">Unit</th>
              <th scope="col">Plotted{plot.unit ? ` (${plot.unit})` : ""}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => {
              const v = parseNumber(r.value);
              const p = plotted.get(`panel-${i + 1}`);
              const cell =
                r.value.trim() === "" ? "Skipped (blank)" : v == null ? "Not a number" : p == null ? "Left out" : formatLabValue(analyte, p, plot.unit, "en-GB");
              return (
                <tr key={i}>
                  <th scope="row">{shortDay(DATES[i])}</th>
                  <td>
                    <TextInput aria-label={`Result ${i + 1} value`} inputMode="decimal" value={r.value} onChange={(e) => setRow(i, { value: e.target.value })} className={styles.cellInput} />
                  </td>
                  <td>
                    <TextInput aria-label={`Result ${i + 1} unit`} value={r.unit} onChange={(e) => setRow(i, { unit: e.target.value })} className={styles.cellInput} />
                  </td>
                  <td className={styles.plottedCell}>{cell}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <TrendCharts analyte={analyte} label={label} unit={plot.unit} rows={results} plotted={plot.points.map((p) => ({ date: p.point.collected_on, value: p.value }))} />

      <p className={styles.headline} aria-live="polite">
        {note ?? "Every result is already in the plotted unit."}
      </p>
      <CallResult
        lines={[
          [`canonicalUnit(${literal(analyte)}, ${literal(rows.map((r) => r.unit || null))})`, literal(unitTarget)],
          ...rows
            .map((r, i): [string, string] | null => {
              const v = parseNumber(r.value);
              if (v == null) return null;
              return [`convertLabValue(${literal(analyte)}, ${v}, ${literal(r.unit || null)}, ${literal(plot.unit)})`, literal(convertLabValue(analyte, v, r.unit || null, plot.unit))];
            })
            .filter((x): x is [string, string] => x !== null),
          [
            `labTrendSeries(${literal(analyte)}, results)`,
            `{ unit: ${literal(plot.unit)}, points: ${literal(plot.points.map((p) => p.value))}, converted: ${plot.converted}, excluded: ${plot.excluded} }`,
          ],
          [`unitNote(${plot.converted}, ${plot.excluded}, ${literal(plot.unit)})`, literal(note)],
        ]}
      />
      <details className={styles.details}>
        <summary>The results passed in</summary>
        <CallResult label="results" lines={[["results", resultsLiteral]]} />
      </details>
    </Panel>
  );
}

type Pt = { date: string; value: number };

/** The same results drawn twice: as recorded, and as labTrendSeries plots them. */
function TrendCharts({ analyte, label, unit, rows, plotted }: { analyte: string; label: string; unit: string | null; rows: { collected_on: string; value: number | null }[]; plotted: Pt[] }) {
  const raw: Pt[] = rows.map((r) => ({ date: r.collected_on, value: r.value as number }));
  if (raw.length < 2) return null;
  const axis = `${label}${unit ? ` (${unit})` : ""}`;
  return (
    <div className={styles.charts}>
      <MiniTrend title="Plotted as recorded" note="What a chart drew before conversion: every number on one axis, whatever its unit." points={raw} yLabel={axis} analyte={analyte} unit={unit} />
      <MiniTrend title="Plotted by labTrendSeries" note="One unit; a result it cannot convert is left out." points={plotted} yLabel={axis} analyte={analyte} unit={unit} />
    </div>
  );
}

const W = 300;
const H = 170;
const PAD = { l: 52, r: 14, t: 12, b: 40 };

function MiniTrend({ title, note, points, yLabel, analyte, unit }: { title: string; note: string; points: Pt[]; yLabel: string; analyte: string; unit: string | null }) {
  const dates = DATES.map((d) => Date.parse(`${d}T12:00:00Z`));
  const x0 = dates[0];
  const x1 = dates[dates.length - 1];
  const values = points.map((p) => p.value);
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  if (!points.length) {
    lo = 0;
    hi = 1;
  }
  if (hi === lo) {
    lo -= 1;
    hi += 1;
  }
  const span = hi - lo;
  lo -= span * 0.1;
  hi += span * 0.1;
  const x = (iso: string) => PAD.l + ((Date.parse(`${iso}T12:00:00Z`) - x0) / (x1 - x0)) * (W - PAD.l - PAD.r);
  const y = (v: number) => PAD.t + (1 - (v - lo) / (hi - lo)) * (H - PAD.t - PAD.b);
  const fmt = (v: number) => formatLabValue(analyte, v, unit, "en-GB");
  // Label the lowest and highest plotted values and the middle, so each point sits on a tick.
  const ticks = points.length ? [...new Set([Math.min(...values), (Math.min(...values) + Math.max(...values)) / 2, Math.max(...values)])] : [];
  const alt = points.length
    ? `${title}. ${yLabel} against collection date: ${points.map((p) => `${shortDay(p.date)} ${fmt(p.value)}`).join(", ")}.`
    : `${title}. No results to plot.`;
  return (
    <figure className={styles.chart}>
      <figcaption className={styles.chartTitle}>
        {title}
        <span className={styles.chartNote}>{note}</span>
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={alt} className={styles.svg}>
        <line x1={PAD.l} y1={H - PAD.b} x2={W - PAD.r} y2={H - PAD.b} className={styles.axis} />
        <line x1={PAD.l} y1={PAD.t} x2={PAD.l} y2={H - PAD.b} className={styles.axis} />
        {ticks.map((t) => (
          <g key={t}>
            <line x1={PAD.l - 4} y1={y(t)} x2={W - PAD.r} y2={y(t)} className={styles.gridLine} />
            <text x={PAD.l - 7} y={y(t) + 4} textAnchor="end" className={styles.tick}>
              {fmt(t)}
            </text>
          </g>
        ))}
        {DATES.map((d) => (
          <text key={d} x={x(d)} y={H - PAD.b + 15} textAnchor="middle" className={styles.tick}>
            {shortDay(d).replace(/ \d{4}$/, "")}
          </text>
        ))}
        <text x={(PAD.l + W - PAD.r) / 2} y={H - 4} textAnchor="middle" className={styles.axisTitle}>
          Collection date
        </text>
        <text transform={`translate(12 ${(PAD.t + H - PAD.b) / 2}) rotate(-90)`} textAnchor="middle" className={styles.axisTitle}>
          {yLabel}
        </text>
        {points.length > 1 ? <polyline points={points.map((p) => `${x(p.date)},${y(p.value)}`).join(" ")} className={styles.series} /> : null}
        {points.map((p) => (
          <circle key={p.date} cx={x(p.date)} cy={y(p.value)} r={4} className={styles.dot} />
        ))}
      </svg>
    </figure>
  );
}

const FLAG_TONE: Record<ResultFlag, "ok" | "warn" | "fail" | "info"> = {
  normal: "ok",
  low: "warn",
  high: "warn",
  abnormal: "warn",
  critical_low: "fail",
  critical_high: "fail",
  indeterminate: "info",
};

function FlagPanel({ inputs, setInputs, caseName, chooseCase }: { inputs: FlagInputs; setInputs: (f: FlagInputs) => void; caseName: string; chooseCase: (name: string) => void }) {
  const value = parseNumber(inputs.value);
  const low = parseNumber(inputs.low);
  const high = parseNumber(inputs.high);
  const report = (inputs.report || null) as ResultFlag | null;
  const valueText = inputs.valueText.trim() || null;
  const refText = inputs.refText.trim() || null;
  const flag = rowFlag(report, value, low, high, valueText, refText);
  const pinned = FLAG_CASES.find((c) => c.name === caseName);
  const set = (patch: Partial<FlagInputs>) => setInputs({ ...inputs, ...patch });
  const bad = (raw: string, n: number | null) => (raw.trim() !== "" && n == null ? "parseNumber returned null: use a plain decimal." : undefined);

  return (
    <Panel title="Flag preview" hint="The cases come from tests/fixtures/lab_reference_ranges_v1.json, the vectors the web, Android, iOS and Python suites all read.">
      <div className={styles.controls}>
<div className={styles.wide}>
        <Field label="Pinned case">
          {({ id }) => (
            <Select id={id} value={caseName} onChange={(e) => chooseCase(e.target.value)}>
              <option value="">Your own values</option>
              {FLAG_CASES.map((c) => (
                <option key={c.name} value={c.name}>
                  {c.name}
                </option>
              ))}
            </Select>
          )}
        </Field>
        </div>
        <Field label="Flag on the report">
          {({ id }) => (
            <Select id={id} value={inputs.report} onChange={(e) => set({ report: e.target.value })}>
              <option value="">{REPORT_FLAG_NOT_MARKED}</option>
              {REPORT_FLAG_OPTIONS.map((f) => (
                <option key={f} value={f}>
                  {FLAG_LABEL[f]}
                </option>
              ))}
            </Select>
          )}
        </Field>
      </div>
      <div className={styles.controls}>
        <Field label="Value" error={bad(inputs.value, value)}>
          {({ id, describedBy, invalid }) => <TextInput id={id} inputMode="decimal" value={inputs.value} aria-invalid={invalid} aria-describedby={describedBy} onChange={(e) => set({ value: e.target.value })} />}
        </Field>
        <Field label="Range low" error={bad(inputs.low, low)}>
          {({ id, describedBy, invalid }) => <TextInput id={id} inputMode="decimal" value={inputs.low} aria-invalid={invalid} aria-describedby={describedBy} onChange={(e) => set({ low: e.target.value })} />}
        </Field>
        <Field label="Range high" error={bad(inputs.high, high)}>
          {({ id, describedBy, invalid }) => <TextInput id={id} inputMode="decimal" value={inputs.high} aria-invalid={invalid} aria-describedby={describedBy} onChange={(e) => set({ high: e.target.value })} />}
        </Field>
        <Field label="Text result" hint="Used when there is no number.">
          {({ id, describedBy }) => <TextInput id={id} value={inputs.valueText} aria-describedby={describedBy} onChange={(e) => set({ valueText: e.target.value })} />}
        </Field>
        <Field label="Text reference">
          {({ id }) => <TextInput id={id} value={inputs.refText} onChange={(e) => set({ refText: e.target.value })} />}
        </Field>
      </div>
      <p className={styles.verdict} aria-live="polite">
        <Status tone={FLAG_TONE[flag]}>{flag === "indeterminate" ? "No verdict" : FLAG_LABEL[flag]}</Status>
        {pinned ? (
          <span className={styles.muted}>
            The fixture expects <code>{literal(pinned.expected)}</code>
            {pinned.expected === flag ? "; rowFlag agrees." : "; rowFlag disagrees."}
          </span>
        ) : null}
      </p>
      <CallResult
        lines={[[`rowFlag(${literal(report)}, ${literal(value)}, ${literal(low)}, ${literal(high)}, ${literal(valueText)}, ${literal(refText)})`, literal(flag)]]}
      />
    </Panel>
  );
}
