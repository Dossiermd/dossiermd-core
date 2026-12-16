import clsx from "clsx";
import { useCopy } from "../kit";
import { type PartName, fieldParts, keyParts, toHex, wrapParts } from "./envelope";
import styles from "./encryption.module.css";

const PART_LABEL: Record<PartName, string> = {
  version: "Version",
  nonce: "Nonce",
  ciphertext: "Ciphertext",
  tag: "Tag",
  key: "Key",
};

const GROUP = 4;

/** Stored bytes as grouped hex, cut into their labelled parts. */
export function ByteView({
  label,
  bytes,
  layout,
  highlight,
}: {
  label: string;
  bytes: Uint8Array;
  layout: "field" | "wrap" | "key";
  /** Index of a byte to mark as changed. */
  highlight?: number;
}) {
  const { copied, copy } = useCopy();
  const parts = layout === "field" ? fieldParts(bytes) : layout === "wrap" ? wrapParts(bytes) : keyParts(bytes);
  return (
    <figure className={styles.bytes}>
      <figcaption className={styles.bytesHead}>
        <span className={styles.bytesLabel}>{label}</span>
        <span className={styles.bytesLen}>{bytes.length} bytes</span>
        <button type="button" className={styles.copy} onClick={() => copy(toHex(bytes))} aria-label={`Copy ${label} as hex`}>
          {copied ? "Copied" : "Copy hex"}
        </button>
        <span className={styles.srOnly} role="status">
          {copied ? "Copied to the clipboard" : ""}
        </span>
      </figcaption>
      <dl className={styles.parts}>
        {parts.map((p) => (
          <div key={p.name} className={clsx(styles.part, styles[`part_${p.name}`])}>
            <dt>
              <span className={styles.partName}>{PART_LABEL[p.name]}</span>
              <span className={styles.partMeta}>
                {p.bytes.length} {p.bytes.length === 1 ? "byte" : "bytes"}, from {p.start}
              </span>
            </dt>
            <dd>{p.bytes.length ? <Hex bytes={p.bytes} start={p.start} highlight={highlight} /> : "(none)"}</dd>
          </div>
        ))}
      </dl>
    </figure>
  );
}

function Hex({ bytes, start, highlight }: { bytes: Uint8Array; start: number; highlight?: number }) {
  const groups: number[][] = [];
  for (let i = 0; i < bytes.length; i += GROUP) groups.push(Array.from({ length: Math.min(GROUP, bytes.length - i) }, (_, j) => i + j));
  return (
    <>
      {groups.map((g) => (
        <span key={g[0]} className={styles.group}>
          {g.map((i) => {
            const hex = bytes[i].toString(16).padStart(2, "0");
            return start + i === highlight ? (
              <mark key={i} className={styles.changed} title={`Byte ${start + i}, changed`}>
                {hex}
                <span className={styles.srOnly}> (changed)</span>
              </mark>
            ) : (
              <span key={i}>{hex}</span>
            );
          })}
        </span>
      ))}
    </>
  );
}
