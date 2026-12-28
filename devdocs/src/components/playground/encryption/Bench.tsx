import clsx from "clsx";
import { useEffect, useRef, useState } from "react";
import { Button, Field, Output, Panel, TextInput } from "../kit";
import { ByteView } from "./ByteView";
import {
  blobAad,
  deriveSubkey,
  envelopeHeader,
  fieldAad,
  hasWebCrypto,
  HKDF_LABEL,
  pythonCheck,
  recordContext,
  SLOT_STANDARD,
  TITLE_COLUMN,
  toHex,
} from "./envelope";
import {
  EXPERIMENTS,
  type FieldName,
  type LabState,
  createFamilies,
  emptyState,
  encryptRecord,
  isReady,
} from "./experiments";
import { ExperimentCard } from "./ExperimentCard";
import { Hierarchy, type Touched } from "./Hierarchy";
import styles from "./encryption.module.css";

const DEFAULT_TEXT: Record<FieldName, string> = {
  title: "Type 2 diabetes",
  body: "Diagnosed 2019. Metformin 500 mg twice a day.",
};

function Step({ n, done, children }: { n: number; done: boolean; children: string }) {
  return (
    <>
      <span className={clsx(styles.stepNum, done && styles.stepDone)} aria-hidden="true">
        {done ? "✓" : n}
      </span>
      {children}
      {done ? <span className={styles.srOnly}> (done)</span> : null}
    </>
  );
}

export function Bench() {
  const [state, setState] = useState<LabState>(() => emptyState());
  const [version, setVersion] = useState(0);
  const [touched, setTouched] = useState<Touched>({});
  const [pulse, setPulse] = useState(0);
  const [busy, setBusy] = useState(false);
  const [text, setText] = useState(DEFAULT_TEXT);
  const [subkey, setSubkey] = useState<Uint8Array | null>(null);
  const [announce, setAnnounce] = useState("");
  const versionRef = useRef(0);

  // The title's subkey, derived again whenever the keys or the record change.
  useEffect(() => {
    const fa = state.families.find((f) => f.label === "A");
    if (!state.record || !fa) return setSubkey(null);
    let live = true;
    const aad = blobAad(envelopeHeader(SLOT_STANDARD, fa.keys.epoch), fa.id, recordContext(state.record.id, TITLE_COLUMN));
    void deriveSubkey(fa.keys.standard, aad).then((k) => live && setSubkey(k));
    return () => {
      live = false;
    };
  }, [state]);

  if (!hasWebCrypto()) {
    return (
      <p className={styles.unavailable}>
        This browser does not offer Web Crypto on this page, so the lab cannot run. Web Crypto needs a secure (https) page.
      </p>
    );
  }

  function commit(next: LabState, mark: Touched, message: string): number {
    versionRef.current += 1;
    setState(next);
    setVersion(versionRef.current);
    setTouched(mark);
    setPulse((p) => p + 1);
    setAnnounce(message);
    return versionRef.current;
  }

  async function step(work: () => Promise<void>) {
    setBusy(true);
    try {
      await work();
    } finally {
      setBusy(false);
    }
  }

  const a = state.families.find((f) => f.label === "A");
  const ready = isReady(state);

  function onExperimentChange(next: LabState): number {
    return commit(next, { A: "New keys", fields: "Re-encrypted" }, "Family A's keys changed.");
  }

  return (
    <div className={styles.stack}>
      <p className={styles.srOnly} role="status">
        {announce}
      </p>

      <Panel title="The keys, as they stand" hint="This map follows what you do below. A badge marks what the last step changed." tone="sunken">
        <Hierarchy state={state} touched={touched} pulse={pulse} />
      </Panel>

      <Panel
        title={<Step n={1} done={state.families.length === 2}>Make two families' keys</Step>}
        hint="A device makes a family's keys: 32 random bytes for the standard key and 32 for the key of private items. The server stores them only sealed for the family's members and under its recovery phrase. The lab leaves that sealing out."
        actions={
          <Button
            variant="primary"
            disabled={state.families.length === 2 || busy}
            onClick={() => commit(createFamilies(state), { A: "New", B: "New" }, "Family A and Family B created, each with its own keys.")}
          >
            Create Family A and B
          </Button>
        }
      >
        {state.families.length === 2 ? (
          <div className={styles.pair}>
            {state.families.map((f) => (
              <div key={f.label} className={styles.familyCard}>
                <h4 className={styles.familyName}>Family {f.label}</h4>
                <dl className={styles.facts}>
                  <dt>Family id</dt>
                  <dd>{f.id}</dd>
                  <dt>Key epoch</dt>
                  <dd>{f.keys.epoch}</dd>
                </dl>
                <details className={styles.details}>
                  <summary>Show the keys</summary>
                  <ByteView label={`Family ${f.label} standard key`} bytes={f.keys.standard} layout="key" />
                  <ByteView label={`Family ${f.label} private key`} bytes={f.keys.private} layout="key" />
                </details>
              </div>
            ))}
          </div>
        ) : null}
      </Panel>

      <Panel
        title={<Step n={2} done={Boolean(state.record)}>Encrypt a record in Family A</Step>}
        hint="Each field is sealed under its own subkey, derived from Family A's standard key and the field's context, record:<id>|<column>, with envelope version 2.1."
      >
        <div className={styles.stack}>
          <div className={styles.inputs}>
            <Field label="Title">
              {({ id }) => <TextInput id={id} value={text.title} maxLength={200} onChange={(e) => setText({ ...text, title: e.target.value })} />}
            </Field>
            <Field label="Notes">
              {({ id }) => <TextInput id={id} value={text.body} maxLength={400} onChange={(e) => setText({ ...text, body: e.target.value })} />}
            </Field>
          </div>
          <div>
            <Button
              variant="primary"
              disabled={state.families.length !== 2 || busy}
              onClick={() =>
                step(async () => {
                  commit(await encryptRecord(state, text), { fields: "Encrypted" }, "Title and notes encrypted.");
                })
              }
            >
              {state.record ? "Encrypt again" : "Encrypt"}
            </Button>
            {state.families.length !== 2 ? <p className={styles.note}>Create the two families first.</p> : null}
            {state.record ? <p className={styles.note}>Encrypting again draws fresh nonces, so every byte after the first four changes.</p> : null}
          </div>
          {state.record && a ? (
            <>
              <dl className={styles.facts}>
                <dt>Record id</dt>
                <dd>{state.record.id}</dd>
                <dt>Context</dt>
                <dd>{recordContext(state.record.id, TITLE_COLUMN)}</dd>
                <dt>Associated data</dt>
                <dd>
                  bytes {toHex(envelopeHeader(SLOT_STANDARD, a.keys.epoch))}, then |{fieldAad(a.id, recordContext(state.record.id, TITLE_COLUMN))}
                </dd>
                <dt>HKDF info</dt>
                <dd>{HKDF_LABEL} then the associated data</dd>
              </dl>
              {subkey ? (
                <details className={styles.details}>
                  <summary>Show the derived subkey</summary>
                  <ByteView label="Title subkey (never stored)" bytes={subkey} layout="key" />
                </details>
              ) : null}
              <ByteView label="Title ciphertext" bytes={state.record.blobs.title} layout="field" />
              <ByteView label="Notes ciphertext" bytes={state.record.blobs.body} layout="field" />
            </>
          ) : null}
        </div>
      </Panel>

      <section className={styles.section} aria-labelledby="encryption-lab-experiments">
        <div>
          <h3 id="encryption-lab-experiments" className={styles.sectionTitle}>
            Experiments
          </h3>
          <p className={styles.sectionHint}>
            Predict, then run. Each run works on the bytes above and shows the read step by step, as the server makes it. The last one
            changes Family A's keys.
          </p>
        </div>
        <ol className={styles.experiments}>
          {EXPERIMENTS.map((def, i) => (
            <ExperimentCard key={def.id} def={def} index={i} state={state} version={version} ready={ready} onChange={onExperimentChange} />
          ))}
        </ol>
      </section>

      <Panel
        title="Check these bytes with the server's code"
        hint="This Python reads the title ciphertext with Family A's current keys and the real FamilyCipher. Run it from a checkout of the repository with the backend's dependencies installed. It should print the title."
      >
        {ready && a && state.record ? (
          <Output
            label="Python"
            wrap
            value={pythonCheck({ keys: a.keys, familyId: a.id, recordId: state.record.id, blob: state.record.blobs.title })}
          />
        ) : (
          <p className={styles.note}>Appears once both set-up steps are done.</p>
        )}
      </Panel>
    </div>
  );
}
