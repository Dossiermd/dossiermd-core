import clsx from "clsx";
import {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react";
import { Chevron, Cross, ShapeGlyph, type Shape } from "./glyphs";
import { onPartKeyDown, partIds, useSelection } from "./selection";
import tokens from "./tokens.module.css";
import styles from "./diagram.module.css";

export type Collapse = "sm" | "md" | "lg" | "never";

const COLLAPSE_CLASS: Record<Collapse, string | undefined> = {
  sm: styles.collapseSm,
  md: styles.collapseMd,
  lg: styles.collapseLg,
  never: styles.noCollapse,
};

// Depth 0 means "not inside a flow yet": the outermost Flow or Grid draws the canvas
// whose width the container queries measure.
const Depth = createContext(0);

/**
 * The outermost canvas. The container queries give the right layout on first paint for
 * the usual widths. After hydration it also measures itself: if a row still does not fit
 * (nodes never shrink below their text), every collapsible row in it turns vertical, and
 * turns back once the canvas is clearly wider than where it gave up.
 */
function Canvas({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [fitAt, setFitAt] = useState<number | null>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    const check = () => {
      const width = el.clientWidth;
      setFitAt((at) => {
        if (at !== null) return width > at + 32 ? null : at;
        return el.scrollWidth > width + 1 ? width : null;
      });
    };
    const observer = new ResizeObserver(check);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  // A re-check after un-collapsing, in case the row still does not fit at this width.
  useEffect(() => {
    const el = ref.current;
    if (el && fitAt === null && el.scrollWidth > el.clientWidth + 1) setFitAt(el.clientWidth);
  }, [fitAt]);
  return (
    <div ref={ref} className={clsx(styles.canvas, fitAt !== null && styles.fit)}>
      {children}
    </div>
  );
}

function InCanvas({ children }: { children: ReactNode }) {
  const depth = useContext(Depth);
  const inner = <Depth.Provider value={depth + 1}>{children}</Depth.Provider>;
  return depth === 0 ? <Canvas>{inner}</Canvas> : inner;
}

/**
 * Lays its children out in a line with arrows between them. A row turns into a column
 * when the diagram is narrower than `collapse` (sm 480px, md 640px, lg 800px), or
 * whenever it does not fit. `collapse="never"` keeps a row a row (the canvas scrolls).
 */
export function Flow({
  direction = "row",
  collapse = "md",
  children,
}: {
  direction?: "row" | "column";
  collapse?: Collapse;
  children: ReactNode;
}) {
  return (
    <InCanvas>
      <div
        className={clsx(
          styles.flow,
          direction === "column" ? styles.flowColumn : COLLAPSE_CLASS[collapse],
        )}
      >
        {children}
      </div>
    </InCanvas>
  );
}

/** Several things side by side in one position of a flow: a fan-in or a fan-out. */
export function Stack({ label, children }: { label?: string; children: ReactNode }) {
  return (
    <div className={styles.stack} role={label ? "group" : undefined} aria-label={label}>
      {label && (
        <span className={styles.stackLabel} aria-hidden="true">
          {label}
        </span>
      )}
      {children}
    </div>
  );
}

/**
 * A dashed outline: a network or trust boundary. What is inside runs in one place (a
 * phone, a server, a container network); crossing the line means crossing that boundary.
 * Its children are laid out as a Flow in `direction`.
 */
export function Boundary({
  label,
  direction = "row",
  collapse = "md",
  children,
}: {
  label: string;
  direction?: "row" | "column";
  collapse?: Collapse;
  children: ReactNode;
}) {
  return (
    <div className={styles.boundary} role="group" aria-label={label}>
      <span className={styles.boundaryLabel} aria-hidden="true">
        {label}
      </span>
      <Flow direction={direction} collapse={collapse}>
        {children}
      </Flow>
    </div>
  );
}

/** A grid of nodes, for a matrix of cells. It drops to two columns, then one, when narrow. */
export function Grid({ columns = 3, children }: { columns?: number; children: ReactNode }) {
  return (
    <InCanvas>
      <div className={styles.grid} style={{ "--dg-cols": columns } as CSSProperties}>
        {children}
      </div>
    </InCanvas>
  );
}

/** Props a selectable element needs, or null if it is not a part (or not yet interactive). */
function usePartButton(part: string | undefined) {
  const sel = useSelection();
  if (!part || !sel) return { current: false, button: null };
  const ids = partIds(sel.idBase, part);
  const current = sel.selected === part;
  if (!sel.interactive) return { current, button: null };
  return {
    current,
    button: {
      type: "button" as const,
      id: ids.button,
      "data-dm-part": part,
      "aria-controls": ids.detail,
      "aria-expanded": current || sel.showAll,
      onClick: () => sel.select(part),
      onKeyDown: onPartKeyDown,
    },
  };
}

/**
 * A thing in a diagram: a service, a store, a person, a device, a file, a key or a network
 * hop. `label` is a short noun; `sub` an optional second line. Children are chips (Datum,
 * Key) shown inside it. With `part` it is selectable and shows its <Detail>.
 */
export function Node({
  shape = "service",
  label,
  sub,
  part,
  focus = false,
  children,
}: {
  shape?: Shape;
  label: string;
  sub?: string;
  part?: string;
  focus?: boolean;
  children?: ReactNode;
}) {
  const { current, button } = usePartButton(part);
  const className = clsx(
    tokens.tokens,
    styles.node,
    styles[`shape-${shape}`],
    focus && styles.nodeFocus,
    part && styles.part,
    current && part && styles.partCurrent,
  );
  const inner = (
    <>
      <span className={styles.nodeHead}>
        <span className={styles.nodeGlyph}>
          <ShapeGlyph shape={shape} />
        </span>
        <span className={styles.nodeText}>
          <span className={styles.nodeLabel}>{label}</span>
          {sub && <span className={styles.nodeSub}>{sub}</span>}
        </span>
      </span>
      {children && <span className={styles.nodeBody}>{children}</span>}
    </>
  );
  if (button) {
    return (
      <button {...button} className={className}>
        {inner}
      </button>
    );
  }
  return <span className={className}>{inner}</span>;
}

/**
 * The connector between two things in a flow, pointing in the flow's direction. `label`
 * names what moves or how ("HTTPS", "wrapped DEK"). `never` draws a path that must never
 * happen, in clay with a cross. With `part` its label is selectable.
 */
export function Arrow({
  label,
  part,
  never = false,
}: {
  label?: string;
  part?: string;
  never?: boolean;
}) {
  const { current, button } = usePartButton(part);
  let labelNode: ReactNode = null;
  if (button && label) {
    labelNode = (
      <button
        {...button}
        className={clsx(styles.arrowLabel, styles.arrowPart, styles.part, current && styles.partCurrent)}
      >
        {label}
      </button>
    );
  } else if (label) {
    labelNode = (
      <span
        className={clsx(styles.arrowLabel, part && styles.arrowPart, part && current && styles.partCurrent)}
      >
        {label}
      </span>
    );
  }
  return (
    <span className={clsx(styles.arrow, never && styles.never)}>
      {labelNode}
      <span className={styles.shaft} aria-hidden="true">
        {never && (
          <span className={styles.cross}>
            <Cross />
          </span>
        )}
        <Chevron />
      </span>
      <span className={styles.srOnly}>{never ? " (this never happens) " : " leads to "}</span>
    </span>
  );
}
