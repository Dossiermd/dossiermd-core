import Link from "@docusaurus/Link";
import styles from "./DiataxisMap.module.css";

/**
 * The four kinds of page, drawn as the Diátaxis map they come from: what the reader is doing
 * (learning or working) across, and what the page gives them (steps or understanding) down.
 * On a phone the axes collapse and each quadrant states its own place on them.
 */
const QUADRANTS = [
  {
    title: "Tutorials",
    href: "/tutorials",
    place: "For learning, by doing",
    text: "Guided lessons from start to finish. Follow one to get a working result.",
  },
  {
    title: "How-to guides",
    href: "/how-to",
    place: "For working, by doing",
    text: "Steps for one goal, such as rotating a key or adding an endpoint.",
  },
  {
    title: "Explanation",
    href: "/explanation",
    place: "For learning, by understanding",
    text: "The architecture, the security design and the reasoning behind them.",
  },
  {
    title: "Reference",
    href: "/reference",
    place: "For working, by understanding",
    text: "Every setting, command, format, endpoint and CI gate, described completely.",
  },
];

export default function DiataxisMap() {
  return (
    <nav className={styles.map} aria-label="The four kinds of page">
      <span className={styles.colLabel} aria-hidden="true">
        When you are learning
      </span>
      <span className={styles.colLabel} aria-hidden="true">
        When you are working
      </span>
      <span className={styles.rowLabel} aria-hidden="true">
        Doing
      </span>
      <span className={styles.rowLabel} aria-hidden="true">
        Understanding
      </span>
      {QUADRANTS.map((q) => (
        <Link key={q.href} to={q.href} className={styles.quadrant}>
          <span className={styles.place}>{q.place}</span>
          <span className={styles.title}>{q.title}</span>
          <span className={styles.text}>{q.text}</span>
        </Link>
      ))}
    </nav>
  );
}
