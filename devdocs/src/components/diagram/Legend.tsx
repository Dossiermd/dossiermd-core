import clsx from "clsx";
import { Datum, Key, TIER_NAMES, type Tier } from "./Chips";
import { Chevron, Cross } from "./glyphs";
import tokens from "./tokens.module.css";
import styles from "./diagram.module.css";

export type LegendEntry =
  | "tier0"
  | "tier1"
  | "tier2"
  | "cipher"
  | "plain"
  | "key"
  | "wrapped"
  | "boundary"
  | "arrow"
  | "never";

/** The default set. "never" is added only where a diagram draws a never-path. */
const DEFAULT: LegendEntry[] = [
  "tier0",
  "tier1",
  "tier2",
  "cipher",
  "plain",
  "key",
  "wrapped",
  "boundary",
  "arrow",
];

/** Fixed order, so the legend reads the same on every page whatever `only` asks for. */
const ORDER: LegendEntry[] = [...DEFAULT, "never"];

function Tag({ tier }: { tier: Tier }) {
  return (
    <span className={clsx(styles.tierTag, [styles.t0, styles.t1, styles.t2][tier])} aria-hidden="true">
      {tier}
    </span>
  );
}

function Entry({ entry }: { entry: LegendEntry }) {
  switch (entry) {
    case "tier0":
    case "tier1":
    case "tier2": {
      const tier = Number(entry.slice(4)) as Tier;
      const name = TIER_NAMES[tier];
      return (
        <li>
          <Tag tier={tier} />
          <span>
            Tier {tier}, {name}
          </span>
        </li>
      );
    }
    case "cipher":
      return (
        <li>
          <span aria-hidden="true">
            <Datum tier={1} state="cipher">
              ab12
            </Datum>
          </span>
          <span>Ciphertext</span>
        </li>
      );
    case "plain":
      return (
        <li>
          <span aria-hidden="true">
            <Datum tier={1} state="plain">
              72.4
            </Datum>
          </span>
          <span>Plaintext</span>
        </li>
      );
    case "key":
      return (
        <li>
          <span aria-hidden="true">
            <Key>key</Key>
          </span>
          <span>A key in memory</span>
        </li>
      );
    case "wrapped":
      return (
        <li>
          <span aria-hidden="true">
            <Key wrapped>key</Key>
          </span>
          <span>A key stored wrapped</span>
        </li>
      );
    case "boundary":
      return (
        <li>
          <span className={styles.legendBoundary} aria-hidden="true" />
          <span>Network or trust boundary</span>
        </li>
      );
    case "arrow":
      return (
        <li>
          <span className={styles.legendArrow} aria-hidden="true">
            <Chevron />
          </span>
          <span>Data moves</span>
        </li>
      );
    case "never":
      return (
        <li>
          <span className={clsx(styles.legendArrow, styles.never)} aria-hidden="true">
            <span className={styles.cross}>
              <Cross />
            </span>
            <Chevron />
          </span>
          <span>Never happens</span>
        </li>
      );
  }
}

/**
 * How to read the diagram. The same entries, in the same order and style, on every page.
 * `only` narrows it to the entries a diagram uses; it never reorders or restyles them.
 */
export function Legend({ only }: { only?: LegendEntry[] }) {
  const shown = only ? ORDER.filter((e) => only.includes(e)) : DEFAULT;
  return (
    <div className={clsx(tokens.tokens, styles.legend)}>
      <span className={styles.legendTitle} aria-hidden="true">
        Legend
      </span>
      <ul className={styles.legendList} aria-label="How to read this diagram">
        {shown.map((e) => (
          <Entry key={e} entry={e} />
        ))}
      </ul>
    </div>
  );
}
