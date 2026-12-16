/** Small pieces shared by the Tier lab and the static matrix table. */
import clsx from "clsx";
import { VERDICT_LABEL, citeDescription, citeLabel, citeUrl, type Cite, type Verdict } from "./matrix";
import styles from "./tiers.module.css";

const GLYPH: Record<Verdict | "operator", string> = {
  carries: "→",
  leaves: "",
  optIn: "!",
  operator: "i",
};

/** A verdict. The word and the badge's shape carry the meaning; colour only supports them. */
export function VerdictBadge({ verdict, label }: { verdict: Verdict | "operator"; label?: string }) {
  return (
    <span className={clsx(styles.verdict, styles[`verdict_${verdict}`])}>
      <span className={styles.vglyph} aria-hidden="true">
        {GLYPH[verdict]}
      </span>
      {label ?? (verdict === "operator" ? "Can read it" : VERDICT_LABEL[verdict])}
    </span>
  );
}

export function CiteLink({ cite }: { cite: Cite }) {
  return (
    <a href={citeUrl(cite)} aria-label={citeDescription(cite)} title={cite.path}>
      {citeLabel(cite)}
    </a>
  );
}

export function CiteList({ cites }: { cites: readonly Cite[] }) {
  return (
    <ul className={styles.cites} aria-label="Enforced in">
      <li className={styles.citesLabel} aria-hidden="true">
        Enforced in
      </li>
      {cites.map((c) => (
        <li key={`${c.path}:${c.from}`}>
          <CiteLink cite={c} />
        </li>
      ))}
    </ul>
  );
}
