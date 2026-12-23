import { useFormatPreferences } from "@/lib/formatPreferences";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArrowRight } from "lucide-react";
import { Link } from "react-router-dom";
import {
  MIN_TIMELINE_MARKERS,
  type Timeline,
  type TimelineLane,
  type TimelineMarker,
} from "@/lib/homeTimeline";
import { joinPhrases, shiftDate } from "@/lib/signals";
import { cn, formatDate } from "@/lib/utils";

/**
 * "Everyone, over time" — the home's timeline: one lane per person (or per kind of record for a
 * one-person record), the look-back window behind a Today line, three weeks ahead of it.
 *
 * The SVG is drawn at the container's real pixel width (not a scaled viewBox) so text stays
 * legible from a phone to a wide screen; under 640px it narrows to a week back / ten days ahead
 * and drops the in-chart labels, leaving the lists below to say everything. Markers are plain
 * HTML buttons laid over the drawing — the SVG itself is one `role="img"` with a full text
 * alternative, so nothing interactive hides inside an image. Model: lib/homeTimeline.ts.
 */

export interface LaneStatus {
  text: string;
  tone: "urgent" | "attention" | "watch" | "clear";
}

const DAY_MS = 86_400_000;
const daysBetween = (a: string, b: string) =>
  Math.round((new Date(`${b}T00:00:00`).getTime() - new Date(`${a}T00:00:00`).getTime()) / DAY_MS);

const shortDay = (iso: string) => formatDate(iso, { day: "numeric", month: "short" });
const weekday = (iso: string) => formatDate(iso, { weekday: "short", day: "numeric", month: "short" });

/** Where a marker's point sits (the diamond, the dot, the tick) — and the date it names. */
function anchorOf(m: TimelineMarker): string {
  return m.kind === "cleared" || m.kind === "course" ? (m.end ?? m.start) : m.start;
}

/** The marker's date in words, as the callout and the screen-reader text say it. */
export function markerWhen(m: TimelineMarker, today: string): string {
  switch (m.kind) {
    case "flag":
      return m.start >= today ? "raised today" : `since ${shortDay(m.start)}`;
    case "overdue":
      return `due ${shortDay(m.start)}`;
    case "cleared":
      return `cleared ${shortDay(m.end ?? m.start)}`;
    case "upcoming":
      return m.start === today ? "today" : weekday(m.start);
    case "course":
      return `ends ${weekday(m.end ?? m.start)}`;
  }
}

const KIND_WORD: Record<TimelineMarker["kind"], string> = {
  flag: "Flagged",
  overdue: "Overdue",
  cleared: "Cleared up",
  upcoming: "Coming up",
  course: "Course",
};

const SEVERITY_FILL: Record<string, string> = {
  urgent: "fill-destructive",
  attention: "fill-ochre",
  watch: "fill-steel",
};

const STATUS_TONE: Record<LaneStatus["tone"], string> = {
  urgent: "text-destructive",
  attention: "text-ochre",
  watch: "text-steel",
  clear: "text-sage",
};

function useWidth<T extends HTMLElement>(fallback: number) {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const w = Math.round(entries[0]?.contentRect.width ?? 0);
      if (w > 0) setWidth(w);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return { ref, width };
}

const truncate = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1).trimEnd()}…` : s);

/** Rough advance of one character of a 12px semibold label — enough to keep labels apart. */
const CHAR_W = 6.5;
/** A label cut shorter than this says too little to be worth drawing. */
const MIN_LABEL_CHARS = 16;

interface Placed {
  marker: TimelineMarker;
  row: 0 | 1;
  /** `above`: the label sits over the start of its bar rather than beside it. */
  label: { text: string; x: number; anchor: "start" | "end"; above: boolean } | null;
  /** A course's "ends …", right of its end dot. */
  tail: { text: string; x: number } | null;
}

interface Candidate {
  label: NonNullable<Placed["label"]>;
  tail: Placed["tail"];
  span: [number, number];
}

/**
 * Two rows per lane; a marker takes the first row its drawing + label fits in without overlap.
 *
 * A label never sits on its own bar. Past findings and courses label to the LEFT of where they
 * begin (into the past); one that began before the window, or too near its left edge to fit,
 * labels ABOVE the start of its bar instead (the lane grows to make room, see `laneGeometry`).
 * Only when neither fits is the label shortened. Appointments ahead label to the right.
 */
function place(
  markers: TimelineMarker[],
  x: (iso: string) => number,
  plotLeft: number,
  plotRight: number,
  labels: boolean,
  today: string,
): Placed[] {
  const taken: [number, number][][] = [[], []];
  const fits = (row: 0 | 1, [a, b]: [number, number]) =>
    taken[row].every(([l, r]) => b + 8 < l || a - 8 > r);
  return markers.map((marker) => {
    const x0 = x(marker.start);
    const x1 = marker.end ? x(marker.end) : x0;
    const candidates: Candidate[] = [];
    if (labels) {
      const text = marker.label;
      const w = text.length * CHAR_W;
      if (marker.kind === "upcoming") {
        const forward = (t: string): Candidate => ({
          label: { text: t, x: x0 + 14, anchor: "start", above: false },
          tail: null,
          span: [x0 - 9, x0 + 14 + t.length * CHAR_W],
        });
        const room = plotRight + 20 - (x0 + 14);
        if (w <= room) candidates.push(forward(text));
        else {
          // Too near the far edge to label forwards (a long look-back squeezes the weeks
          // ahead): label back towards Today instead, else shorten.
          if (x0 - 14 - w >= x(today) + 8) {
            candidates.push({
              label: { text, x: x0 - 14, anchor: "end", above: false },
              tail: null,
              span: [x0 - 14 - w, x0 + 9],
            });
          }
          if (room >= MIN_LABEL_CHARS * CHAR_W) candidates.push(forward(truncate(text, Math.floor(room / CHAR_W))));
        }
      } else {
        const tailText = marker.kind === "course" ? markerWhen(marker, today) : null;
        const tail = tailText && x1 + 12 + tailText.length * CHAR_W <= plotRight + 20
          ? { text: tailText, x: x1 + 12 }
          : null;
        const right = (withTail: boolean) => (withTail && tail ? tail.x + tail.text.length * CHAR_W : x1 + 9);
        const roomLeft = x0 - 14 - plotLeft;
        // A finding's label stays behind the Today line; a course may run on towards its end.
        const roomAbove = (marker.kind === "course" ? plotRight + 20 : x(today) - 10) - (x0 - 6);
        const left = (t: string): Candidate["label"] => ({ text: t, x: x0 - 14, anchor: "end", above: false });
        const above = (t: string): Candidate["label"] => ({ text: t, x: x0 - 6, anchor: "start", above: true });
        const options: Candidate["label"][] = [];
        if (w <= roomLeft) options.push(left(text));
        if (w <= roomAbove) options.push(above(text));
        const room = Math.max(roomLeft, roomAbove);
        if (w > room && room >= MIN_LABEL_CHARS * CHAR_W) {
          const cut = truncate(text, Math.floor(room / CHAR_W));
          options.push(roomLeft >= roomAbove ? left(cut) : above(cut));
        }
        for (const label of options) {
          for (const withTail of tail ? [true, false] : [false]) {
            const labelEnd = label.x + label.text.length * CHAR_W;
            candidates.push({
              label,
              tail: withTail ? tail : null,
              span: label.anchor === "end"
                ? [label.x - label.text.length * CHAR_W, right(withTail)]
                : [x0 - 9, Math.max(right(withTail), labelEnd)],
            });
          }
        }
      }
    }
    for (const c of candidates) {
      for (const row of [0, 1] as const) {
        if (fits(row, c.span)) {
          taken[row].push(c.span);
          return { marker, row, label: c.label, tail: c.tail };
        }
      }
    }
    const bare: [number, number] = [x0 - 9, x1 + 9];
    const row: 0 | 1 = fits(0, bare) || !fits(1, bare) ? 0 : 1;
    taken[row].push(bare);
    return { marker, row, label: null, tail: null };
  });
}

/** Where a lane's two rows sit, and how tall it is — taller when a row carries a label above. */
function laneGeometry(placed: Placed[], compact: boolean) {
  const g = compact ? { row0: 20, gap: 21, min: 56, pad: 15 } : { row0: 24, gap: 26, min: 68, pad: 18 };
  const above = (row: 0 | 1) => placed.some((p) => p.row === row && p.label?.above);
  const y0 = g.row0 + (above(0) ? 9 : 0);
  const y1 = y0 + g.gap + (above(1) ? 14 : 0);
  const lowest = placed.some((p) => p.row === 1) ? y1 : y0;
  return { rows: [y0, y1] as const, height: Math.max(g.min, lowest + g.pad) };
}

const DOT_TONE: Record<TimelineMarker["kind"], string> = {
  flag: "bg-ochre",
  overdue: "bg-clay",
  cleared: "bg-sage",
  upcoming: "bg-primary",
  course: "bg-plum",
};

/** The key under the line — only the kinds actually drawn. */
function Legend({ markers }: { markers: TimelineMarker[] }) {
  const has = (k: TimelineMarker["kind"], watch?: boolean) =>
    markers.some((m) => m.kind === k && (watch == null || (m.severity === "watch") === watch));
  const items: { key: string; label: string; swatch: ReactNode }[] = [
    {
      key: "flag",
      label: "Flagged",
      swatch: <svg width="14" height="14" viewBox="0 0 14 14"><polygon points="7,1 13,7 7,13 1,7" className="fill-ochre" /></svg>,
    },
    {
      key: "watch",
      label: "Keep an eye on",
      swatch: <svg width="14" height="14" viewBox="0 0 14 14"><polygon points="7,1 13,7 7,13 1,7" className="fill-steel" /></svg>,
    },
    {
      key: "cleared",
      label: "Cleared up",
      swatch: (
        <svg width="16" height="16" viewBox="0 0 16 16">
          <circle cx="8" cy="8" r="7" className="fill-sage" />
          <path d="M4.8 8.2l2.2 2.2 4.2-4.6" fill="none" className="stroke-background" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      ),
    },
    {
      key: "overdue",
      label: "Overdue",
      swatch: <svg width="16" height="16" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6" className="fill-clay" /></svg>,
    },
    {
      key: "upcoming",
      label: "Coming up",
      swatch: <svg width="16" height="16" viewBox="0 0 16 16"><circle cx="8" cy="8" r="5.5" className="fill-card stroke-primary" strokeWidth={2.4} /></svg>,
    },
    {
      key: "course",
      label: "Course of medicine",
      swatch: <svg width="26" height="10" viewBox="0 0 26 10"><rect x="0" y="1" width="26" height="8" rx="4" className="fill-plum opacity-40" /></svg>,
    },
  ].filter((i) =>
    i.key === "flag" ? has("flag", false) : i.key === "watch" ? has("flag", true) : has(i.key as TimelineMarker["kind"]),
  );
  if (items.length === 0) return null;
  return (
    <ul aria-label="Key" className="mt-3 flex flex-wrap gap-x-5 gap-y-1.5 text-[12.5px] text-muted-foreground">
      {items.map((i) => (
        <li key={i.key} className="inline-flex items-center gap-1.5">
          <span aria-hidden="true" className="inline-flex">{i.swatch}</span>
          {i.label}
        </li>
      ))}
    </ul>
  );
}

export function NowLine({
  timeline,
  selectedId,
  onSelect,
  laneStatus,
  laneAvatar,
  incomplete,
  footer,
}: {
  timeline: Timeline;
  selectedId: string | null;
  onSelect: (marker: TimelineMarker | null) => void;
  laneStatus: (lane: TimelineLane) => LaneStatus | null;
  /** `decorative` when the lane's name is written beside it. */
  laneAvatar: (lane: TimelineLane, size: number, decorative: boolean) => ReactNode;
  /** A sweep read failed — "nothing in this window" would be an absence claim. */
  incomplete: boolean;
  /** Rendered under the line (the page's "see it below" hint, say). */
  footer?: ReactNode;
}) {
  useFormatPreferences();
  const { ref, width } = useWidth<HTMLDivElement>(960);
  const [showAll, setShowAll] = useState(false);

  if (timeline.markerCount < MIN_TIMELINE_MARKERS) {
    return (
      <div ref={ref}>
        <TimelineStrip timeline={timeline} incomplete={incomplete} />
      </div>
    );
  }

  const compact = width < 640;
  const gutter = compact ? 52 : 168;
  const plotLeft = gutter;
  const plotRight = width - (compact ? 12 : 24);
  const top = 30;
  const domainFrom = compact ? shiftDate(timeline.today, -7) : timeline.from;
  const domainTo = compact ? shiftDate(timeline.today, 10) : timeline.to;
  const span = Math.max(1, daysBetween(domainFrom, domainTo));
  const x = (iso: string) => {
    const d = Math.min(Math.max(daysBetween(domainFrom, iso), 0), span);
    return plotLeft + (d / span) * (plotRight - plotLeft);
  };
  const lanes = showAll ? [...timeline.lanes, ...timeline.overflow] : timeline.lanes;
  const todayX = x(timeline.today);
  const windowX = x(shiftDate(timeline.today, -timeline.lookback));

  // Weekly ticks, counted back and forward from today so today always carries one.
  const ticks: string[] = [];
  for (let d = timeline.today; d >= domainFrom; d = shiftDate(d, -7)) ticks.unshift(d);
  for (let d = shiftDate(timeline.today, 7); d <= domainTo; d = shiftDate(d, 7)) ticks.push(d);

  const placedByLane = lanes.map((lane) =>
    place(
      lane.markers.filter((m) => (m.end ?? m.start) >= domainFrom && m.start <= domainTo),
      x,
      plotLeft,
      plotRight,
      !compact,
      timeline.today,
    ),
  );
  const geometry = placedByLane.map((placed) => laneGeometry(placed, compact));
  const laneTop = geometry.map((_, i) => top + geometry.slice(0, i).reduce((sum, g) => sum + g.height, 0));
  const bottom = top + geometry.reduce((sum, g) => sum + g.height, 0);
  const height = bottom + 52;
  const rowY = (laneIndex: number, row: 0 | 1) => laneTop[laneIndex] + geometry[laneIndex].rows[row];

  const summary = [
    `Timeline from ${shortDay(domainFrom)} to ${shortDay(domainTo)}, today ${shortDay(timeline.today)}.`,
    ...lanes.map(
      (lane) =>
        `${lane.label}: ${lane.markers
          .map((m) => `${m.label} (${KIND_WORD[m.kind].toLowerCase()}, ${markerWhen(m, timeline.today)})`)
          .join("; ")}.`,
    ),
  ].join(" ");

  const selected = lanes
    .flatMap((lane, i) => placedByLane[i].map((p) => ({ ...p, laneIndex: i, lane })))
    .find((p) => p.marker.id === selectedId);

  const quietText =
    timeline.quiet.length === 0
      ? null
      : timeline.mode === "domains"
        ? `Nothing in ${joinPhrases(timeline.quiet)} yet.`
        : incomplete
          ? `Not everything for ${joinPhrases(timeline.quiet)} could be checked.`
          : `${joinPhrases(timeline.quiet)} ${timeline.quiet.length === 1 ? "has" : "have"} nothing in this window.`;

  return (
    <div ref={ref} className="relative">
      <svg
        width={width}
        height={height}
        role="img"
        aria-label={summary}
        className="block max-w-full font-sans"
      >
        <text x={0} y={16} className="fill-muted-foreground text-[10.5px] font-bold tracking-[0.1em]">
          {timeline.mode === "people" ? "PERSON" : "RECORD"}
        </text>
        <rect x={plotLeft} y={top} width={Math.max(0, todayX - plotLeft)} height={bottom - top} className="fill-background/50" />
        <rect x={windowX} y={top} width={Math.max(0, todayX - windowX)} height={bottom - top} className="fill-foreground/[0.05]" />
        {!compact && windowX - plotLeft > 110 && (
          <text x={plotLeft + 6} y={16} className="fill-muted-foreground text-[10.5px] font-bold tracking-[0.1em]">
            BEHIND YOU
          </text>
        )}
        {!compact && todayX - 36 - (windowX + 6) > 84 && (
          <text x={windowX + 6} y={16} className="fill-foreground/80 text-[10.5px] font-bold tracking-[0.1em]">
            {`LAST ${timeline.lookback} DAYS`}
          </text>
        )}
        {!compact && plotRight - todayX > 90 && (
          <text x={todayX + 44} y={16} className="fill-muted-foreground text-[10.5px] font-bold tracking-[0.1em]">
            AHEAD
          </text>
        )}
        {lanes.map((lane, i) => (
          <line
            key={lane.key}
            x1={0}
            x2={plotRight}
            y1={laneTop[i] + geometry[i].height}
            y2={laneTop[i] + geometry[i].height}
            className="stroke-border"
          />
        ))}
        {ticks.map((d) => (
          <line key={`g${d}`} x1={x(d)} x2={x(d)} y1={top} y2={bottom} className="stroke-border" strokeDasharray="2 4" />
        ))}

        {lanes.map((_lane, i) =>
          placedByLane[i].map(({ marker: m, row, label, tail }) => {
            const y = rowY(i, row);
            const x0 = x(m.start);
            const x1 = m.end ? x(m.end) : x0;
            const sel = m.id === selectedId;
            return (
              <g key={m.id}>
                {sel && <circle cx={x(anchorOf(m))} cy={y} r={15} className="fill-foreground/15" />}
                {m.kind === "flag" && (
                  <>
                    <rect x={x0} y={y - 3} width={Math.max(0, x1 - x0)} height={6} rx={3} className={cn(SEVERITY_FILL[m.severity ?? "attention"], "opacity-40")} />
                    <polygon points={`${x0},${y - 8} ${x0 + 8},${y} ${x0},${y + 8} ${x0 - 8},${y}`} className={SEVERITY_FILL[m.severity ?? "attention"]} />
                  </>
                )}
                {m.kind === "overdue" && (
                  <>
                    <line x1={x0} x2={x1} y1={y} y2={y} className="stroke-clay" strokeWidth={2.5} strokeDasharray="3 3" />
                    <circle cx={x0} cy={y} r={6.5} className="fill-clay" />
                  </>
                )}
                {m.kind === "cleared" && (
                  <>
                    <rect x={x0} y={y - 3} width={Math.max(0, x1 - x0)} height={6} rx={3} className="fill-muted-foreground opacity-40" />
                    <circle cx={x1} cy={y} r={8.5} className="fill-sage" />
                    <path d={`M${x1 - 3.9} ${y + 0.3} l2.6 2.6 l4.8 -5.2`} fill="none" className="stroke-background" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" />
                  </>
                )}
                {m.kind === "upcoming" && (
                  <circle cx={x0} cy={y} r={6.5} className="fill-card stroke-primary" strokeWidth={2.5} />
                )}
                {m.kind === "course" && (
                  <>
                    <rect x={x0} y={y - 4} width={Math.max(0, x1 - x0)} height={8} rx={4} className="fill-plum opacity-40" />
                    <circle cx={x1} cy={y} r={4.5} className="fill-plum" />
                  </>
                )}
                {label && (
                  <text
                    x={label.x}
                    y={label.above ? y - 12 : y + 4}
                    textAnchor={label.anchor}
                    className={cn(
                      "text-[12px]",
                      m.kind === "overdue" || (m.kind === "flag" && m.severity !== "watch") ? "font-bold" : "font-semibold",
                      m.kind === "overdue"
                        ? "fill-clay"
                        : m.kind === "cleared" || m.kind === "course"
                          ? "fill-muted-foreground"
                          : "fill-foreground",
                    )}
                  >
                    {label.text}
                  </text>
                )}
                {tail && (
                  <text x={tail.x} y={y + 4} className="fill-plum text-[12px] font-semibold">
                    {tail.text}
                  </text>
                )}
              </g>
            );
          }),
        )}

        <line x1={0} x2={plotRight} y1={bottom} y2={bottom} className="stroke-muted-foreground/60" />
        {ticks.map((d) => (
          <text
            key={`t${d}`}
            x={x(d)}
            y={bottom + 18}
            textAnchor="middle"
            className={cn("text-[11.5px]", d === timeline.today ? "fill-primary font-bold" : "fill-muted-foreground")}
          >
            {shortDay(d)}
          </text>
        ))}
        <text x={(plotLeft + plotRight) / 2} y={bottom + 42} textAnchor="middle" className="fill-muted-foreground text-[11.5px] font-semibold">
          Date
        </text>
        <line x1={todayX} x2={todayX} y1={top - 6} y2={bottom} className="stroke-primary" strokeWidth={2} />
        <rect x={todayX - 30} y={4} width={60} height={20} rx={10} className="fill-primary" />
        <text x={todayX} y={18} textAnchor="middle" className="fill-primary-foreground text-[11px] font-bold">
          Today
        </text>
      </svg>

      {/* Lane labels — HTML so the avatars are the app's real ones. */}
      {lanes.map((lane, i) => {
        const status = compact ? null : laneStatus(lane);
        return (
          <div
            key={lane.key}
            className="absolute left-0 flex items-center gap-2.5"
            style={{ top: laneTop[i], height: geometry[i].height, width: gutter - 8 }}
          >
            {laneAvatar(lane, 30, !compact)}
            {!compact && (
              <div className="min-w-0 leading-tight">
                <p className="truncate text-[14px] font-bold">{lane.label}</p>
                {status && (
                  <p className={cn("truncate text-[12px] font-semibold", STATUS_TONE[status.tone])}>{status.text}</p>
                )}
              </div>
            )}
          </div>
        );
      })}

      {/* The markers themselves, as buttons over the drawing. */}
      {lanes.map((lane, i) =>
        placedByLane[i].map(({ marker: m, row }) => (
          <button
            key={`b${m.id}`}
            type="button"
            aria-pressed={m.id === selectedId}
            aria-label={`${lane.label}: ${m.label}, ${KIND_WORD[m.kind].toLowerCase()} ${markerWhen(m, timeline.today)}`}
            onClick={() => onSelect(m.id === selectedId ? null : m)}
            className="absolute size-9 -translate-x-1/2 -translate-y-1/2 rounded-full outline-none transition-colors hover:bg-foreground/10 focus-visible:ring-2 focus-visible:ring-primary"
            style={{ left: x(anchorOf(m)), top: rowY(i, row) }}
          />
        )),
      )}

      {selected && (
        // Inverted (light on the dark band) so the card reads as lifted off the line.
        <div
          className={cn(
            "absolute z-10 w-[260px] rounded-2xl bg-foreground p-3.5 text-background shadow-[0_12px_28px_-10px_rgba(0,0,0,0.6)]",
            // Lower lanes open upwards, so the card never hides the lanes it isn't about.
            selected.laneIndex >= lanes.length / 2 && "-translate-y-full",
          )}
          style={{
            left: Math.min(Math.max(x(anchorOf(selected.marker)) - 130, 0), Math.max(0, width - 260)),
            top:
              selected.laneIndex >= lanes.length / 2
                ? rowY(selected.laneIndex, selected.row) - 18
                : rowY(selected.laneIndex, selected.row) + 18,
          }}
        >
          <p className="flex items-center gap-2 text-[11px] font-bold uppercase tracking-[0.1em] text-background/65">
            <span
              aria-hidden="true"
              className={cn(
                "size-2 shrink-0 rounded-full",
                selected.marker.kind === "flag" && selected.marker.severity === "watch"
                  ? "bg-steel"
                  : DOT_TONE[selected.marker.kind],
              )}
            />
            {selected.lane.label} · {KIND_WORD[selected.marker.kind]}
          </p>
          <p className="mt-1.5 text-[14px] font-bold leading-snug">{selected.marker.label}</p>
          <p className="mt-0.5 text-[12.5px] text-background/70">
            {markerWhen(selected.marker, timeline.today)}
          </p>
          {selected.marker.to && (
            <Link
              to={selected.marker.to}
              className="mt-2 inline-flex items-center gap-1.5 text-[13px] font-bold text-accent underline decoration-accent/40 underline-offset-2 hover:decoration-accent"
            >
              Open
              <ArrowRight className="size-3.5" aria-hidden="true" />
            </Link>
          )}
        </div>
      )}

      {(timeline.overflow.length > 0 || quietText) && (
        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl bg-background/50 py-2 pl-3.5 pr-2 text-[13px] text-muted-foreground">
          {quietText && (
            <span className="min-w-0 flex-1">
              {timeline.mode === "people" && !incomplete ? (
                <>
                  <span className="font-bold text-foreground">{joinPhrases(timeline.quiet)}</span>
                  {` ${timeline.quiet.length === 1 ? "has" : "have"} nothing in this window.`}
                </>
              ) : (
                quietText
              )}
            </span>
          )}
          {timeline.overflow.length > 0 && (
            <button
              type="button"
              onClick={() => setShowAll((v) => !v)}
              aria-expanded={showAll}
              className="ml-auto min-h-[40px] rounded-[10px] border border-border px-3.5 font-bold text-foreground hover:bg-muted/40"
            >
              {showAll ? "Show fewer" : `Show everyone (${timeline.lanes.length + timeline.overflow.length})`}
            </button>
          )}
        </div>
      )}
      <Legend markers={placedByLane.flat().map((p) => p.marker)} />
      {footer}
    </div>
  );
}

/** The line with too little on it to be worth drawing: the same facts, said in a sentence. */
function TimelineStrip({ timeline, incomplete }: { timeline: Timeline; incomplete: boolean }) {
  useFormatPreferences();
  const markers = [...timeline.lanes, ...timeline.overflow].flatMap((l) => l.markers);
  return (
    <div className="rounded-xl border border-dashed border-border px-4 py-3.5 text-[14px]">
      {markers.length === 0 ? (
        <p className="text-muted-foreground">
          {incomplete
            ? "Some records couldn't be loaded, so the timeline may be missing things."
            : `Nothing on the timeline in the last ${timeline.lookback} days or the next three weeks.`}
        </p>
      ) : (
        <ul className="flex flex-wrap gap-x-5 gap-y-1.5">
          {markers.map((m) => (
            <li key={m.id}>
              <span className="font-semibold">{m.label}</span>{" "}
              <span className="text-muted-foreground">· {markerWhen(m, timeline.today)}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
