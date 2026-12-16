import type { ReactNode } from "react";
import styles from "./RouteIndex.module.css";

/**
 * The welcome page's "start here" index: one row per kind of reader, with what they will find
 * on the left and the pages to start from on the right. Rows, not cards, so the links read as
 * a table of contents.
 */
export function RouteIndex({ children }: { children: ReactNode }) {
  return <div className={styles.index}>{children}</div>;
}

/** One row. `children` is the Markdown list of starting pages. */
export function Route({ title, summary, children }: { title: string; summary: string; children: ReactNode }) {
  return (
    <section className={styles.route}>
      <div className={styles.head}>
        <h3 className={styles.title}>{title}</h3>
        <p className={styles.summary}>{summary}</p>
      </div>
      <div className={styles.links}>{children}</div>
    </section>
  );
}
