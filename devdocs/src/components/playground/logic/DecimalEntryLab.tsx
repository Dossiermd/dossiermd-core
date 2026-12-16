import { useState } from "react";
import { DECIMAL_HINT, parseNumber } from "@/lib/utils";
import { Button, Field, Lab, Panel, Status, TextInput, Toggle } from "../kit";
import { CallResult, Rule, SourceLinks } from "./parts";
import { STORED_PRESETS, STORED_START, TYPED_PRESETS, TYPED_START, numberLiteral, readStoredNumber, textLiteral, writeBack } from "./decimalLab";
import { DECIMAL_ENTRY } from "./decimalSources";
import styles from "./logic.module.css";

export default function DecimalEntryLab() {
  const [typed, setTyped] = useState(TYPED_START);
  const [stored, setStored] = useState(STORED_START);
  const [keepZero, setKeepZero] = useState(false);
  const reset = () => {
    setTyped(TYPED_START);
    setStored(STORED_START);
    setKeepZero(false);
  };
  return (
    <Lab
      title="Decimal entry"
      summary="Type anything into a decimal field and see what the real parseNumber reads, then what the real formatDecimalInput writes back into the field."
      onReset={reset}
    >
      {() => (
        <>
          <Rule fn="parseNumber(text) · formatDecimalInput(value, keepDecimalZero)">
            A decimal field accepts ASCII digits with one dot or one comma as the decimal point, an optional
            sign, and white space at either end. Everything else returns null: grouping, exponents, units, words
            and digits from other scripts. A comma is always the decimal point. Going the other way, a stored
            number is written back as a plain decimal that parseNumber reads to the same value.
          </Rule>
          <TypedPanel text={typed} setText={setTyped} />
          <StoredPanel text={stored} setText={setStored} keepZero={keepZero} setKeepZero={setKeepZero} />
          <SourceLinks sources={DECIMAL_ENTRY} />
        </>
      )}
    </Lab>
  );
}

function TypedPanel({ text, setText }: { text: string; setText: (t: string) => void }) {
  const value = parseNumber(text);
  const back = value === null ? null : writeBack(value);
  const active = TYPED_PRESETS.find((p) => p.input === text);
  const lines: [string, string][] = [[`parseNumber(${textLiteral(text)})`, numberLiteral(value)]];
  if (value !== null && back) {
    lines.push([`formatDecimalInput(${numberLiteral(value)})`, textLiteral(back.text)]);
    lines.push([`parseNumber(${textLiteral(back.text)})`, numberLiteral(back.reread)]);
  }

  return (
    <>
      <Panel title="Tricky inputs" hint="Each button puts its text in the field below.">
        <div className={styles.presetRow} role="group" aria-label="Tricky inputs">
          {TYPED_PRESETS.map((p) => (
            <Button
              key={p.input}
              variant={active === p ? "primary" : "ghost"}
              aria-pressed={active === p}
              aria-label={`${p.shown}, ${p.describe}`}
              onClick={() => setText(p.input)}
            >
              <code>{p.shown}</code>
            </Button>
          ))}
        </div>
      </Panel>

      <div className={styles.split}>
        <Panel title="What you type">
          <Field label="Decimal field" hint={`The app's hint under every decimal field: ${DECIMAL_HINT}`}>
            {({ id, describedBy }) => (
              <TextInput id={id} mono inputMode="decimal" value={text} aria-describedby={describedBy} onChange={(e) => setText(e.target.value)} />
            )}
          </Field>
          <p className={styles.note}>
            Exactly what the field holds: <code>{textLiteral(text)}</code>
          </p>
        </Panel>

        <Panel tone="focus" title="What the app reads">
          <div aria-live="polite">
            <p className={styles.verdict}>
              {value !== null ? <Status tone="ok">Reads as {numberLiteral(value)}</Status> : <Status tone="warn">Refused</Status>}
              <span className={styles.muted}>
                {value === null
                  ? text.trim() === ""
                    ? "The field is empty."
                    : "parseNumber returned null, so the app shows the hint and saves nothing."
                  : back?.same
                    ? `Written back into the field as ${back.text}.`
                    : "The written-back text does not read to the same value."}
              </span>
            </p>
            {active?.pinned ? (
              <p className={styles.note}>
                This input is one of the <code>PARSE_NUMBER_VECTORS_V1</code> cases that the web, Android and iOS
                suites all assert.
              </p>
            ) : null}
          </div>
          <CallResult lines={lines} />
        </Panel>
      </div>
    </>
  );
}

function StoredPanel({ text, setText, keepZero, setKeepZero }: { text: string; setText: (t: string) => void; keepZero: boolean; setKeepZero: (k: boolean) => void }) {
  const value = readStoredNumber(text);
  const back = value === null ? null : writeBack(value, keepZero);
  const naive = value === null ? null : String(value);
  const naiveReread = naive === null ? null : parseNumber(naive);

  return (
    <Panel
      title="A stored number, written back"
      hint="When a person edits a saved value, the field is filled with formatDecimalInput, never with the number's own text. Each start value is one of the FORMAT_DECIMAL_INPUT_VECTORS_V1 cases."
    >
      <div className={styles.presetRow} role="group" aria-label="Stored values">
        <span className={styles.legend} aria-hidden="true">
          Start from
        </span>
        {STORED_PRESETS.map((p) => (
          <Button key={p} variant={p === text ? "primary" : "ghost"} aria-pressed={p === text} onClick={() => setText(p)}>
            <code>{p}</code>
          </Button>
        ))}
      </div>
      <div className={styles.controls}>
        <Field label="Stored value, as JSON" hint="A number as the API sends it.">
          {({ id, describedBy }) => <TextInput id={id} mono value={text} aria-describedby={describedBy} onChange={(e) => setText(e.target.value)} />}
        </Field>
      </div>
      <Toggle
        label="keepDecimalZero"
        hint="Some call sites ask for 70.0 rather than 70, so a field that showed one decimal place keeps it."
        checked={keepZero}
        onChange={setKeepZero}
      />

      <div aria-live="polite" className={styles.inline}>
        <p className={styles.verdict}>
          {value === null || !back ? (
            <Status tone="info">Enter a JSON number</Status>
          ) : back.same ? (
            <Status tone="ok">The edit field reads back the same value</Status>
          ) : (
            <Status tone="warn">The edit field reads back a different value</Status>
          )}
          {naive !== null && naiveReread === null ? (
            <span className={styles.muted}>
              JavaScript prints this number as <code>{naive}</code>, which parseNumber refuses.
            </span>
          ) : null}
        </p>
      </div>
      {value !== null && back ? (
        <CallResult
          lines={[
            [`formatDecimalInput(${numberLiteral(value)}${keepZero ? ", true" : ""})`, textLiteral(back.text)],
            [`parseNumber(${textLiteral(back.text)})`, numberLiteral(back.reread)],
            [`String(${numberLiteral(value)})`, textLiteral(naive ?? "")],
            [`parseNumber(${textLiteral(naive ?? "")})`, numberLiteral(naiveReread)],
          ]}
        />
      ) : null}
    </Panel>
  );
}
