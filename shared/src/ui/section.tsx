import type { HTMLAttributes, KeyboardEvent as ReactKeyboardEvent, ReactNode } from "react";
import { useRef } from "react";
import { Card } from "./card";
import { cn } from "../lib/cn";

/** The editorial accent palette from the design export — each has a soft tint surface.
 *  Used for category/status colour on icon tiles, dots and chips. */
export type Tone = "teal" | "sage" | "clay" | "ochre" | "plum" | "steel" | "muted";

const TONE_TILE: Record<Tone, string> = {
  teal: "bg-accent text-primary",
  sage: "bg-sage-tint text-sage",
  clay: "bg-clay-tint text-clay",
  ochre: "bg-ochre-tint text-ochre",
  plum: "bg-plum-tint text-plum",
  steel: "bg-steel-tint text-steel",
  muted: "bg-muted text-muted-foreground",
};

const TONE_DOT: Record<Tone, string> = {
  teal: "bg-primary",
  sage: "bg-sage",
  clay: "bg-clay",
  ochre: "bg-ochre",
  plum: "bg-plum",
  steel: "bg-steel",
  muted: "bg-ink-3",
};

/** Small uppercase micro-label — the design's section/eyebrow tracking-wide caps. */
export function SectionLabel({
  children,
  tone = "muted",
  className,
}: {
  children: ReactNode;
  tone?: "muted" | "teal";
  className?: string;
}) {
  return (
    <p
      className={cn(
        "text-[11px] font-semibold uppercase tracking-[0.12em]",
        tone === "teal" ? "text-primary" : "text-ink-3",
        className,
      )}
    >
      {children}
    </p>
  );
}

/** A teal text action ("View all", "Manage") — renders a button or, with `as`, any element. */
export function ActionLink({ className, ...props }: HTMLAttributes<HTMLSpanElement>) {
  return (
    <span
      className={cn(
        "cursor-pointer text-[12px] font-semibold text-primary hover:underline",
        className,
      )}
      {...props}
    />
  );
}

/** The canonical content card: surface + hairline + 18px radius + soft shadow, with an
 *  optional uppercase section header and a trailing action (the design's card pattern). */
export function SectionCard({
  label,
  labelTone,
  action,
  children,
  className,
  bodyClassName,
  id,
}: {
  label?: ReactNode;
  labelTone?: "muted" | "teal";
  action?: ReactNode;
  children?: ReactNode;
  className?: string;
  bodyClassName?: string;
  id?: string;
}) {
  return (
    <Card id={id} className={cn("p-[18px]", className)}>
      {(label || action) && (
        // Wraps only when label + action exceed the card, so a wide action (the People
        // toolbar) drops under its label at 320 px instead of widening the page.
        <div className="mb-3 flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
          {label ? <SectionLabel tone={labelTone}>{label}</SectionLabel> : <span />}
          {action}
        </div>
      )}
      <div className={bodyClassName}>{children}</div>
    </Card>
  );
}

/** A short muted description shown under a SectionCard's label. Shared across Settings,
 *  the Security page and anywhere a card needs a one-line intro. */
export function CardNote({ children }: { children: ReactNode }) {
  return <p className="mb-4 text-[13px] leading-relaxed text-muted-foreground">{children}</p>;
}

/** A coloured rounded-square icon container (design: 34–36px tinted tile). */
export function IconTile({
  tone = "teal",
  size = 34,
  className,
  children,
}: {
  tone?: Tone;
  size?: number;
  className?: string;
  children: ReactNode;
}) {
  return (
    <span
      className={cn(
        "grid shrink-0 place-items-center rounded-[10px] [&_svg]:size-[18px]",
        TONE_TILE[tone],
        className,
      )}
      style={{ width: size, height: size }}
    >
      {children}
    </span>
  );
}

/** A small status dot in an accent tone. */
/** The status pill — a tinted uppercase chip ("Overdue", "Severe", "Up to date").
 *  One markup, tone passed by the caller; never re-rolled per page. */
export function StatusPill({ className, children }: { className?: string; children: ReactNode }) {
  return (
    <span
      className={cn(
        "shrink-0 rounded-full px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-wide",
        className,
      )}
    >
      {children}
    </span>
  );
}

export function Dot({ tone = "teal", className }: { tone?: Tone; className?: string }) {
  return <span className={cn("size-2 shrink-0 rounded-full", TONE_DOT[tone], className)} />;
}

/** Wraps rows so each gets a hairline divider above it (except the first) — the design's
 *  list pattern (`border-top` between rows). */
export function DividedList({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("divide-y divide-border", className)} {...props} />;
}

/** One list row: leading visual (dot/tile/avatar), title + subtitle, optional trailing.
 *  `wrap` lets a long title/subtitle break onto more lines instead of truncating — for rows
 *  whose full name matters on a narrow screen. */
export function ListRow({
  leading,
  title,
  subtitle,
  trailing,
  onClick,
  className,
  wrap = false,
}: {
  leading?: ReactNode;
  title: ReactNode;
  subtitle?: ReactNode;
  trailing?: ReactNode;
  onClick?: () => void;
  className?: string;
  wrap?: boolean;
}) {
  const Tag = onClick ? "button" : "div";
  const fit = wrap ? "[overflow-wrap:anywhere]" : "truncate";
  return (
    <Tag
      onClick={onClick}
      className={cn(
        "flex w-full items-center gap-3 py-2.5 text-left",
        onClick && "transition-colors hover:opacity-80",
        className,
      )}
    >
      {leading}
      <div className="min-w-0 flex-1">
        <p className={cn(fit, "text-sm font-semibold")}>{title}</p>
        {subtitle != null && (
          <p className={cn(fit, "text-[12px] font-medium text-muted-foreground")}>{subtitle}</p>
        )}
      </div>
      {trailing}
    </Tag>
  );
}

/**
 * Segmented (pill) control — the design's `.seg` group (active = raised surface chip).
 *
 * It declares `role="tablist"`, which is a promise about keyboard behaviour, and that promise
 * was not being kept: every tab sat in the tab order and the arrow keys did nothing. On the
 * Measurements page — 25 metric tabs — a keyboard user needed **24 Tab presses** to reach the
 * chart, and a screen-reader user got a tablist whose arrow keys were inert.
 *
 * Now follows the WAI-ARIA Tabs pattern: roving tabindex (only the selected tab is a tab
 * stop), Arrow keys to move selection, Home/End to jump to the ends. `panelId` links the
 * tablist to the region it controls so `aria-selected` refers to something.
 */
export function Segmented<T extends string>({
  options,
  value,
  onChange,
  className,
  size = "md",
  label,
  panelId,
}: {
  options: { value: T; label: ReactNode }[];
  value: T;
  onChange: (v: T) => void;
  className?: string;
  size?: "sm" | "md";
  /** Accessible name for the group, e.g. "Metric". */
  label?: string;
  /** id of the `role="tabpanel"` these tabs control. */
  panelId?: string;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);

  const move = (from: number, delta: number) => {
    if (options.length === 0) return;
    const next = (from + delta + options.length) % options.length;
    onChange(options[next].value);
    // Selection follows focus (the pattern's default for a cheap panel swap), so move focus
    // too — otherwise the arrow key changes the chart while focus stays behind.
    refs.current[next]?.focus();
  };

  const onKeyDown = (e: ReactKeyboardEvent<HTMLButtonElement>, index: number) => {
    switch (e.key) {
      case "ArrowRight":
      case "ArrowDown":
        e.preventDefault();
        move(index, 1);
        break;
      case "ArrowLeft":
      case "ArrowUp":
        e.preventDefault();
        move(index, -1);
        break;
      case "Home":
        e.preventDefault();
        move(index, -index);
        break;
      case "End":
        e.preventDefault();
        move(index, options.length - 1 - index);
        break;
    }
  };

  // If `value` isn't in `options` nothing would be a tab stop and the group becomes
  // unreachable by keyboard — fall back to the first tab.
  const selectedIndex = Math.max(
    0,
    options.findIndex((o) => o.value === value),
  );

  return (
    <div
      className={cn(
        "inline-flex flex-wrap items-center gap-1 rounded-full border border-border bg-muted p-1",
        className,
      )}
      role="tablist"
      aria-label={label}
    >
      {options.map((o, i) => {
        const active = o.value === value;
        return (
          <button
            key={o.value}
            ref={(el) => {
              refs.current[i] = el;
            }}
            type="button"
            role="tab"
            aria-selected={active}
            aria-controls={panelId}
            tabIndex={i === selectedIndex ? 0 : -1}
            onKeyDown={(e) => onKeyDown(e, i)}
            onClick={() => onChange(o.value)}
            className={cn(
              "min-h-[44px] min-w-[44px] rounded-full font-semibold transition-colors",
              size === "sm" ? "px-3 py-1 text-xs" : "px-3.5 py-1.5 text-[13px]",
              active
                ? "bg-card text-foreground shadow-sm"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}
