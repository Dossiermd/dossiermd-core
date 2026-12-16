/**
 * The Tier lab: pick a part of a sample medical record and turn "Keep private" on or off; every
 * way out of the system answers at once with "Carries it" or "Leaves it out", a reason and the
 * code that enforces it. All data is in matrix.ts; this file only renders it.
 */
import { useState } from "react";
import clsx from "clsx";
import { Lab, Panel, Segmented, Toggle } from "../kit";
import {
  EXITS,
  GROUPS,
  OPERATOR,
  SAMPLE,
  STATE_TITLE,
  VERDICT_LABEL,
  countSentence,
  stateKey,
  summarySentence,
  type Part,
  type StateKey,
} from "./matrix";
import { CiteList, VerdictBadge } from "./parts";
import styles from "./tiers.module.css";

const PART_OPTIONS = [
  { value: "meta", label: "Type and dates" },
  { value: "content", label: "Name and notes" },
] as const satisfies readonly { value: Part; label: string }[];

const STATE_TEXT: Record<StateKey, string> = {
  meta: "Plaintext columns. The server can list, sort and filter on them without opening a key.",
  metaPrivate:
    "Still plaintext. Keep private encrypts nothing; it decides which paths may read the row, and filtered paths drop the whole row.",
  content: "Encrypted under the family's key. Automated jobs may read it through the audited boundary.",
  contentPrivate:
    "Encrypted under the same key. No automated job may read it, and paths out of the family leave it out unless the family takes its own copy.",
};

interface State {
  part: Part;
  isPrivate: boolean;
  previous: StateKey | null;
}

const INITIAL: State = { part: "content", isPrivate: false, previous: null };

export default function TierLab() {
  const [state, setState] = useState<State>(INITIAL);
  const update = (next: Partial<Omit<State, "previous">>) =>
    setState((s) => ({ ...s, ...next, previous: stateKey(s.part, s.isPrivate) }));
  return (
    <Lab
      title="Tier lab"
      summary="Choose a part of a sample record and turn Keep private on or off. Every way out of the system answers at once, and each answer links to the code that enforces it."
      onReset={() => setState(INITIAL)}
    >
      {() => <Body state={state} update={update} />}
    </Lab>
  );
}

function Body({ state, update }: { state: State; update: (next: Partial<Omit<State, "previous">>) => void }) {
  const { part, isPrivate, previous } = state;
  const key = stateKey(part, isPrivate);
  const sentence = summarySentence(key);
  const changed = (id: string) => {
    if (!previous || previous === key) return false;
    const exit = EXITS.find((e) => e.id === id);
    return exit ? exit.cells[previous].verdict !== exit.cells[key].verdict : false;
  };

  return (
    <>
      <div className={styles.top}>
        <SampleRecord part={part} isPrivate={isPrivate} />
        <Panel title="Set the record" tone="sunken">
          <div className={styles.controls}>
            <Segmented label="Look at" options={PART_OPTIONS} value={part} onChange={(p) => update({ part: p })} />
            <Toggle
              label="Keep private"
              hint="Sets exclude_from_processing on the record's row. Name and notes on a private row are Tier 2."
              checked={isPrivate}
              onChange={(v) => update({ isPrivate: v })}
            />
            <div className={styles.result}>
              <p className={styles.resultTier}>{STATE_TITLE[key]}</p>
              <p className={styles.resultText}>{STATE_TEXT[key]}</p>
              <p className={styles.resultCount} aria-hidden="true">
                {countSentence(key)}
              </p>
              <div className={styles.strip} aria-hidden="true">
                {EXITS.map((e) => (
                  <span
                    key={e.id}
                    className={clsx(styles.mark, styles[`mark_${e.cells[key].verdict}`])}
                    title={`${e.name}: ${VERDICT_LABEL[e.cells[key].verdict]}`}
                  />
                ))}
              </div>
            </div>
          </div>
        </Panel>
      </div>

      <p className={styles.srOnly} role="status" aria-live="polite">
        {sentence}
      </p>

      {GROUPS.map((group) => (
        <section key={group.id} className={styles.group} aria-labelledby={`tier-group-${group.id}`}>
          <h3 id={`tier-group-${group.id}`} className={styles.groupHead}>
            {group.title}
          </h3>
          <p className={styles.groupHint}>{group.hint}</p>
          <ul className={styles.exits}>
            {EXITS.filter((e) => e.group === group.id).map((exit) => {
              const cell = exit.cells[key];
              return (
                // Re-keyed when its verdict changes, so the highlight replays on every change.
                <li
                  key={changed(exit.id) ? `${exit.id}-${key}` : exit.id}
                  className={clsx(styles.exit, changed(exit.id) && styles.changed)}
                >
                  <div>
                    <h4 className={styles.exitName}>{exit.name}</h4>
                    <p className={styles.exitWhen}>{exit.when}</p>
                  </div>
                  <div className={styles.exitResult}>
                    <VerdictBadge verdict={cell.verdict} />
                    <p className={styles.reason}>{cell.reason}</p>
                    <CiteList cites={exit.cites} />
                  </div>
                </li>
              );
            })}
          </ul>
        </section>
      ))}

      <Panel
        title="What the operator of the server can read"
        hint="Not a way out, but the limit under all of them: DossierMD encrypts on the server, with keys the operator controls. It is not end-to-end encrypted."
        tone="focus"
      >
        <div className={styles.operatorBody}>
          <VerdictBadge verdict="operator" />
          <p className={styles.reason}>{OPERATOR.cells[key]}</p>
          <CiteList cites={OPERATOR.cites} />
        </div>
      </Panel>
    </>
  );
}

function SampleRecord({ part, isPrivate }: { part: Part; isPrivate: boolean }) {
  const contentTier = isPrivate ? "Tier 2 · encrypted, private" : "Tier 1 · encrypted";
  return (
    <figure className={styles.record} aria-label="Sample record">
      <div className={styles.recordHead}>
        <span className={styles.recordTitle}>Sample record</span>
        <span className={styles.recordWho}>A condition recorded for {SAMPLE.person}</span>
      </div>
      <div className={clsx(styles.fieldGroup, part === "meta" && styles.fieldGroupOn)}>
        <p className={styles.groupLabel}>
          Plaintext columns <span className={styles.tierChip}>Tier 0</span>
          {part === "meta" ? <span className={styles.srOnly}>(selected)</span> : null}
        </p>
        <dl>
          {SAMPLE.meta.map((f) => (
            <div key={f.label} className={styles.fieldRow}>
              <dt>{f.label}</dt>
              <dd>{f.value}</dd>
            </div>
          ))}
          <div className={styles.fieldRow}>
            <dt>Keep private</dt>
            <dd>{isPrivate ? "On" : "Off"}</dd>
          </div>
        </dl>
      </div>
      <div className={clsx(styles.fieldGroup, part === "content" && styles.fieldGroupOn)}>
        <p className={styles.groupLabel}>
          Encrypted columns <span className={clsx(styles.tierChip, isPrivate && styles.tierChip2)}>{contentTier}</span>
          {part === "content" ? <span className={styles.srOnly}>(selected)</span> : null}
        </p>
        <dl>
          {SAMPLE.content.map((f) => (
            <div key={f.label} className={styles.fieldRow}>
              <dt>{f.label}</dt>
              <dd>{f.value}</dd>
            </div>
          ))}
        </dl>
      </div>
      <figcaption className={styles.lockNote}>
        Shown decrypted, as the family sees it in the app. In the database the name and notes are AES-256-GCM ciphertext
        under the family's key; the rest, the Keep private flag included, is plaintext.
      </figcaption>
    </figure>
  );
}
