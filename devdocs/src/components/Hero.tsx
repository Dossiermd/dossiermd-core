import type { ReactNode } from "react";
import Link from "@docusaurus/Link";
import styles from "./Hero.module.css";

type Action = { label: string; to: string };

/**
 * The welcome page's opening, in the marketing site's hero style: a dark forest band, a
 * small label, a two-line headline with the second line in sand, a lead paragraph and two
 * actions (a button and a text link).
 */
export default function Hero({
  eyebrow,
  title,
  accent,
  primary,
  secondary,
  children,
}: {
  eyebrow: string;
  title: string;
  accent: string;
  primary: Action;
  secondary: Action;
  children: ReactNode;
}) {
  return (
    <header className={styles.hero}>
      <p className={styles.eyebrow}>
        <span aria-hidden="true" />
        {eyebrow}
      </p>
      <h1 className={styles.title}>
        {title} <span className={styles.accent}>{accent}</span>
      </h1>
      <div className={styles.lead}>{children}</div>
      <div className={styles.actions}>
        <Link className={styles.button} to={primary.to}>
          {primary.label}
          <Arrow />
        </Link>
        <Link className={styles.textLink} to={secondary.to}>
          {secondary.label}
          <Arrow />
        </Link>
      </div>
    </header>
  );
}

function Arrow() {
  return (
    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
      <path d="M5 12h14M13 6l6 6-6 6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
