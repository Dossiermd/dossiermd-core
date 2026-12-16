import clsx from "clsx";
import {
  Children,
  Fragment,
  isValidElement,
  type CSSProperties,
  type ReactElement,
  type ReactNode,
} from "react";
import { Boundary } from "./Flow";
import { ShapeGlyph, type Shape } from "./glyphs";
import { onPartKeyDown, partIds, useSelection } from "./selection";
import tokens from "./tokens.module.css";
import base from "./diagram.module.css";
import styles from "./steps.module.css";

type StepProps = {
  /** The step's name for selection; unique within the diagram. */
  part: string;
  /** What happens at this step, as a short phrase: "Sealed at the boundary". */
  title: string;
  /** Where it happens, as a short noun: "Phone", "API container". */
  where?: string;
  shape?: Shape;
  /** A <Carries> with the data's state at this step, then the step's detail text. */
  children?: ReactNode;
};

/**
 * The data as it stands at one step: a row of <Datum> and <Key> chips drawn on the spine.
 * Put it first inside a <Step>; the rest of the step is its detail text.
 */
export function Carries(_props: { children: ReactNode }): ReactElement | null {
  return null; // Rendered by <Steps>.
}

/** One stop on a <Steps> spine. Rendered by <Steps>. */
export function Step(_props: StepProps): ReactElement | null {
  return null;
}

type Flat = { step: ReactElement<StepProps>; group: number | null };
type Group = { label: string; first: number; last: number };

function flatten(children: ReactNode) {
  const steps: Flat[] = [];
  const groups: Group[] = [];
  const take = (node: ReactNode, group: number | null) => {
    Children.forEach(node, (child) => {
      if (!isValidElement(child)) return;
      if (child.type === Step) {
        steps.push({ step: child as ReactElement<StepProps>, group });
      } else if (child.type === Boundary && group === null) {
        const props = child.props as { label: string; children: ReactNode };
        const index = groups.length;
        groups.push({ label: props.label, first: steps.length, last: steps.length - 1 });
        take(props.children, index);
        groups[index].last = steps.length - 1;
      } else if (child.type === Boundary) {
        // A boundary inside a boundary is not drawn on a spine; its steps join the outer one.
        take((child.props as { children: ReactNode }).children, group);
      } else if (child.type === Fragment) {
        take((child.props as { children: ReactNode }).children, group);
      }
    });
  };
  take(children, null);
  return { steps, groups: groups.filter((g) => g.last >= g.first) };
}

function split(children: ReactNode) {
  let carries: ReactNode = null;
  const rest: ReactNode[] = [];
  Children.forEach(children, (child) => {
    if (isValidElement(child) && child.type === Carries) {
      carries = (child.props as { children: ReactNode }).children;
    } else {
      rest.push(child);
    }
  });
  return { carries, rest };
}

const pad = (n: number) => String(n).padStart(2, "0");

/**
 * A sequence of steps on a vertical spine, each selectable, with its detail beside the
 * spine on a wide page and under its step on a narrow one. Wrap a run of steps in a
 * <Boundary> to draw a dashed boundary around them. Use inside a <Diagram>.
 */
export function Steps({ children }: { children: ReactNode }) {
  const sel = useSelection();
  const { steps, groups } = flatten(children);
  const n = steps.length;
  const showAll = !sel || sel.showAll;
  const groupAt = new Map(groups.map((g, i) => [g.first, i]));

  return (
    <div className={clsx(tokens.tokens, styles.wrap)}>
      <div
        className={clsx(styles.steps, showAll && styles.all)}
        style={{ "--dg-n": n } as CSSProperties}
      >
        {steps.map(({ step, group }, i) => {
          const { part, title, where, shape = "service", children: body } = step.props;
          const { carries, rest } = split(body);
          const ids = sel ? partIds(sel.idBase, part) : null;
          const current = !sel || sel.selected === part;
          const interactive = Boolean(sel?.interactive);
          const g = group === null ? null : groups[group];
          const prev = i > 0 ? steps[i - 1].group : null;
          const afterBoundary =
            prev !== null && groups[prev].last === i - 1 && group !== prev;
          const place = clsx(
            afterBoundary && styles.afterBoundary,
            g && styles.inBoundary,
            g && g.first === i && styles.boundaryFirst,
            g && g.last === i && styles.boundaryLast,
            i === 0 && styles.first,
            i === n - 1 && styles.last,
          );
          const rows = {
            "--dg-rn": `${2 * i + 1}`,
            "--dg-rw": `${i + 1}`,
          } as CSSProperties;
          const detailRows = { "--dg-rn": `${2 * i + 2}` } as CSSProperties;
          const head = (
            <>
              <span className={base.srOnly}>{`Step ${i + 1} of ${n}: `}</span>
              <span className={styles.marker} aria-hidden="true">
                <ShapeGlyph shape={shape} size={17} />
              </span>
              <span className={styles.text}>
                <span className={styles.eyebrow}>
                  <span className={styles.num} aria-hidden="true">
                    {pad(i + 1)}
                  </span>
                  {where && <span className={styles.where}>{where}</span>}
                </span>
                <span className={styles.title}>{title}</span>
                {carries && <span className={styles.carries}>{carries}</span>}
              </span>
            </>
          );
          const groupIndex = groupAt.get(i);
          return (
            <Fragment key={part}>
              {groupIndex !== undefined && (
                <BoundaryOutline group={groups[groupIndex]} />
              )}
              {interactive && ids ? (
                <button
                  type="button"
                  id={ids.button}
                  data-dm-part={part}
                  aria-controls={ids.detail}
                  aria-expanded={current || showAll}
                  className={clsx(styles.step, styles.button, place, current && styles.current)}
                  style={rows}
                  onClick={() => sel?.select(part)}
                  onKeyDown={onPartKeyDown}
                >
                  {head}
                </button>
              ) : (
                <div className={clsx(styles.step, place, current && styles.current)} style={rows}>
                  {head}
                </div>
              )}
              <div
                id={ids?.detail}
                className={clsx(styles.detail, place, current && styles.current)}
                style={detailRows}
              >
                <div className={styles.detailHead}>
                  <span className={base.detailEyebrow}>
                    {`Step ${i + 1} of ${n}`}
                    {where ? ` · ${where}` : ""}
                  </span>
                  <p className={base.detailTitle}>{title}</p>
                </div>
                <div className={base.detailBody}>{rest}</div>
              </div>
            </Fragment>
          );
        })}
      </div>
    </div>
  );
}

function BoundaryOutline({ group }: { group: Group }) {
  const style = {
    "--dg-rn": `${2 * group.first + 1} / ${2 * group.last + 3}`,
    "--dg-rw": `${group.first + 1} / ${group.last + 2}`,
  } as CSSProperties;
  return (
    <div className={styles.outline} style={style}>
      <span className={clsx(base.boundaryLabel, styles.outlineLabel)}>{group.label}</span>
    </div>
  );
}
