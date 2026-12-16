// Small pieces shared by the system map and the egress map. They draw in the diagram
// language (src/components/diagram/README.md) with its --dg-* tokens, which every <Diagram>
// plate defines, so they follow light and dark mode with the rest of the figure.
import clsx from "clsx";
import { useCallback, useState, type MouseEvent, type ReactNode } from "react";
import styles from "./sysmap.module.css";

/**
 * Which part is selected, for drawing the connectors of the selected part. The library owns
 * the selection itself; its part buttons carry `data-dm-part`, and the arrow keys select by
 * clicking, so one delegated click handler sees every change.
 */
export function usePicked(initial: string) {
  const [picked, setPicked] = useState(initial);
  const onClick = useCallback((event: MouseEvent<HTMLElement>) => {
    const part = (event.target as Element).closest("[data-dm-part]");
    const name = part?.getAttribute("data-dm-part");
    if (name) setPicked(name);
  }, []);
  return [picked, onClick] as const;
}

/** A chevron the size and stroke of the library's arrowhead. */
export function Chevron({ down = false }: { down?: boolean }) {
  return (
    <svg
      className={clsx(styles.chevron, down && styles.chevronDown)}
      width="9"
      height="12"
      viewBox="0 0 9 12"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M1.5 1.5 7 6l-5.5 4.5" />
    </svg>
  );
}

/**
 * A dashed boundary drawn as a box, like the library's <Boundary>, but laid out by the
 * caller's own grid class. Dashed means a network or trust boundary, and nothing else.
 */
export function Bound({
  label,
  id,
  className,
  children,
}: {
  label: string;
  id?: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={clsx(styles.bound, className)} role="group" aria-label={label} data-sm={id}>
      <span className={styles.boundLabel} aria-hidden="true">
        {label}
      </span>
      {children}
    </div>
  );
}

/**
 * A vertical connector with its label beside it, in the page flow. It is the text form of a
 * link: always present without scripting and on narrow plates, and kept (invisible) to hold
 * the gap where the drawn lines take over.
 */
export function Down({
  label,
  small = false,
  flowOnly = false,
}: {
  label?: string;
  small?: boolean;
  /** Takes no room once the lines are drawn: for a link the grid leaves no gap for. */
  flowOnly?: boolean;
}) {
  return (
    <div className={clsx(styles.down, small && styles.downSmall, flowOnly && styles.downFlowOnly)}>
      <span className={styles.downShaft} aria-hidden="true">
        <Chevron down />
      </span>
      {label && <span className={styles.downLabel}>{label}</span>}
    </div>
  );
}
