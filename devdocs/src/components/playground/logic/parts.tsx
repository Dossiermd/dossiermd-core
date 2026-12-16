/**
 * Pieces every logic-lab widget shares: the accessible day grid, the "where it lives" links and
 * the call-and-result block. One component per concept, reused by all four widgets.
 */
import { useEffect, useId, useRef } from "react";
import type { KeyboardEvent, ReactNode } from "react";
import clsx from "clsx";
import { DATE_GRID_KEYS, dateGridFallback, dateGridMove } from "@/lib/dateGrid";
import { Output } from "../kit";
import { longDay, sourceUrl } from "./model";
import type { TwinSources } from "./sources";
import styles from "./logic.module.css";

const WEEKDAYS = [
  ["Mon", "Monday"],
  ["Tue", "Tuesday"],
  ["Wed", "Wednesday"],
  ["Thu", "Thursday"],
  ["Fri", "Friday"],
  ["Sat", "Saturday"],
  ["Sun", "Sunday"],
] as const;

export type DayCell = {
  /** Short visible text under the day number ("2×", "–"). Hidden from screen readers. */
  mark: ReactNode;
  /** What the day means, read after the date ("2 doses", "no dose, before the anchor"). */
  meaning: string;
  /** The day has something on it (a dose, an occurrence). */
  on: boolean;
  /** Extra visual states; each is also stated in `meaning`. */
  before?: boolean;
  ringed?: boolean;
};

/**
 * A calendar as an ARIA grid over a real table: one tab stop, arrow keys move by day and week,
 * Home and End go to the ends of the week, Page Up and Page Down move by a month (through the
 * web's own `dateGridMove`). Each cell's accessible name is the full date and what it means.
 */
export function DayGrid({
  caption,
  weeks,
  selected,
  onSelect,
  cell,
  bounds,
  onLeave,
  summary,
}: {
  caption: ReactNode;
  weeks: (string | null)[][];
  selected: string;
  onSelect: (iso: string) => void;
  cell: (iso: string) => DayCell;
  /** The first and last date the grid shows. */
  bounds: [string, string];
  /** Called with a date outside `bounds` (Page Up/Down); without it the move stops at the edge. */
  onLeave?: (iso: string) => void;
  /** One sentence describing the whole grid, read after the caption. */
  summary: ReactNode;
}) {
  const captionId = useId();
  const summaryId = useId();
  const table = useRef<HTMLTableElement>(null);
  const moved = useRef(false);
  const dates = weeks.flat().filter((d): d is string => d !== null);
  const tabStop = dates.includes(selected) ? selected : dates[0];

  useEffect(() => {
    if (!moved.current) return;
    moved.current = false;
    table.current?.querySelector<HTMLElement>(`[data-date="${selected}"]`)?.focus();
  }, [selected, weeks]);

  const onKeyDown = (e: KeyboardEvent<HTMLTableCellElement>, iso: string) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      onSelect(iso);
      return;
    }
    if (!DATE_GRID_KEYS.includes(e.key)) return;
    e.preventDefault();
    const next = dateGridMove(iso, e.key, "month", bounds[0], bounds[1], 1);
    moved.current = true;
    if ((next < bounds[0] || next > bounds[1]) && onLeave) onLeave(next);
    else onSelect(dateGridFallback(next, bounds[0], bounds[1]));
  };

  return (
    <div className={styles.gridWrap}>
      <table ref={table} role="grid" className={styles.grid} aria-labelledby={captionId} aria-describedby={summaryId}>
        <caption id={captionId} className={styles.gridCaption}>
          {caption}
        </caption>
        <thead>
          <tr>
            {WEEKDAYS.map(([short, long]) => (
              <th key={short} scope="col">
                <abbr title={long}>{short}</abbr>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {weeks.map((week, w) => (
            <tr key={w}>
              {week.map((iso, d) => {
                if (!iso) return <td key={d} role="gridcell" className={styles.blank} />;
                const c = cell(iso);
                const isSelected = iso === selected;
                return (
                  <td
                    key={iso}
                    role="gridcell"
                    data-date={iso}
                    tabIndex={iso === tabStop ? 0 : -1}
                    aria-selected={isSelected}
                    className={clsx(styles.day, c.on && styles.dayOn, c.before && styles.dayBefore, c.ringed && styles.dayRinged, isSelected && styles.daySelected)}
                    onClick={() => onSelect(iso)}
                    onKeyDown={(e) => onKeyDown(e, iso)}
                  >
                    <span aria-hidden="true" className={styles.dayNum}>
                      {Number(iso.slice(8, 10))}
                    </span>
                    <span aria-hidden="true" className={styles.dayMark}>
                      {c.mark}
                    </span>
                    <span className={styles.srOnly}>{`${longDay(iso)}: ${c.meaning}`}</span>
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <p id={summaryId} className={styles.gridSummary}>
        {summary}
      </p>
    </div>
  );
}

/** The call a widget makes and what came back, in the site's code style. */
export function CallResult({ label = "Call and result", lines }: { label?: string; lines: [call: string, result: string][] }) {
  const text = lines.map(([call, result]) => `${call}\n→ ${result}`).join("\n\n");
  return <Output label={label} value={text} wrap />;
}

const SURFACES: [keyof TwinSources, string][] = [
  ["web", "Web (runs here)"],
  ["android", "Android"],
  ["ios", "iOS"],
  ["server", "Server"],
  ["tests", "Pinned by"],
];

/** Where the widget's logic lives on each surface, linked to the source. */
export function SourceLinks({ sources }: { sources: TwinSources }) {
  return (
    <dl className={styles.sources}>
      {SURFACES.map(([key, label]) => (
        <div key={key} className={styles.sourceRow}>
          <dt>{label}</dt>
          <dd>
            {sources[key].length === 0 ? "No copy on this surface" : null}
            {sources[key].map((path, i) => (
              <span key={path}>
                {i > 0 ? ", " : null}
                <a href={sourceUrl(path)}>
                  <code>{path.split("/").pop()}</code>
                </a>
              </span>
            ))}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** The rule a widget demonstrates, stated before the controls. */
export function Rule({ fn, children }: { fn: string; children: ReactNode }) {
  return (
    <div className={styles.rule}>
      <p className={styles.ruleFn}>
        <code>{fn}</code>
      </p>
      <p className={styles.ruleText}>{children}</p>
    </div>
  );
}
