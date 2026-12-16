import { useState } from "react";
import { bpBandStatus } from "@/lib/schedule";
import { parseNumber } from "@/lib/utils";
import { Button, Field, Lab, Panel, Status, TextInput } from "../kit";
import { bpBand, literal, objectLiteral, type BandEdges } from "./model";
import { CallResult, Rule, SourceLinks } from "./parts";
import { BP_CASES, GENERAL, GENERAL2, type Inputs } from "./bpCases";
import { BP_VERDICT } from "./sources";
import styles from "./logic.module.css";

const START = BP_CASES[0].inputs;

const VERDICT: Record<string, { tone: "ok" | "warn" | "info"; word: string }> = {
  high: { tone: "warn", word: "High" },
  low: { tone: "warn", word: "Low" },
  normal: { tone: "ok", word: "Within range" },
  null: { tone: "info", word: "No verdict" },
};

export default function BpVerdictLab() {
  const [inputs, setInputs] = useState<Inputs>(START);
  return (
    <Lab
      title="Blood-pressure verdict"
      summary="Judge a reading against a range with the real bpBandStatus, after the real parseNumber has read what you typed."
      onReset={() => setInputs(START)}
    >
      {() => <BpBody inputs={inputs} setInputs={setInputs} />}
    </Lab>
  );
}

function BpBody({ inputs, setInputs }: { inputs: Inputs; setInputs: (i: Inputs) => void }) {
  const n = {
    sys: parseNumber(inputs.sys),
    dia: parseNumber(inputs.dia),
    low: parseNumber(inputs.low),
    high: parseNumber(inputs.high),
    low2: parseNumber(inputs.low2),
    high2: parseNumber(inputs.high2),
  };
  const edges: BandEdges = { low: n.low, high: n.high, value2_low: n.low2, value2_high: n.high2 };
  const band = bpBand(edges);
  const verdict = n.sys == null ? undefined : bpBandStatus(n.sys, n.dia, band);
  const shown = verdict === undefined ? null : VERDICT[String(verdict)];
  const set = (patch: Partial<Inputs>) => setInputs({ ...inputs, ...patch });
  const active = BP_CASES.find((c) => JSON.stringify(c.inputs) === JSON.stringify(inputs));

  const field = (key: keyof Inputs, label: string, hint?: string) => (
    <Field
      label={label}
      hint={inputs[key].trim() === "" ? hint ?? "Blank" : `parseNumber(${literal(inputs[key])}) → ${literal(n[key])}`}
      error={inputs[key].trim() !== "" && n[key] == null ? `parseNumber(${literal(inputs[key])}) → null: not a plain decimal.` : undefined}
    >
      {({ id, describedBy, invalid }) => (
        <TextInput id={id} inputMode="decimal" value={inputs[key]} aria-invalid={invalid} aria-describedby={describedBy} onChange={(e) => set({ [key]: e.target.value })} />
      )}
    </Field>
  );

  return (
    <>
      <Rule fn="bpBandStatus(systolic, diastolic, band) · parseNumber(text)">
        A blood-pressure reading is judged as a pair. It is high or low when either value is outside its
        band, and high wins a split. It is within range only when both values are inside both bands, so a
        reading without a diastolic, or a range without a diastolic band, never reads as within range. A
        blank edge is no edge: the reading can still be high or low on the side that has one.
      </Rule>

      <Panel title="Pinned cases" hint="Each one is a case from the web tests for bpBandStatus.">
        <div className={styles.presetRow} role="group" aria-label="Pinned cases">
          {BP_CASES.map((c) => (
            <Button key={c.label} variant={active === c ? "primary" : "ghost"} aria-pressed={active === c} onClick={() => setInputs(c.inputs)}>
              {c.label}
            </Button>
          ))}
        </div>
      </Panel>

      <div className={styles.split}>
        <Panel title="Reading (mmHg)" hint="Type 120,5 or 120.5. parseNumber accepts one dot or comma and refuses grouping, exponents and other digits.">
          <div className={styles.pair}>
            {field("sys", "Systolic", "Required")}
            {field("dia", "Diastolic", "Blank: no diastolic recorded")}
          </div>
        </Panel>
        <Panel title="Range (mmHg)" hint={`Starts from the general adult band in schedule.ts: ${GENERAL?.low}–${GENERAL?.high} over ${GENERAL2?.low}–${GENERAL2?.high}.`}>
          <div className={styles.pair}>
            {field("low", "Systolic low")}
            {field("high", "Systolic high")}
            {field("low2", "Diastolic low")}
            {field("high2", "Diastolic high")}
          </div>
        </Panel>
      </div>

      <Panel tone="focus" title="Verdict">
        <p className={styles.verdict} aria-live="polite">
          {shown ? <Status tone={shown.tone}>{shown.word}</Status> : <Status tone="info">Enter a systolic value</Status>}
          {active && verdict !== undefined ? (
            <span className={styles.muted}>
              The web test expects <code>{literal(active.expected)}</code>
              {active.expected === verdict ? "; bpBandStatus agrees." : "; bpBandStatus disagrees."}
            </span>
          ) : null}
        </p>
        <CallResult lines={[[`bpBandStatus(${literal(n.sys)}, ${literal(n.dia)}, band)`, verdict === undefined ? "(not called: no systolic)" : literal(verdict)]]} />
        <details className={styles.details}>
          <summary>The band passed in</summary>
          <CallResult label="band (a server-resolved range)" lines={[["band", objectLiteral(band as unknown as Record<string, unknown>)]]} />
        </details>
      </Panel>

      <SourceLinks sources={BP_VERDICT} />
    </>
  );
}
