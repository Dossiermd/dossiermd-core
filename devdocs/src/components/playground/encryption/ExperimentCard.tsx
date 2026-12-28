import { type ReactNode, useState } from "react";
import { Button, Field, Segmented, Status, TextInput } from "../kit";
import { ByteView } from "./ByteView";
import { HEADER_LEN, NONCE_LEN, partAt, type ReadStep, SLOT_PRIVATE, SLOT_STANDARD, type Slot } from "./envelope";
import {
  type ExperimentDef,
  type ExperimentResult,
  type FlipOptions,
  type LabState,
  OUTCOME_WORD,
  type Outcome,
  runExperiment,
} from "./experiments";
import styles from "./encryption.module.css";

const KEY_NAME: Record<Slot, string> = {
  [SLOT_STANDARD]: "the standard key",
  [SLOT_PRIVATE]: "the private key",
};

const STEP: Record<ReadStep, { word: string; ok: boolean; end: ReactNode }> = {
  opened: { word: "Tag verifies", ok: true, end: null },
  "tag-failed": {
    word: "Tag fails",
    ok: false,
    end: (
      <>
        The tag does not authenticate, so on the server <code>FamilyCipher.decrypt</code> raises <code>InvalidTag</code>.
      </>
    ),
  },
  "epoch-locked": {
    word: "Key not held",
    ok: false,
    end: (
      <>
        The label asks for a private key of another epoch, so on the server <code>FamilyCipher.decrypt</code> raises{" "}
        <code>LockedPrivateEpochError</code>.
      </>
    ),
  },
  "not-readable": {
    word: "Refused",
    ok: false,
    end: (
      <>
        The first bytes are not a version 2.1 label. No other format the server reads opens these bytes, so <code>FamilyCipher.decrypt</code> raises{" "}
        <code>InvalidTag</code>.
      </>
    ),
  },
};

type Ran = { result: ExperimentResult; prediction: Outcome; version: number };

export function ExperimentCard({
  def,
  index,
  state,
  version,
  ready,
  onChange,
}: {
  def: ExperimentDef;
  index: number;
  state: LabState;
  /** Bumped on every change to the lab's keys or ciphertext. */
  version: number;
  ready: boolean;
  /** For an experiment that changes the lab; returns the new version. */
  onChange: (next: LabState) => number;
}) {
  const [prediction, setPrediction] = useState<Outcome | "">("");
  const [ran, setRan] = useState<Ran | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [byteIndex, setByteIndex] = useState(String(HEADER_LEN + NONCE_LEN));
  const [maskText, setMaskText] = useState("01");

  const blobLen = state.record?.blobs.title.length ?? 0;
  const indexNum = Number(byteIndex);
  const indexError =
    def.id === "flip" && blobLen > 0 && (!/^\d+$/.test(byteIndex) || indexNum >= Math.max(blobLen, 1)) ? `Enter a whole number from 0 to ${Math.max(blobLen - 1, 0)}.` : null;
  const mask = /^[0-9a-f]{1,2}$/i.test(maskText) ? parseInt(maskText, 16) : 0;
  const maskError = def.id === "flip" && mask === 0 ? "Enter a hex byte from 01 to ff." : null;
  const canRun = ready && prediction !== "" && !busy && !indexError && !maskError;

  async function run() {
    if (!canRun) return;
    setBusy(true);
    setError(null);
    try {
      const flip: FlipOptions = { index: indexNum, mask };
      const result = await runExperiment(def.id, state, flip);
      const v = result.state ? onChange(result.state) : version;
      setRan({ result, prediction, version: v });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const result = ran?.result;
  const right = ran ? ran.prediction === ran.result.outcome : false;
  const stale = ran ? ran.version !== version : false;
  const headingId = `exp-${def.id}`;

  return (
    <li className={styles.exp} aria-labelledby={headingId}>
      <div>
        <h4 id={headingId} className={styles.expTitle}>
          <span className={styles.expNum} aria-hidden="true">
            {String(index + 1).padStart(2, "0")}
          </span>
          {def.title}
        </h4>
        <p className={styles.expDoes}>{def.does}</p>
      </div>

      <div className={styles.controls}>
        <Segmented<Outcome | "">
          label={`Predict: ${def.question}`}
          options={def.options}
          value={prediction}
          onChange={(v) => setPrediction(v)}
        />
        {def.id === "flip" ? (
          <div className={styles.flipInputs}>
            <Field
              label="Byte to change"
              error={indexError ?? undefined}
              hint={blobLen && !indexError ? `Byte ${indexNum} is in the ${partAt(state.record!.blobs.title, indexNum)}.` : undefined}
            >
              {({ id, describedBy, invalid }) => (
                <TextInput
                  id={id}
                  mono
                  inputMode="numeric"
                  value={byteIndex}
                  aria-describedby={describedBy}
                  aria-invalid={invalid}
                  onChange={(e) => setByteIndex(e.target.value.trim())}
                />
              )}
            </Field>
            <Field label="XOR with (hex)" error={maskError ?? undefined}>
              {({ id, describedBy, invalid }) => (
                <TextInput
                  id={id}
                  mono
                  maxLength={2}
                  value={maskText}
                  aria-describedby={describedBy}
                  aria-invalid={invalid}
                  onChange={(e) => setMaskText(e.target.value.trim())}
                />
              )}
            </Field>
          </div>
        ) : null}
      </div>
      {def.id === "flip" ? (
        <p className={styles.note}>Bytes 0 to 3 are the label: the version, the key slot and the key epoch. They are not encrypted. Change byte 0 to see whether another version downgrades the read.</p>
      ) : null}

      <div className={styles.runRow}>
        <Button variant="primary" onClick={run} disabled={!canRun} aria-busy={busy || undefined}>
          {busy ? "Running…" : ran ? "Run again" : "Run"}
        </Button>
        {!ready ? (
          <span className={styles.note}>Finish both set-up steps first.</span>
        ) : prediction === "" ? (
          <span className={styles.note}>Choose a prediction to run.</span>
        ) : null}
      </div>

      <p className={styles.srOnly} role="status">
        {ran && result
          ? `${def.title}: ${OUTCOME_WORD[result.outcome]}. ${right ? "As you predicted." : `You predicted ${OUTCOME_WORD[ran.prediction]}.`}`
          : ""}
      </p>
      {error ? (
        <p className={styles.note} role="alert">
          <Status tone="fail">Error</Status> {error}
        </p>
      ) : null}

      {ran && result ? (
        <div className={styles.result}>
          <div className={styles.verdict}>
            <Status tone={result.outcome === "fails" ? "fail" : result.outcome === "decrypts" ? "ok" : "info"}>{OUTCOME_WORD[result.outcome]}</Status>
            <Status tone={right ? "ok" : "warn"}>{right ? "As you predicted" : `You predicted: ${OUTCOME_WORD[ran.prediction]}`}</Status>
          </div>
          {stale ? <p className={styles.stale}>This ran before the lab last changed. Run it again to use the current keys.</p> : null}
          <p className={styles.summary}>{result.summary}</p>
          {result.trace ? <Trace trace={result.trace} /> : null}
          {result.checks.length ? (
            <ul className={styles.checks}>
              {result.checks.map((c) => (
                <li key={c.label}>
                  <Status tone={c.tone}>{c.word}</Status>
                  <span>{c.label}</span>
                </li>
              ))}
            </ul>
          ) : null}
          {result.bytes.length ? (
            <details className={styles.details} open={def.id === "flip" || def.changesState}>
              <summary>{result.bytes.length === 1 ? "The bytes" : "The bytes, before and after"}</summary>
              <div className={styles.stack}>
                {result.bytes.map((b) => (
                  <ByteView key={b.label} label={b.label} bytes={b.bytes} layout={b.layout} highlight={b.highlight} />
                ))}
              </div>
            </details>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

function Trace({ trace }: { trace: NonNullable<ExperimentResult["trace"]> }) {
  const step = STEP[trace.step];
  return (
    <div className={styles.trace}>
      <p className={styles.traceHead}>
        The read, as <code>FamilyCipher.decrypt</code> makes it. Associated data: the first four bytes, then <code>|{trace.context}</code>
      </p>
      <ul className={styles.traceList}>
        <li>
          <Status tone={step.ok ? "ok" : "fail"}>{step.word}</Status>
          <span>{trace.slot ? `The label names ${KEY_NAME[trace.slot]}` : "The label names no key of this family"}</span>
        </li>
      </ul>
      <p className={styles.traceEnd}>
        {trace.plaintext !== undefined ? (
          <>
            Plaintext: <code>{trace.plaintext}</code>
          </>
        ) : (
          step.end
        )}
      </p>
    </div>
  );
}
