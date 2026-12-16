import clsx from "clsx";
import type { ReactNode } from "react";
import { toHex } from "./envelope";
import type { FamilyLabel, LabState } from "./experiments";
import styles from "./encryption.module.css";

/** What the last action changed, so the diagram can mark it. Keys: "master", "A", "B", "fields". */
export type Touched = Partial<Record<"master" | FamilyLabel | "fields", string>>;

function fingerprint(b: Uint8Array): string {
  const hex = toHex(b.subarray(0, 4));
  return `${hex.slice(0, 4)} ${hex.slice(4)} …`;
}

function short(id: string): string {
  return `${id.slice(0, 8)}…`;
}

function Node({
  kind,
  tone,
  empty,
  badge,
  pulse,
  children,
  className,
}: {
  kind: string;
  tone: "master" | "dek" | "sub" | "field";
  empty?: boolean;
  badge?: string;
  pulse?: number;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div key={pulse} className={clsx(styles.node, styles[`node_${tone}`], empty && styles.node_empty, badge && styles.fresh, className)}>
      <p className={styles.nodeKind}>
        {kind}
        {badge ? <span className={styles.badge}>{badge}</span> : null}
      </p>
      {children}
    </div>
  );
}

/** One sentence that says what the diagram shows, for screen readers and as its caption. */
export function describe(state: LabState): string {
  if (!state.master) return "Nothing has been made yet. Start with step 1.";
  const parts = [`A master key (generation ${state.master.generation}) is in the page.`];
  if (state.families.length === 2) {
    const [a, b] = state.families;
    parts.push(`It wraps two data keys: Family A's (key version ${a.keyVersion}) and Family B's (key version ${b.keyVersion}).`);
  } else {
    parts.push("No family exists yet.");
  }
  if (state.record) {
    parts.push("Family A's data key derives a subkey for one record, and that subkey encrypts the record's title and notes. Family B holds no record.");
  }
  return parts.join(" ");
}

/** The key hierarchy as it stands in the lab: master key, two data keys, one record's subkey and fields. */
export function Hierarchy({ state, touched, pulse }: { state: LabState; touched: Touched; pulse: number }) {
  const a = state.families.find((f) => f.label === "A");
  const b = state.families.find((f) => f.label === "B");
  const rec = state.record;
  return (
    <figure className={styles.map}>
      <div className={styles.mapGrid}>
        <Node kind="Master key" tone="master" empty={!state.master} badge={touched.master} pulse={pulse} className={styles.span}>
          {state.master ? (
            <>
              <p className={styles.nodeMain}>Generation {state.master.generation}</p>
              <p className={styles.nodeMono}>{fingerprint(state.master.key)}</p>
              <p className={styles.nodeFoot}>32 bytes, held by the KMS. Here, in this page.</p>
            </>
          ) : (
            <p className={styles.nodeFoot}>Not made yet</p>
          )}
        </Node>

        <div className={styles.branch} aria-hidden="true">
          <span className={styles.edge}>wraps · AES-256-GCM</span>
        </div>

        {([a, b] as const).map((f, i) => {
          const label = (["A", "B"] as const)[i];
          return (
            <Node key={label} kind={`Family ${label} data key`} tone="dek" empty={!f} badge={touched[label]} pulse={pulse}>
              {f ? (
                <>
                  <p className={styles.nodeMain}>Key version {f.keyVersion}</p>
                  <p className={styles.nodeMono}>{fingerprint(f.dek)}</p>
                  <p className={styles.nodeFoot}>Stored only wrapped</p>
                </>
              ) : (
                <p className={styles.nodeFoot}>Not made yet</p>
              )}
            </Node>
          );
        })}

        <div className={styles.down} aria-hidden="true">
          <span className={styles.edge}>derives · HKDF-SHA256</span>
        </div>
        <div aria-hidden="true" />

        <Node kind="Record subkey" tone="sub" empty={!rec}>
          {rec && a ? (
            <>
              <p className={styles.nodeMono}>record:{short(rec.id)}</p>
              <p className={styles.nodeFoot}>Derived again on every read. Never stored.</p>
            </>
          ) : (
            <p className={styles.nodeFoot}>No record encrypted yet</p>
          )}
        </Node>
        <p className={styles.emptyCol}>Family B holds no record. It is where the move experiment takes a ciphertext.</p>

        <div className={styles.down} aria-hidden="true">
          <span className={styles.edge}>encrypts · AES-256-GCM</span>
        </div>
        <div aria-hidden="true" />

        <div className={styles.fields}>
          {(["title", "body"] as const).map((name) => (
            <Node key={name} kind={name === "title" ? "Title field" : "Notes field"} tone="field" empty={!rec} badge={touched.fields} pulse={pulse}>
              {rec ? (
                <p className={styles.nodeMono}>
                  {rec.blobs[name].length} bytes · {fingerprint(rec.blobs[name])}
                </p>
              ) : (
                <p className={styles.nodeFoot}>Not encrypted yet</p>
              )}
            </Node>
          ))}
        </div>
        <div aria-hidden="true" />
      </div>
      <figcaption className={styles.mapCaption}>{describe(state)}</figcaption>
    </figure>
  );
}
