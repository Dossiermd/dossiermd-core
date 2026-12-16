import clsx from "clsx";
import type { ReactNode } from "react";
import { KeyGlyph, LockClosed, LockOpen, WrappedKeyGlyph } from "./glyphs";
import tokens from "./tokens.module.css";
import styles from "./diagram.module.css";

export type Tier = 0 | 1 | 2;
export type DataState = "cipher" | "plain";

export const TIER_NAMES: Record<Tier, string> = {
  0: "operational",
  1: "medical",
  2: "private",
};

const TIER_CLASS: Record<Tier, string> = { 0: styles.t0, 1: styles.t1, 2: styles.t2 };

/**
 * One piece of data at one point in a diagram: its tier (colour and number) and whether
 * it is ciphertext (closed lock, hatched) or plaintext (open lock, plain). The meaning is
 * also written out for screen readers, so it never rests on colour or the glyph alone.
 */
export function Datum({
  tier,
  state,
  children,
}: {
  tier?: Tier;
  state?: DataState;
  children: ReactNode;
}) {
  const said = [
    tier !== undefined ? `Tier ${tier}, ${TIER_NAMES[tier]}` : null,
    state === "cipher" ? "encrypted" : state === "plain" ? "plaintext" : null,
  ].filter(Boolean);
  return (
    <span
      className={clsx(
        tokens.tokens,
        styles.datum,
        tier !== undefined ? TIER_CLASS[tier] : styles.noTier,
        state === "cipher" && styles.cipher,
      )}
    >
      {tier !== undefined && (
        <span className={styles.tierTag} aria-hidden="true">
          {tier}
        </span>
      )}
      {state && (
        <span className={styles.lock} aria-hidden="true">
          {state === "cipher" ? <LockClosed size={13} /> : <LockOpen size={13} />}
        </span>
      )}
      <span className={styles.datumLabel}>{children}</span>
      {said.length > 0 && <span className={styles.srOnly}>{` (${said.join(", ")})`}</span>}
    </span>
  );
}

/**
 * A key. `wrapped` means the key is present only in encrypted (wrapped) form, so it is
 * drawn like ciphertext: hatched, with a padlock on the key's bow.
 */
export function Key({ wrapped = false, children }: { wrapped?: boolean; children: ReactNode }) {
  return (
    <span className={clsx(tokens.tokens, styles.key, wrapped && styles.keyWrapped)}>
      <span className={styles.lock} aria-hidden="true">
        {wrapped ? <WrappedKeyGlyph size={14} /> : <KeyGlyph size={14} />}
      </span>
      <span className={styles.datumLabel}>{children}</span>
      <span className={styles.srOnly}>{wrapped ? " (key, wrapped)" : " (key)"}</span>
    </span>
  );
}
