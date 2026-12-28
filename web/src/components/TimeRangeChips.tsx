import { X } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { FormattedDateInput } from "@/components/ui/input";
import { Segmented } from "@/components/ui/section";
import { TIME_RANGE_PRESETS, type TimeRangeSel } from "@/lib/timeRange";
import { addDays } from "@/lib/workouts";
import { cn, localDaysAgo, today as todayIso } from "@/lib/utils";

/**
 * Is there more row to the right (or left) than is currently visible?
 *
 * The preset row hides its scrollbar, and the comment used to claim "the pill overhang is
 * the affordance" — but on a narrow card the row clips flush at the container edge with no
 * overhang at all, so "Custom" simply looked absent.
 * A fade on whichever edge has content beyond it is the honest signal, and it must be
 * measured rather than always-on, or a row that fits gets a phantom fade.
 */
function useEdgeOverflow(ref: React.RefObject<HTMLElement | null>) {
  const [edges, setEdges] = useState({ start: false, end: false });
  const measure = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const max = el.scrollWidth - el.clientWidth;
    setEdges({ start: el.scrollLeft > 1, end: max > 1 && el.scrollLeft < max - 1 });
  }, [ref]);

  useLayoutEffect(() => {
    measure();
    const el = ref.current;
    if (!el) return;
    // ResizeObserver is absent in some test/SSR environments; the row still works, it just
    // won't re-measure on resize.
    const ro = typeof ResizeObserver === "function" ? new ResizeObserver(measure) : null;
    ro?.observe(el);
    return () => ro?.disconnect();
  }, [measure, ref]);

  return { edges, measure };
}

/** The one shared time-range selector — a segmented pill group of presets
 *  (7D/14D/30D/90D/1Y/All) + a "Custom" segment. Picking "Custom" morphs the row **in
 *  place** into from/to date inputs (with a close button to return to the presets). Used by
 *  every chart/analytics window (measurements, glucose, sleep, nutrition, exercise, …) so
 *  they stay uniform — one concept, one component, in the app's `Segmented` style. Callers
 *  with domain-specific windows pass `presets` (e.g. the cycle BBT chart's "This cycle"/
 *  "All") and keep the same Custom behaviour. Twin: Android `ui/TimeRange.kt`. */
export function TimeRangeChips({
  value,
  onChange,
  size = "sm",
  presets = TIME_RANGE_PRESETS,
  anchor,
}: {
  value: TimeRangeSel;
  onChange: (v: TimeRangeSel) => void;
  size?: "sm" | "md";
  presets?: { key: string; label: string }[];
  /** The civil date a fresh custom range ends on, when that isn't today: the offline viewer
   *  passes the series' last reading, because an old archive has nothing near the wall clock. */
  anchor?: string;
}) {
  const today = todayIso(); // TZ-safe device-local date (UTC toISOString rolled over near midnight)
  const seedEnd = anchor ?? today;
  const seedStart = anchor ? addDays(anchor, -14) : localDaysAgo(14);
  const isCustom = value.preset === "custom";
  const presetRow = useRef<HTMLDivElement>(null);
  const { edges, measure } = useEdgeOverflow(presetRow);
  // Remember the last non-custom preset so the close button restores it.
  const lastPreset = useRef(isCustom ? (presets[0]?.key ?? "30d") : value.preset);
  useEffect(() => {
    if (value.preset !== "custom") lastPreset.current = value.preset;
  }, [value.preset]);

  const options = [
    ...presets.map((p) => ({ value: p.key, label: p.label })),
    { value: "custom", label: "Custom" },
  ];
  const dateInput =
    "rounded-full bg-card px-2 py-1 text-xs shadow-sm outline-none focus-visible:ring-2 focus-visible:ring-ring";

  return isCustom ? (
    // Custom range — occupies the same space the presets did, in the same pill.
    <div
      key="custom"
      className="inline-flex max-w-full animate-range-swap flex-wrap items-center gap-1.5 rounded-2xl border border-border bg-muted p-1"
    >
      {/* Formatted face, not the bare native control: these were the one pair of date inputs
          in the app still rendering in the browser locale, so the same page could show
          08/24/2026 here and 24/08/2026 in a dialog. */}
      <FormattedDateInput
        type="date"
        value={value.start ?? seedStart}
        max={value.end ?? seedEnd}
        onChange={(e) => onChange({ ...value, preset: "custom", start: e.target.value })}
        faceClassName={dateInput}
        aria-label="From date"
      />
      <span className="text-xs text-muted-foreground">→</span>
      <FormattedDateInput
        type="date"
        value={value.end ?? seedEnd}
        min={value.start}
        max={today}
        onChange={(e) => onChange({ ...value, preset: "custom", end: e.target.value })}
        faceClassName={dateInput}
        aria-label="To date"
      />
      <button
        type="button"
        onClick={() => onChange({ preset: lastPreset.current })}
        aria-label="Exit custom range"
        className="grid min-h-11 min-w-11 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-card hover:text-foreground"
      >
        <X className="size-3.5" />
      </button>
    </div>
  ) : (
    // The preset pill row must never widen the page: it scrolls inside its own container on
    // narrow screens. The overhang alone wasn't a clear affordance — at 390px the last pill
    // clipped mid-word ("Cus"), which reads as a truncated list rather than a scrollable one
    // — so
    // a fade marks the edge.
    //
    // Two branches each shipped a fix; this is the MEASURED one, kept because the
    // always-on overlay it replaces faded a row that fits (a phantom affordance), kept fading
    // the right edge after you had already scrolled to the end, and painted
    // `bg-gradient-to-l from-background` — which is the wrong colour wherever these chips sit
    // on a card (`--card`), which is most of their call sites. A mask fades the CONTENT, so it
    // is background-agnostic, and it is driven by measurement so it appears only on an edge
    // that genuinely has more beyond it. Pinned by TimeRangeChips.test.tsx.
    <div
      key="presets"
      ref={presetRow}
      onScroll={measure}
      className={cn(
        "min-w-0 max-w-full animate-range-swap overflow-x-auto [-ms-overflow-style:none] [scrollbar-width:none] [&::-webkit-scrollbar]:hidden",
        edges.start && edges.end && "[mask-image:linear-gradient(to_right,transparent,#000_1.5rem,#000_calc(100%-1.5rem),transparent)]",
        edges.start && !edges.end && "[mask-image:linear-gradient(to_right,transparent,#000_1.5rem)]",
        !edges.start && edges.end && "[mask-image:linear-gradient(to_right,#000_calc(100%-1.5rem),transparent)]",
      )}
    >
      <Segmented
        size={size}
        label="Time range"
        options={options}
        value={value.preset}
        onChange={(key) =>
          onChange(
            key === "custom"
              ? // Default a fresh custom range to the last 2 weeks (not today→today, an empty range).
                { preset: "custom", start: value.start ?? seedStart, end: value.end ?? seedEnd }
              : { preset: key },
          )
        }
      />
    </div>
  );
}
