import clsx from "clsx";
import {
  Children,
  Fragment,
  isValidElement,
  useEffect,
  useLayoutEffect,
  useRef,
  type CSSProperties,
  type MouseEvent,
  type ReactElement,
  type ReactNode,
} from "react";
import { ShapeGlyph, type Shape } from "../diagram/glyphs";
import { onPartKeyDown, partIds, useSelection } from "../diagram/selection";
import tokens from "../diagram/tokens.module.css";
import base from "../diagram/diagram.module.css";
import styles from "./sequence.module.css";

// A sequence diagram in the diagram language: participants as lanes across the top, and
// numbered messages between them, read top to bottom. Read README.md in this folder first.

type LaneProps = {
  /** A short id the messages refer to: "script", "api". */
  id: string;
  /** The participant's name, a short noun: "Your script", "DossierMD API". */
  label: string;
  /** A second line: "personal access token", "the person". */
  sub?: string;
  shape?: Shape;
  /** The one participant the diagram is about. */
  focus?: boolean;
};

type MessageProps = {
  /** The message's name for selection; unique within the diagram. */
  part: string;
  /** The lane id that sends it. */
  from: string;
  /** The lane id that receives it. A message always goes between two different lanes. */
  to: string;
  /** What is drawn on the arrow, kept short: "POST /api/v1/measurements", "201 Created". */
  label: string;
  /** What happens, as a plain phrase: the heading of the message's text. */
  title: string;
  /** An answer to an earlier request. Drawn with an open arrowhead and an outlined number. */
  response?: boolean;
  /** The message is sent but never arrives (a dropped connection, a timeout). */
  lost?: boolean;
  /** The message's text: the HTTP line, the headers that matter, a short body, what happened. */
  children?: ReactNode;
};

type NoteProps = {
  /** The note's name for selection; unique within the diagram. */
  part: string;
  /** The lane id the note sits on: something this participant does by itself. */
  on: string;
  /** A short phrase drawn in the box: "Saves the reading and the key". */
  label: string;
  /** The heading of the note's text. Defaults to the label. */
  title?: string;
  children?: ReactNode;
};

/** A participant. Rendered by <Sequence>. */
export function Lane(_props: LaneProps): ReactElement | null {
  return null;
}

/** One numbered message between two lanes. Rendered by <Sequence>. */
export function Message(_props: MessageProps): ReactElement | null {
  return null;
}

/** Something one participant does without sending anything. Rendered by <Sequence>. */
export function Note(_props: NoteProps): ReactElement | null {
  return null;
}

/** A named stretch of the sequence: "First attempt", "Discovery". Rendered by <Sequence>. */
export function Phase(_props: { label: string }): ReactElement | null {
  return null;
}

type Item =
  | { kind: "phase"; label: string }
  | { kind: "message"; props: MessageProps; number: number }
  | { kind: "note"; props: NoteProps };
type Row = Exclude<Item, { kind: "phase" }>;

function collect(children: ReactNode) {
  const lanes: LaneProps[] = [];
  const items: Item[] = [];
  let number = 0;
  const take = (node: ReactNode) => {
    Children.forEach(node, (child) => {
      if (!isValidElement(child)) return;
      if (child.type === Lane) lanes.push(child.props as LaneProps);
      else if (child.type === Phase) {
        items.push({ kind: "phase", label: (child.props as { label: string }).label });
      } else if (child.type === Message) {
        number += 1;
        items.push({ kind: "message", props: child.props as MessageProps, number });
      } else if (child.type === Note) items.push({ kind: "note", props: child.props as NoteProps });
      else if (child.type === Fragment) take((child.props as { children: ReactNode }).children);
    });
  };
  take(children);
  // Split into runs, one per phase, so each phase is its own list under its own label.
  const runs: { label: string | null; items: Row[] }[] = [];
  for (const item of items) {
    if (item.kind === "phase") runs.push({ label: item.label, items: [] });
    else {
      if (runs.length === 0) runs.push({ label: null, items: [] });
      runs[runs.length - 1].items.push(item);
    }
  }
  return { lanes, runs, messages: number };
}

const pad = (n: number) => String(n).padStart(2, "0");

/** A path may break before a "/", "?" or "&", never inside a word. */
function breakable(text: string): ReactNode {
  const pieces = text.split(/(?=[/?&])/);
  return pieces.map((piece, i) => (
    <Fragment key={i}>
      {i > 0 && <wbr />}
      {piece}
    </Fragment>
  ));
}

const useLayout = typeof window === "undefined" ? useEffect : useLayoutEffect;

/** The arrowhead: filled for a request, open for a response. Drawn pointing right. */
function Head({ response }: { response?: boolean }) {
  return (
    <svg
      className={styles.head}
      width="10"
      height="12"
      viewBox="0 0 10 12"
      aria-hidden="true"
      focusable="false"
    >
      {response ? (
        <path
          d="M1.5 1.5 8 6l-6.5 4.5"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      ) : (
        <path d="M1 1 9.2 6 1 11z" fill="currentColor" />
      )}
    </svg>
  );
}

/** Where a lost message stops: two short parallel strokes, a cut in the line. */
function Cut() {
  return (
    <svg
      className={styles.cut}
      width="12"
      height="16"
      viewBox="0 0 12 16"
      aria-hidden="true"
      focusable="false"
    >
      <path
        d="M4.5 2 1.5 14M10.5 2l-3 12"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
    </svg>
  );
}

/**
 * A sequence diagram: put <Lane>s first, then <Message>s, <Note>s and <Phase>s in the
 * order they happen. Use inside a <Diagram>, which owns the selection and "Show all".
 */
export function Sequence({ children }: { children: ReactNode }) {
  const sel = useSelection();
  const { lanes, runs, messages } = collect(children);
  const n = lanes.length;
  const column = new Map(lanes.map((lane, i) => [lane.id, i + 1]));
  const name = (id: string) => lanes.find((l) => l.id === id)?.label ?? id;
  const showAll = !sel || sel.showAll;
  const interactive = Boolean(sel?.interactive);
  const hasLost = runs.some((r) => r.items.some((i) => i.kind === "message" && i.props.lost));
  const hasNote = runs.some((r) => r.items.some((i) => i.kind === "note"));

  // Selecting a part collapses the text under the previous one, which can sit above it.
  // Keep the selected part where it was on screen, so the page does not jump.
  const anchor = useRef<{ el: HTMLElement; top: number } | null>(null);
  useLayout(() => {
    const held = anchor.current;
    anchor.current = null;
    if (!held || !held.el.isConnected) return;
    const moved = held.el.getBoundingClientRect().top - held.top;
    if (Math.abs(moved) > 0.5) window.scrollBy(0, moved);
  }, [sel?.selected, sel?.showAll]);
  const choose = (part: string) => (event: MouseEvent<HTMLElement>) => {
    anchor.current = { el: event.currentTarget, top: event.currentTarget.getBoundingClientRect().top };
    sel?.select(part);
  };

  for (const run of runs) {
    for (const item of run.items) {
      const ids = item.kind === "message" ? [item.props.from, item.props.to] : [item.props.on];
      for (const id of ids) {
        if (!column.has(id)) throw new Error(`<Sequence>: no <Lane id="${id}">`);
      }
      if (item.kind === "message" && item.props.from === item.props.to) {
        throw new Error(`<Message part="${item.props.part}">: use a <Note> for a lane's own work`);
      }
    }
  }

  const row = (item: Row) => {
    const part = item.props.part;
    const ids = sel ? partIds(sel.idBase, part) : null;
    const current = !sel || sel.selected === part;
    let head: ReactNode;
    let eyebrow: string;
    let title: string;
    let rowStyle: CSSProperties;
    if (item.kind === "message") {
      const { from, to, label, response, lost } = item.props;
      const a = column.get(from) ?? 1;
      const b = column.get(to) ?? 1;
      const lo = Math.min(a, b);
      const hi = Math.max(a, b);
      const what = response ? "Response" : "Request";
      eyebrow = `${what} ${item.number} of ${messages} · ${name(from)} to ${name(to)}`;
      title = item.props.title;
      rowStyle = { "--lo": lo, "--hi": hi + 1, "--k": hi - lo + 1 } as CSSProperties;
      head = (
        <>
          <span className={base.srOnly}>
            {`${what} ${item.number} of ${messages}, from ${name(from)} to ${name(to)}${
              lost ? ", lost on the way" : ""
            }: `}
          </span>
          <span className={styles.track}>
            <span className={styles.label}>
              <span className={styles.num} aria-hidden="true">
                {pad(item.number)}
              </span>
              <span className={styles.labelText}>
                <span className={styles.route} aria-hidden="true">
                  {name(from)}
                  <span className={styles.routeArrow}>{" → "}</span>
                  {name(to)}
                </span>
                <span className={styles.code}>{breakable(label)}</span>
                {lost && <span className={styles.lostTag}>lost</span>}
              </span>
            </span>
            <span
              className={clsx(styles.shaft, a > b && styles.leftward, lost && styles.lostShaft)}
              aria-hidden="true"
            >
              {lost ? <Cut /> : <Head response={response} />}
            </span>
          </span>
        </>
      );
    } else {
      const { on, label } = item.props;
      eyebrow = `At ${name(on)}`;
      title = item.props.title ?? label;
      rowStyle = { "--lo": column.get(on), "--hi": (column.get(on) ?? 1) + 1, "--k": 1 } as CSSProperties;
      head = (
        <>
          <span className={base.srOnly}>{`At ${name(on)}: `}</span>
          <span className={styles.note}>
            <span className={styles.noteMark} aria-hidden="true" />
            <span className={styles.noteText}>
              <span className={styles.route} aria-hidden="true">
                {`At ${name(on)}`}
              </span>
              <span>{label}</span>
            </span>
          </span>
        </>
      );
    }
    const kindClass = clsx(
      item.kind === "note" ? styles.isNote : styles.isMessage,
      item.kind === "message" && item.props.response && styles.isResponse,
      current && styles.current,
    );
    const body = item.props.children;
    return (
      <li key={part} className={clsx(styles.item, kindClass)}>
        {interactive && ids ? (
          <button
            type="button"
            id={ids.button}
            data-dm-part={part}
            aria-controls={ids.detail}
            aria-expanded={current || showAll}
            className={clsx(styles.row, styles.button)}
            style={rowStyle}
            onClick={choose(part)}
            onKeyDown={onPartKeyDown}
          >
            {head}
          </button>
        ) : (
          <div className={styles.row} style={rowStyle}>
            {head}
          </div>
        )}
        <div id={ids?.detail} className={styles.detail}>
          <span className={base.detailEyebrow}>{eyebrow}</span>
          <p className={base.detailTitle}>{title}</p>
          <div className={base.detailBody}>{body}</div>
        </div>
      </li>
    );
  };

  return (
    <div
      className={clsx(tokens.tokens, styles.wrap, styles[`lanes${Math.min(Math.max(n, 2), 4)}`])}
      style={{ "--dg-lanes": n } as CSSProperties}
    >
      <div className={styles.sequence}>
        <ul className={styles.lanes} aria-label="Participants">
          {lanes.map((lane, i) => (
            <li
              key={lane.id}
              className={clsx(styles.lane, lane.focus && styles.laneFocus)}
              style={{ "--col": i + 1 } as CSSProperties}
            >
              <span className={styles.laneBox}>
                <span className={styles.laneGlyph} aria-hidden="true">
                  <ShapeGlyph shape={lane.shape ?? "service"} size={16} />
                </span>
                <span className={styles.laneText}>
                  <span className={styles.laneLabel}>{lane.label}</span>
                  {lane.sub && <span className={styles.laneSub}>{lane.sub}</span>}
                </span>
              </span>
            </li>
          ))}
        </ul>
        <div className={clsx(styles.body, showAll && styles.all)}>
          {lanes.map((lane, i) => (
            <span
              key={lane.id}
              className={styles.lifeline}
              style={{ "--col": i + 1 } as CSSProperties}
              aria-hidden="true"
            />
          ))}
          {runs.map((run, r) => (
            <Fragment key={r}>
              {run.label && (
                <p className={styles.phase}>
                  <span className={styles.phaseLabel}>{run.label}</span>
                </p>
              )}
              {run.items.length > 0 && (
                <ol className={styles.list}>
                  {run.items.map((item) => row(item))}
                </ol>
              )}
            </Fragment>
          ))}
        </div>
      </div>
      <div className={base.legend}>
        <span className={base.legendTitle} aria-hidden="true">
          Legend
        </span>
        <ul className={base.legendList} aria-label="How to read this diagram">
          <li>
            <span className={clsx(styles.legendLine)} aria-hidden="true">
              <Head />
            </span>
            <span className={clsx(styles.legendNum)} aria-hidden="true">
              01
            </span>
            <span>Request</span>
          </li>
          <li>
            <span className={styles.legendLine} aria-hidden="true">
              <Head response />
            </span>
            <span className={clsx(styles.legendNum, styles.legendNumOpen)} aria-hidden="true">
              02
            </span>
            <span>Response</span>
          </li>
          {hasLost && (
            <li>
              <span className={clsx(styles.legendLine, styles.legendLost)} aria-hidden="true">
                <Cut />
              </span>
              <span>Lost on the way</span>
            </li>
          )}
          {hasNote && (
            <li>
              <span className={styles.legendNote} aria-hidden="true" />
              <span>Work inside one participant</span>
            </li>
          )}
        </ul>
      </div>
    </div>
  );
}
