import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import clsx from "clsx";
import Link from "@docusaurus/Link";
import model, { type C4Edge, type C4Element, type C4View } from "@generated/dossiermd-c4/default/c4-model.json";
import { ShapeGlyph } from "@site/src/components/diagram";
import tokens from "@site/src/components/diagram/tokens.module.css";
import { route, type Box, type Route } from "./geometry";
import styles from "./c4.module.css";

/**
 * The C4 model of DossierMD as a diagram a reader can move through: the system in its context,
 * the containers inside it, and the components inside the API.
 *
 * Every element, relation and fact comes from the model that scripts/c4-model-plugin.mjs builds
 * from c4/model.mjs, docker-compose.yml and the source tree. This file holds no list of its
 * own. The site build stops when the model and the repository disagree
 * (scripts/c4-model.mjs lists the rules).
 *
 * Selecting an element draws its relations and shows what it is, the facts read from the code
 * and where its source is. An element that has a level inside it opens into that level. The
 * "Read the model as text" section under the diagram holds the same content for a reader who
 * cannot use the drawing.
 */

type ViewId = C4View["id"];

const KIND: Record<C4Element["kind"], string> = {
  person: "Person",
  external: "Outside system",
  system: "Software system",
  container: "Container",
  component: "Component",
};

const el = (id: string) => model.elements[id];
const viewById = (id: ViewId) => model.views.find((v) => v.id === id) as C4View;
const nodesOf = (view: C4View) => view.rows.flatMap((row) => row.groups.flatMap((g) => g.nodes));

/** The line under an element's name on the diagram. */
function sub(element: C4Element) {
  if (element.kind === "person" || element.kind === "external") return element.context;
  return element.tech;
}

function LevelGlyph() {
  return (
    <svg width="13" height="13" viewBox="0 0 13 13" fill="none" stroke="currentColor" strokeWidth="1.3" aria-hidden="true" focusable="false">
      <rect x="1" y="1" width="7.5" height="7.5" rx="1.2" />
      <path d="M4.5 11.9h6.2a1.2 1.2 0 0 0 1.2-1.2V4.5" strokeLinecap="round" />
    </svg>
  );
}

export function C4Explorer({
  defaultView = "containers",
  defaultElement = "api",
}: {
  /** The level shown when the page loads. */
  defaultView?: ViewId;
  /** The element selected when the page loads. */
  defaultElement?: string;
}) {
  const uid = `c4${useId().replace(/[^A-Za-z0-9]/g, "")}`;
  const [viewId, setViewId] = useState<ViewId>(defaultView);
  const [selected, setSelected] = useState(defaultElement);
  const [hovered, setHovered] = useState<string | null>(null);
  const [showOptional, setShowOptional] = useState(true);
  const [direction, setDirection] = useState<"in" | "out">("in");
  const [query, setQuery] = useState("");
  const [routes, setRoutes] = useState<Record<string, Route>>({});
  const [size, setSize] = useState({ width: 0, height: 0 });
  const canvasRef = useRef<HTMLDivElement>(null);

  const view = viewById(viewId);
  const visible = useCallback((id: string) => showOptional || !el(id).optional, [showOptional]);
  const shown = useMemo(() => new Set(nodesOf(view).filter(visible)), [view, visible]);
  const edges = useMemo(() => view.edges.filter((e) => shown.has(e.from) && shown.has(e.to)), [view, shown]);
  const current = shown.has(selected) ? selected : (nodesOf(view).find(visible) ?? selected);
  const active = hovered && shown.has(hovered) ? hovered : current;
  const near = useMemo(() => {
    const ids = new Set([active]);
    for (const e of edges) {
      if (e.from === active) ids.add(e.to);
      if (e.to === active) ids.add(e.from);
    }
    return ids;
  }, [edges, active]);

  const open = useCallback(
    (next: ViewId, select?: string) => {
      setDirection(viewById(next).level >= view.level ? "in" : "out");
      setViewId(next);
      setHovered(null);
      if (select) setSelected(select);
    },
    [view.level],
  );

  /** Select an element, moving to a level that shows it if this one does not. */
  const go = useCallback(
    (id: string) => {
      if (!visible(id)) setShowOptional(true);
      if (nodesOf(view).includes(id)) {
        setSelected(id);
        return;
      }
      const target = model.views.find((v) => nodesOf(v).includes(id));
      if (target) open(target.id, id);
    },
    [view, visible, open],
  );

  // Measure the boxes and route every line. Offsets, not client rectangles, so the opening
  // animation's scale does not bend the lines.
  const measure = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const boxes = new Map<string, Box>();
    canvas.querySelectorAll<HTMLElement>("[data-c4]").forEach((node) => {
      let [left, top] = [0, 0];
      for (let at: HTMLElement | null = node; at && at !== canvas; at = at.offsetParent as HTMLElement | null) {
        left += at.offsetLeft;
        top += at.offsetTop;
      }
      boxes.set(node.dataset.c4 as string, { left, top, width: node.offsetWidth, height: node.offsetHeight });
    });
    const next: Record<string, Route> = {};
    for (const e of edges) {
      const [a, b] = [boxes.get(e.from), boxes.get(e.to)];
      if (a && b) next[`${e.from}>${e.to}`] = route(a, b);
    }
    setRoutes(next);
    setSize({ width: canvas.scrollWidth, height: canvas.scrollHeight });
  }, [edges]);

  useLayoutEffect(measure, [measure]);
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(canvas);
    // Web fonts arrive after the first layout and change every box.
    document.fonts?.ready.then(measure).catch(() => undefined);
    return () => observer.disconnect();
  }, [measure]);

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    const keys = ["ArrowRight", "ArrowDown", "ArrowLeft", "ArrowUp", "Home", "End"];
    if (!keys.includes(event.key)) return;
    const buttons = Array.from(canvasRef.current?.querySelectorAll<HTMLButtonElement>("button[data-c4]") ?? []);
    const at = buttons.indexOf(event.currentTarget);
    if (at < 0) return;
    let next = at;
    if (event.key === "Home") next = 0;
    else if (event.key === "End") next = buttons.length - 1;
    else if (event.key === "ArrowRight" || event.key === "ArrowDown") next = (at + 1) % buttons.length;
    else next = (at - 1 + buttons.length) % buttons.length;
    event.preventDefault();
    buttons[next].focus();
    setSelected(buttons[next].dataset.c4 as string);
  };

  const onFind = (value: string) => {
    setQuery(value);
    const wanted = value.trim().toLowerCase();
    const match = Object.values(model.elements).find((e) => e.name.toLowerCase() === wanted);
    if (match) {
      go(match.id);
      setQuery("");
    }
  };

  const node = (id: string) => {
    const element = el(id);
    if (!visible(id)) return null;
    const line = sub(element);
    return (
      <button
        key={id}
        type="button"
        data-c4={id}
        className={clsx(
          styles.node,
          styles[`kind-${element.kind}`],
          id === current && styles.current,
          !near.has(id) && styles.dim,
        )}
        aria-pressed={id === current}
        aria-controls={`${uid}-panel`}
        onClick={() => setSelected(id)}
        onDoubleClick={() => element.opens && open(element.opens)}
        onPointerEnter={() => setHovered(id)}
        onPointerLeave={() => setHovered(null)}
        onKeyDown={onKeyDown}
      >
        <span className={styles.glyph}>
          <ShapeGlyph shape={element.shape} />
        </span>
        <span className={styles.text}>
          <span className={styles.name}>{element.name}</span>
          {line && <span className={styles.sub}>{line}</span>}
        </span>
        {element.opens && (
          <span className={styles.opens} title="Has a level inside">
            <LevelGlyph />
          </span>
        )}
        {element.optional && <span className={styles.tag}>optional</span>}
      </button>
    );
  };

  const selectedElement = el(current);
  const outgoing = edges.filter((e) => e.from === current);
  const incoming = edges.filter((e) => e.to === current);

  return (
    <figure className={clsx(tokens.tokens, styles.plate)} aria-labelledby={`${uid}-title`}>
      <div className={styles.bar}>
        <div className={styles.levels} role="group" aria-label="C4 level">
          {model.views.map((v) => (
            <button
              key={v.id}
              type="button"
              className={clsx(styles.level, v.id === viewId && styles.levelOn)}
              aria-pressed={v.id === viewId}
              onClick={() => open(v.id)}
            >
              <span className={styles.levelNumber}>{v.level}</span>
              {v.name}
            </button>
          ))}
        </div>
        <div className={styles.tools}>
          <label className={styles.find}>
            <span>Find</span>
            <input
              type="search"
              id={`${uid}-find`}
              list={`${uid}-names`}
              value={query}
              placeholder="Key service, Routers…"
              onChange={(event) => onFind(event.target.value)}
            />
          </label>
          <datalist id={`${uid}-names`}>
            {Object.values(model.elements).map((e) => (
              <option key={e.id} value={e.name} />
            ))}
          </datalist>
          <label className={styles.check}>
            <input
              type="checkbox"
              id={`${uid}-optional`}
              checked={showOptional}
              onChange={(event) => setShowOptional(event.target.checked)}
            />
            <span>Show optional parts</span>
          </label>
        </div>
      </div>

      <p className={styles.title} id={`${uid}-title`}>
        Level {view.level}: {view.name}
      </p>
      <p className={styles.about}>{view.about}</p>

      <div className={styles.stage}>
        <div className={styles.scroll}>
          <div
            key={viewId}
            ref={canvasRef}
            className={clsx(styles.canvas, direction === "in" ? styles.zoomIn : styles.zoomOut)}
          >
            <svg className={styles.wires} width={size.width} height={size.height} aria-hidden="true" focusable="false">
              <defs>
                <marker id={`${uid}-head`} viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                  <path d="M1 1.5 8.5 5 1 8.5" className={styles.head} />
                </marker>
                <marker id={`${uid}-head-on`} viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                  <path d="M1 1.5 8.5 5 1 8.5" className={clsx(styles.head, styles.headOn)} />
                </marker>
              </defs>
              {edges.map((e) => {
                const r = routes[`${e.from}>${e.to}`];
                if (!r) return null;
                const on = e.from === active || e.to === active;
                const marker = `url(#${uid}-head${on ? "-on" : ""})`;
                return (
                  <path
                    key={`${e.from}>${e.to}`}
                    d={r.d}
                    className={clsx(styles.wire, on && styles.wireOn, !on && active && styles.wireOff, e.optional && styles.wireOptional)}
                    markerEnd={marker}
                    markerStart={e.both ? marker : undefined}
                  />
                );
              })}
            </svg>

            {view.rows.map((row) => (
              <div
                key={row.id}
                className={clsx(styles.row, styles[`row-${row.kind}`])}
                role="group"
                aria-label={row.label ?? view.name}
              >
                {row.label && (
                  <span className={styles.rowLabel} aria-hidden="true">
                    {row.label}
                  </span>
                )}
                <div className={styles.groups}>
                  {row.groups
                    .filter((g) => g.nodes.some(visible))
                    .map((g) => (
                      <div
                        key={g.id}
                        className={clsx(styles.group, g.boundary && styles.boundary)}
                        role={g.label ? "group" : undefined}
                        aria-label={g.label ?? undefined}
                      >
                        {g.label && (
                          <span className={styles.groupLabel} aria-hidden="true">
                            {g.label}
                          </span>
                        )}
                        <div className={styles.nodes}>{g.nodes.map(node)}</div>
                      </div>
                    ))}
                </div>
              </div>
            ))}

            {edges.map((e) => {
              const r = routes[`${e.from}>${e.to}`];
              if (!r || !e.label || (e.from !== active && e.to !== active)) return null;
              // Beside the other part, so the labels of a busy part spread out instead of piling up on it.
              const at = e.from === active ? r.label : r.labelStart;
              return (
                <span key={`${e.from}>${e.to}`} className={styles.wireLabel} style={{ left: at.x, top: at.y }} aria-hidden="true">
                  {e.label}
                </span>
              );
            })}
          </div>
        </div>

        <aside className={styles.panel} id={`${uid}-panel`} aria-live="polite">
          <p className={styles.eyebrow}>
            {KIND[selectedElement.kind]}
            {selectedElement.optional && " · optional"}
          </p>
          <p className={styles.panelTitle}>{selectedElement.name}</p>
          {selectedElement.tech && <p className={styles.panelTech}>{selectedElement.tech}</p>}
          <p className={styles.panelBody}>{selectedElement.summary}</p>

          {selectedElement.opens && selectedElement.opens !== viewId && (
            <button type="button" className={styles.openButton} onClick={() => open(selectedElement.opens as ViewId)}>
              <LevelGlyph />
              Open its {selectedElement.opens}
            </button>
          )}

          {selectedElement.facts.length > 0 && (
            <>
              <p className={styles.panelHeading}>Read from the code</p>
              <dl className={styles.facts}>
                {selectedElement.facts.map(([label, value]) => (
                  <div key={label}>
                    <dt>{label}</dt>
                    <dd>{value}</dd>
                  </div>
                ))}
              </dl>
            </>
          )}

          {(outgoing.length > 0 || incoming.length > 0) && (
            <>
              <p className={styles.panelHeading}>Relations on this level</p>
              <ul className={styles.relations}>
                {outgoing.map((e) => (
                  <Relation key={`o${e.to}`} glyph="→" words="to" other={e.to} edge={e} onPick={setSelected} />
                ))}
                {incoming.map((e) => (
                  <Relation key={`i${e.from}`} glyph="←" words="from" other={e.from} edge={e} onPick={setSelected} />
                ))}
              </ul>
            </>
          )}

          {(selectedElement.code.length > 0 || selectedElement.docs) && (
            <>
              <p className={styles.panelHeading}>Go deeper</p>
              <ul className={styles.links}>
                {selectedElement.docs && (
                  <li>
                    <Link to={selectedElement.docs}>Read the explanation</Link>
                  </li>
                )}
                {selectedElement.code.map((c) => (
                  <li key={c.path}>
                    <a href={c.url}>
                      <code>{c.path}</code>
                    </a>
                  </li>
                ))}
              </ul>
            </>
          )}
        </aside>
      </div>

      <ul className={styles.legend} aria-label="How to read the diagram">
        <li>
          <span className={styles.keyBoundary} aria-hidden="true" /> Dashed box: a Docker network
        </li>
        <li>
          <span className={styles.keyWire} aria-hidden="true" /> Line: who calls whom
        </li>
        <li>
          <span className={clsx(styles.keyWire, styles.keyWireOptional)} aria-hidden="true" /> Dashed line: only when an optional part is on
        </li>
        <li>
          <span className={styles.keyLevel} aria-hidden="true">
            <LevelGlyph />
          </span>{" "}
          Has a level inside: double-click, or use the button in its details
        </li>
      </ul>

      <details className={styles.textModel}>
        <summary>Read the model as text</summary>
        {model.views.map((v) => (
          <TextView key={v.id} view={v} />
        ))}
      </details>
    </figure>
  );
}

function Relation({
  glyph,
  words,
  other,
  edge,
  onPick,
}: {
  glyph: string;
  words: string;
  other: string;
  edge: C4Edge;
  onPick: (id: string) => void;
}) {
  return (
    <li>
      <span className={styles.relationGlyph} aria-hidden="true">
        {edge.both ? "↔" : glyph}
      </span>
      <span className={styles.srOnly}>{edge.both ? "to and from" : words} </span>
      <button type="button" className={styles.relationOther} onClick={() => onPick(other)}>
        {el(other).name}
      </button>
      {edge.label && <span className={styles.relationLabel}>{edge.label}</span>}
    </li>
  );
}

/** One level, written out: every element with its purpose, then every relation. */
function TextView({ view }: { view: C4View }) {
  return (
    <section className={styles.textView}>
      <p className={styles.textTitle}>
        Level {view.level}: {view.name}
      </p>
      <p>{view.about}</p>
      {view.rows.map((row) =>
        row.groups.map((g) => (
          <div key={g.id}>
            {(g.label ?? row.label) && <p className={styles.textGroup}>{g.label ?? row.label}</p>}
            <ul>
              {g.nodes.map((id) => {
                const e = el(id);
                const facts = e.facts.map(([label, value]) => `${label}: ${value}`).join(". ");
                return (
                  <li key={id}>
                    <strong>{e.name}</strong>
                    {e.tech && ` (${e.tech})`}
                    {e.optional && ", optional"}. {e.summary}
                    {facts && ` ${facts}.`}
                  </li>
                );
              })}
            </ul>
          </div>
        )),
      )}
      <p className={styles.textGroup}>Relations</p>
      <ul>
        {view.edges.map((e) => (
          <li key={`${e.from}>${e.to}`}>
            {el(e.from).name} {e.both ? "↔" : "→"} {el(e.to).name}
            {e.label && `: ${e.label}`}
          </li>
        ))}
      </ul>
    </section>
  );
}
