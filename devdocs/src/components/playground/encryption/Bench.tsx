import clsx from "clsx";
import { useEffect, useRef, useState } from "react";
import { Button, Field, Output, Panel, TextInput } from "../kit";
import { ByteView } from "./ByteView";
import { deriveSubkey, fieldAad, hasWebCrypto, hkdfInfo, pythonCheck, recordContext, TITLE_COLUMN, wrapAad } from "./envelope";
import {
  EXPERIMENTS,
  type ExperimentDef,
  type FieldName,
  type LabState,
  createFamilies,
  emptyState,
  encryptRecord,
  generateMaster,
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

  // The record's subkey, derived again whenever the keys or the record change.
  useEffect(() => {
    const fa = state.families.find((f) => f.label === "A");
    if (!state.record || !fa) return setSubkey(null);
    let live = true;
    void deriveSubkey(fa.dek, fieldAad(fa.id, recordContext(state.record.id, TITLE_COLUMN))).then((k) => live && setSubkey(k));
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

  function onExperimentChange(next: LabState, def: ExperimentDef): number {
    if (def.id === "rotate-master") return commit(next, { master: "New key", A: "Rewrapped", B: "Rewrapped" }, "Master key rotated.");
    return commit(next, { A: "New key", fields: "Re-encrypted" }, "Family A's data key rotated.");
  }

  return (
    <div className={styles.stack}>
      <p className={styles.srOnly} role="status">
        {announce}
      </p>

      <Panel title="The key hierarchy, as it stands" hint="This map follows what you do below. A badge marks what the last step changed." tone="sunken">
        <Hierarchy state={state} touched={touched} pulse={pulse} />
      </Panel>

      <Panel
        title={<Step n={1} done={Boolean(state.master)}>Make a master key</Step>}
        hint="32 random bytes from crypto.getRandomValues. On a server this key belongs to the KMS: the key service container, or DM_MASTER_KEY with the local backend. It never touches a field."
        actions={
          <Button variant="primary" disabled={Boolean(state.master) || busy} onClick={() => commit(generateMaster(state), { master: "New" }, "Master key made.")}>
            Generate master key
          </Button>
        }
      >
        {state.master ? <ByteView label={`Master key, generation ${state.master.generation}`} bytes={state.master.key} layout="key" /> : null}
      </Panel>

      <Panel
        title={<Step n={2} done={state.families.length === 2}>Create two families</Step>}
        hint="Each family gets its own 32-byte data key. The master key wraps it with AES-256-GCM, bound to family:<id>, and only the wrapped form is stored."
        actions={
          <Button
            variant="primary"
            disabled={!state.master || state.families.length === 2 || busy}
            onClick={() =>
              step(async () => {
                commit(await createFamilies(state), { A: "New", B: "New" }, "Family A and Family B created, each with a wrapped data key.");
              })
            }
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
                  <dt>Wrap bound to</dt>
                  <dd>{wrapAad(f.id)}</dd>
                  <dt>Key version</dt>
                  <dd>{f.keyVersion}</dd>
                </dl>
                <ByteView label="Wrapped data key (what the database stores)" bytes={f.wrapped} layout="wrap" />
                <details className={styles.details}>
                  <summary>Show the unwrapped data key</summary>
                  <ByteView label={`Family ${f.label} data key`} bytes={f.dek} layout="key" />
                </details>
              </div>
            ))}
          </div>
        ) : !state.master ? (
          <p className={styles.note}>Make the master key first.</p>
        ) : null}
      </Panel>

      <Panel
        title={<Step n={3} done={Boolean(state.record)}>Encrypt a record in Family A</Step>}
        hint="Both fields are sealed under a subkey derived from Family A's data key and the record's context, record:<id>, with envelope version 2."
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
            {state.record ? <p className={styles.note}>Encrypting again draws fresh nonces, so every byte after the version changes.</p> : null}
          </div>
          {state.record && a ? (
            <>
              <dl className={styles.facts}>
                <dt>Record id</dt>
                <dd>{state.record.id}</dd>
                <dt>Context</dt>
                <dd>{recordContext(state.record.id, TITLE_COLUMN)}</dd>
                <dt>Associated data</dt>
                <dd>{fieldAad(a.id, recordContext(state.record.id, TITLE_COLUMN))}</dd>
                <dt>HKDF info</dt>
                <dd>{hkdfInfo(fieldAad(a.id, recordContext(state.record.id, TITLE_COLUMN)))}</dd>
              </dl>
              {subkey ? (
                <details className={styles.details}>
                  <summary>Show the derived subkey</summary>
                  <ByteView label="Record subkey (never stored)" bytes={subkey} layout="key" />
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
            Predict, then run. Each run works on the bytes above and shows the read step by step, as the server makes it. The last two
            change the lab's keys.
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
        hint="This Python reads the lab's current master key, Family A's wrapped data key and the title ciphertext with the real LocalKMS and FamilyCipher. Run it from a checkout of the repository with the backend's dependencies installed. It should print the title."
      >
        {ready && a && state.master && state.record ? (
          <Output
            label="Python"
            wrap
            value={pythonCheck({ masterKey: state.master.key, familyId: a.id, wrappedDek: a.wrapped, recordId: state.record.id, blob: state.record.blobs.title })}
          />
        ) : (
          <p className={styles.note}>Appears once the three set-up steps are done.</p>
        )}
      </Panel>
    </div>
  );
}
