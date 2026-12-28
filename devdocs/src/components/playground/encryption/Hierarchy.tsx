import clsx from "clsx";
import type { ReactNode } from "react";
import { toHex } from "./envelope";
import type { FamilyLabel, LabState } from "./experiments";
import styles from "./encryption.module.css";

/** What the last action changed, so the diagram can mark it. Keys: "A", "B", "fields". */
export type Touched = Partial<Record<FamilyLabel | "fields", string>>;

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
  tone: "dek" | "sub" | "field";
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
  if (state.families.length !== 2) return "Nothing has been made yet. Start with step 1.";
  const [a, b] = state.families;
  const parts = [`Two families have their own keys: Family A (key epoch ${a.keys.epoch}) and Family B (key epoch ${b.keys.epoch}).`];
  if (state.record) {
    parts.push("Family A's standard key derives a subkey for each field of one record, and that subkey encrypts the field. Family B holds no record.");
  }
  return parts.join(" ");
}

/** The keys as they stand in the lab: two families' keys, one record's subkeys and fields. */
export function Hierarchy({ state, touched, pulse }: { state: LabState; touched: Touched; pulse: number }) {
  const a = state.families.find((f) => f.label === "A");
  const b = state.families.find((f) => f.label === "B");
  const rec = state.record;
  return (
    <figure className={styles.map}>
      <div className={styles.mapGrid}>
        {([a, b] as const).map((f, i) => {
          const label = (["A", "B"] as const)[i];
          return (
            <Node key={label} kind={`Family ${label} standard key`} tone="dek" empty={!f} badge={touched[label]} pulse={pulse}>
              {f ? (
                <>
                  <p className={styles.nodeMain}>Key epoch {f.keys.epoch}</p>
                  <p className={styles.nodeMono}>{fingerprint(f.keys.standard)}</p>
                  <p className={styles.nodeFoot}>Held by its members. The server stores no copy it can open.</p>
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

        <Node kind="Field subkeys" tone="sub" empty={!rec}>
          {rec && a ? (
            <>
              <p className={styles.nodeMono}>record:{short(rec.id)}</p>
              <p className={styles.nodeFoot}>One for each field. Derived again on every read. Never stored.</p>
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
