import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent, PointerEvent } from "react";
import clsx from "clsx";
import Link from "@docusaurus/Link";
import records, { type AdrRecord } from "@generated/dossiermd-adr-map/default/adr-records.json";
import { ADR_AREAS } from "@site/src/sidebar/adrSidebarItems";
import styles from "./styles.module.css";

/**
 * Every decision record as a node, grouped in the sidebar's areas, in number order.
 *
 * Pointing at a node (or focusing it, or choosing it in the list) draws its links: the records
 * its text links to, and the records whose text links to it. The data is read from the record
 * files at build time by scripts/adr-map-plugin.mjs. A link only says that one record refers to
 * another, so the map draws it as that and nothing more.
 *
 * The index tables below the map on the same page are its text equivalent.
 */

type Relation = "self" | "out" | "in" | "both" | "none";

const GLYPH: Record<Exclude<Relation, "self" | "none">, string> = { out: "→", in: "←", both: "↔" };

/** Pointer moves faster than this across a node do not change the chosen record. */
const HOVER_INTENT_MS = 90;

const NONE: string[] = [];

const href = (record: AdrRecord) => `/adr/${record.slug}`;

/** "Superseded by ADR-0060" → "superseded"; "Accepted" → "accepted". */
const statusWord = (status: string) => status.split(/\s/)[0].toLowerCase();

function countPhrase(counts: Map<string, number>, total: number): string {
  if (counts.size === 1) return `All ${total} are ${[...counts.keys()][0]}.`;
  return `${[...counts].map(([word, n]) => `${n} ${word}`).join(", ")}.`;
}

interface Path {
  number: string;
  relation: Relation;
  d: string;
}

export default function AdrMap() {
  const byNumber = useMemo(() => new Map(records.map((r) => [r.number, r])), []);
  const linkedFrom = useMemo(() => {
    const map = new Map<string, string[]>(records.map((r) => [r.number, []]));
    for (const r of records) for (const target of r.links) map.get(target)?.push(r.number);
    return map;
  }, []);
  const bands = useMemo(
    () =>
      ADR_AREAS.map((area) => ({ area, records: records.filter((r) => r.area === area) })).filter(
        (band) => band.records.length > 0,
      ),
    [],
  );
  const summary = useMemo(() => {
    const statuses = new Map<string, number>();
    for (const r of records) statuses.set(statusWord(r.status), (statuses.get(statusWord(r.status)) ?? 0) + 1);
    const links = records.reduce((n, r) => n + r.links.length, 0);
    const top = [...linkedFrom].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]))[0];
    return { statuses, links, top };
  }, [linkedFrom]);

  const [selected, setSelected] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const [paths, setPaths] = useState<Path[]>([]);
  const fieldRef = useRef<HTMLDivElement>(null);
  const nodeRefs = useRef(new Map<string, HTMLAnchorElement>());
  const hoverTimer = useRef<number | undefined>(undefined);

  const current = selected ? byNumber.get(selected) : undefined;
  const outgoing = current?.links ?? NONE;
  const incoming = (selected && linkedFrom.get(selected)) || NONE;

  const relationOf = useCallback(
    (number: string): Relation => {
      if (!selected) return "none";
      if (number === selected) return "self";
      const out = outgoing.includes(number);
      const inc = incoming.includes(number);
      return out && inc ? "both" : out ? "out" : inc ? "in" : "none";
    },
    [selected, outgoing, incoming],
  );

  // Connector paths, measured from the laid-out nodes. They are redrawn when the field
  // changes size, so they follow the nodes as they wrap.
  const [layoutTick, setLayoutTick] = useState(0);
  useEffect(() => {
    const field = fieldRef.current;
    if (!field || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(() => setLayoutTick((t) => t + 1));
    observer.observe(field);
    return () => observer.disconnect();
  }, []);

  useLayoutEffect(() => {
    const field = fieldRef.current;
    const from = selected ? nodeRefs.current.get(selected) : undefined;
    if (!field || !from) {
      setPaths((previous) => (previous.length ? [] : previous));
      return;
    }
    const origin = field.getBoundingClientRect();
    const centre = (el: HTMLElement) => {
      const r = el.getBoundingClientRect();
      return { x: r.left - origin.left + r.width / 2, y: r.top - origin.top + r.height / 2 };
    };
    const a = centre(from);
    const related = [...new Set([...outgoing, ...incoming])];
    setPaths(
      related.flatMap((number) => {
        const node = nodeRefs.current.get(number);
        if (!node) return [];
        const b = centre(node);
        let d: string;
        if (Math.abs(a.y - b.y) < 6) {
          // Same row: an arch over the nodes between them.
          const lift = Math.min(56, 16 + Math.abs(b.x - a.x) * 0.12);
          d = `M${a.x},${a.y} C${a.x},${a.y - lift} ${b.x},${b.y - lift} ${b.x},${b.y}`;
        } else {
          const mid = (a.y + b.y) / 2;
          d = `M${a.x},${a.y} C${a.x},${mid} ${b.x},${mid} ${b.x},${b.y}`;
        }
        return [{ number, relation: relationOf(number), d }];
      }),
    );
  }, [selected, outgoing, incoming, relationOf, layoutTick]);

  useEffect(() => () => window.clearTimeout(hoverTimer.current), []);

  const choose = (number: string | null) => {
    window.clearTimeout(hoverTimer.current);
    setSelected(number);
  };

  const onPointerEnter = (number: string) => (event: PointerEvent) => {
    if (event.pointerType !== "mouse") return;
    window.clearTimeout(hoverTimer.current);
    hoverTimer.current = window.setTimeout(() => setSelected(number), HOVER_INTENT_MS);
  };
  const onPointerLeave = () => window.clearTimeout(hoverTimer.current);

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Escape" && selected) {
      choose(null);
      setAnnouncement("No record chosen.");
    }
  };

  const onSelect = (value: string) => {
    choose(value || null);
    const record = value ? byNumber.get(value) : undefined;
    setAnnouncement(
      record
        ? `ADR-${record.number} links to ${record.links.length} records and is linked from ${linkedFrom.get(record.number)?.length ?? 0}.`
        : "No record chosen.",
    );
  };

  const relationList = (numbers: string[], kind: "out" | "in") => (
    <div className={styles.relations}>
      <dt>
        <span className={clsx(styles.swatch, styles[`swatch_${kind}`])} aria-hidden="true" />
        <span className={styles.glyph} aria-hidden="true">
          {GLYPH[kind]}
        </span>
        {kind === "out" ? "Links to" : "Linked from"}
        <span className={styles.count}>{numbers.length}</span>
      </dt>
      <dd>
        {numbers.length === 0 ? (
          <span className={styles.none}>No other record</span>
        ) : (
          <ul className={styles.numbers}>
            {numbers.map((n) => {
              const record = byNumber.get(n)!;
              return (
                <li key={n}>
                  <Link to={href(record)} title={`ADR-${n}: ${record.title}`} aria-label={`ADR-${n}: ${record.title}`}>
                    {n}
                  </Link>
                </li>
              );
            })}
          </ul>
        )}
      </dd>
    </div>
  );

  return (
    <div className={styles.map} onKeyDown={onKeyDown}>
      <a className={styles.skip} href="#index">
        Skip the map and go to the index
      </a>
      <p className={styles.summary}>
        {records.length} records in {bands.length} areas. {countPhrase(summary.statuses, records.length)}{" "}
        Their texts link to each other {summary.links} times
        {summary.top && summary.top[1].length > 0 && (
          <>
            , and <Link to={href(byNumber.get(summary.top[0])!)}>ADR-{summary.top[0]}</Link> is linked
            from the most records ({summary.top[1].length})
          </>
        )}
        .
      </p>

      <div className={styles.plate}>
        <div className={styles.header}>
          <div className={styles.key}>
            <p className={styles.hint}>
              Point at a record, focus it or choose it from the list to draw its links.
            </p>
            <ul className={styles.legend}>
              <li>
                <span className={clsx(styles.legendBadge, styles.legendOut)} aria-hidden="true">
                  {GLYPH.out}
                </span>
                <span className={clsx(styles.swatch, styles.swatch_out)} aria-hidden="true" />
                The chosen record links to it
              </li>
              <li>
                <span className={clsx(styles.legendBadge, styles.legendIn)} aria-hidden="true">
                  {GLYPH.in}
                </span>
                <span className={clsx(styles.swatch, styles.swatch_in)} aria-hidden="true" />
                It links to the chosen record
              </li>
              <li>
                <span className={clsx(styles.legendBadge, styles.legendOut)} aria-hidden="true">
                  {GLYPH.both}
                </span>
                Both
              </li>
            </ul>
          </div>
          <div className={styles.chooser}>
            <label htmlFor="adr-map-choose">Show the links of</label>
            <div className={styles.chooserRow}>
              <select id="adr-map-choose" value={selected ?? ""} onChange={(e) => onSelect(e.target.value)}>
                <option value="">Choose a record…</option>
                {bands.map((band) => (
                  <optgroup key={band.area} label={band.area}>
                    {band.records.map((r) => (
                      <option key={r.number} value={r.number}>
                        {r.number}: {r.label}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </select>
              {current && (
                <button type="button" className={styles.clear} onClick={() => onSelect("")}>
                  Clear
                </button>
              )}
            </div>
          </div>
        </div>

        <div className={clsx(styles.field, current && styles.fieldActive)} ref={fieldRef}>
          <svg className={styles.lines} aria-hidden="true" focusable="false">
            {paths.map((p) => (
              <path key={p.number} d={p.d} className={clsx(styles.line, styles[`line_${p.relation}`])} />
            ))}
          </svg>
          {bands.map((band) => (
            <section key={band.area} className={styles.band} aria-labelledby={`adr-band-${band.records[0].number}`}>
              <h3 className={styles.bandLabel} id={`adr-band-${band.records[0].number}`}>
                {band.area}
                <span className={styles.bandCount}>{band.records.length}</span>
              </h3>
              <ul className={styles.nodes}>
                {band.records.map((r) => {
                  const relation = relationOf(r.number);
                  return (
                    <li key={r.number}>
                      <Link
                        to={href(r)}
                        ref={(el: HTMLAnchorElement | null) => {
                          if (el) nodeRefs.current.set(r.number, el);
                          else nodeRefs.current.delete(r.number);
                        }}
                        className={clsx(
                          styles.node,
                          styles[`node_${relation}`],
                          r.supersededBy && styles.nodeSuperseded,
                        )}
                        title={`ADR-${r.number}: ${r.title}`}
                        onPointerEnter={onPointerEnter(r.number)}
                        onPointerLeave={onPointerLeave}
                        onFocus={() => choose(r.number)}
                      >
                        {relation !== "self" && relation !== "none" && (
                          <span className={styles.nodeGlyph} aria-hidden="true">
                            {GLYPH[relation]}
                          </span>
                        )}
                        <span className={styles.nodeNumber}>{r.number}</span>
                        <span className={styles.nodeLabel}>{r.label}</span>
                        {r.supersededBy && <span className={styles.visuallyHidden}> (superseded)</span>}
                      </Link>
                    </li>
                  );
                })}
              </ul>
            </section>
          ))}
        </div>

        {/* After the field, and held at the bottom of the window while the field scrolls past:
            its height changes with the record, and the nodes above it never move. */}
        {current && (
          <div className={styles.detail}>
            <div className={styles.detailHead}>
              <p className={styles.meta}>
                <span className={styles.metaNumber}>ADR-{current.number}</span>
                <span>{current.area}</span>
                <span className={clsx(styles.status, current.supersededBy && styles.statusSuperseded)}>
                  {current.supersededBy ? (
                    <>
                      Superseded by{" "}
                      <Link to={href(byNumber.get(current.supersededBy) ?? current)}>ADR-{current.supersededBy}</Link>
                    </>
                  ) : (
                    current.status
                  )}
                </span>
                <span>{current.date}</span>
              </p>
              <Link className={styles.title} to={href(current)}>
                {current.title}
              </Link>
            </div>
            <dl className={styles.relationGrid}>
              {relationList(outgoing, "out")}
              {relationList(incoming, "in")}
            </dl>
            <button
              type="button"
              className={styles.close}
              aria-label="Clear the chosen record"
              title="Clear the chosen record"
              onClick={() => onSelect("")}
            >
              <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">
                <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
              </svg>
            </button>
          </div>
        )}
      </div>
      <span className={styles.visuallyHidden} aria-live="polite">
        {announcement}
      </span>
    </div>
  );
}
