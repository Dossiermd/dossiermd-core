import { CalendarDays, ChevronDown, ChevronLeft, ChevronRight } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useDateGrid } from "@/components/DateGrid";
import { cn, formatDate, today } from "@/lib/utils";

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const MONTH_NAMES = Array.from({ length: 12 }, (_, i) => formatDate(`2000-${String(i + 1).padStart(2, "0")}-01`, { month: "short" }));
const pad = (n: number) => String(n).padStart(2, "0");
export const isoOf = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

/** The 42 dates (6 weeks, Monday-start) covering `month`, including leading/trailing days. */
export function monthGridCells(year: number, month: number): Date[] {
  const first = new Date(year, month, 1);
  const offset = (first.getDay() + 6) % 7; // Monday-start
  const start = new Date(year, month, 1 - offset);
  return Array.from({ length: 42 }, (_, i) => {
    const d = new Date(start);
    d.setDate(start.getDate() + i);
    return d;
  });
}

export interface MonthGridDayCtx {
  inMonth: boolean;
  isToday: boolean;
  dIso: string;
}

/**
 * The shared month-calendar element: a bordered card with a header (month label — click it
 * for a month/year jump popover — Today, prev/next + optional extra controls), a
 * Monday-start weekday row, and the 6×7 grid of
 * full-size cells (out-of-month cells shaded, today's date circled). Callers fill each cell
 * via `renderDay`, tint/ring it via `cellClassName`, make whole cells clickable via
 * `onDayClick`, and append a legend via `footer`. Clickable cells get an aria-label of the
 * full date; callers expose visual-only meaning (e.g. period/fertile tints) to screen
 * readers by returning a suffix from `dayLabel`. Controlled month so the caller can
 * compute per-day data for the visible range. Used by the dashboard calendar and the cycle
 * page calendar so they're one element, not two.
 */
export function MonthGrid({
  month,
  onMonthChange,
  renderDay,
  onDayClick,
  cellClassName,
  dayLabel,
  headerActions,
  footer,
  selectedDate,
}: {
  month: { y: number; m: number };
  onMonthChange: (month: { y: number; m: number }) => void;
  renderDay?: (date: Date, ctx: MonthGridDayCtx) => ReactNode;
  onDayClick?: (dIso: string, date: Date) => void;
  cellClassName?: (date: Date, ctx: MonthGridDayCtx) => string | undefined;
  dayLabel?: (date: Date, ctx: MonthGridDayCtx) => string | undefined;
  headerActions?: ReactNode;
  footer?: ReactNode;
  selectedDate?: string | null;
}) {
  useFormatPreferences();
  const todayIso = today();
  const now = new Date(`${todayIso}T12:00:00`);
  const cells = useMemo(() => monthGridCells(month.y, month.m), [month.y, month.m]);
  const navigation = useDateGrid(isoOf(cells[0]), isoOf(cells[41]), todayIso, "month", date => {
    const [y, m] = date.split("-").map(Number);
    onMonthChange({ y, m: m - 1 });
  });
  const monthLabel = formatDate(`${month.y}-${pad(month.m + 1)}-01`, {
    month: "long",
    year: "numeric",
  });
  const move = (delta: number) => {
    const d = new Date(month.y, month.m + delta, 1);
    onMonthChange({ y: d.getFullYear(), m: d.getMonth() });
  };

  // Month/year jump popover — clicking the header label opens a year stepper + month grid
  // so any month/year combo is two clicks away (vs paging arrows). Hand-rolled panel with
  // an outside-pointerdown close, the Combobox idiom.
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerYear, setPickerYear] = useState(month.y);
  const pickerRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!pickerOpen) return;
    const onDown = (e: PointerEvent) => {
      if (pickerRef.current && !pickerRef.current.contains(e.target as Node))
        setPickerOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    return () => document.removeEventListener("pointerdown", onDown);
  }, [pickerOpen]);

  const triggerRef = useRef<HTMLButtonElement>(null);
  const closePicker = (restoreFocus: boolean) => {
    setPickerOpen(false);
    if (restoreFocus) requestAnimationFrame(() => triggerRef.current?.focus());
  };
  useEffect(() => {
    if (!pickerOpen) return;
    const active =
      pickerRef.current?.querySelector<HTMLButtonElement>('[role="dialog"] [aria-current="date"]')
      ?? pickerRef.current?.querySelector<HTMLButtonElement>('[role="dialog"] button');
    active?.focus();
  }, [pickerOpen]);

  return (
    <div className="rounded-lg border bg-card">
      {/* Wraps on a narrow screen: the controls drop to a right-aligned second row instead
          of pushing the page wider than the phone. Desktop is unchanged. */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b p-3">
        <div
          ref={pickerRef}
          className="relative"
          onKeyDown={(e) => {
            if (e.key === "Escape" && pickerOpen) {
              e.stopPropagation();
              closePicker(true);
            }
          }}
          onBlur={(e) => {
            // No next target means a click on plain text (or any button in Safari), not a move away.
            if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget)) {
              setPickerOpen(false);
            }
          }}
        >
          <h2 className="text-sm font-semibold">
            <button
              ref={triggerRef}
              type="button"
              aria-haspopup="dialog"
              aria-expanded={pickerOpen}
              onClick={() => {
                setPickerYear(month.y);
                setPickerOpen((o) => !o);
              }}
              className="-mx-1.5 -my-1 flex min-h-[44px] items-center gap-2 whitespace-nowrap rounded-md px-1.5 py-1 transition-colors hover:bg-accent/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <CalendarDays className="size-4 text-muted-foreground" aria-hidden="true" /> {monthLabel}
              <ChevronDown className="size-3.5 text-muted-foreground" aria-hidden="true" />
              <span className="sr-only">— jump to a month</span>
            </button>
          </h2>
          {pickerOpen && (
            <div
              role="dialog"
              aria-label="Jump to month and year"
              className="absolute left-0 top-full z-20 mt-1.5 w-60 rounded-lg border bg-card p-2 shadow-lg"
            >
              <div className="mb-2 flex items-center justify-between">
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label="Previous year"
                  onClick={() => setPickerYear((y) => y - 1)}
                >
                  <ChevronLeft aria-hidden="true" />
                </Button>
                <span className="text-sm font-semibold tabular-nums">{pickerYear}</span>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label="Next year"
                  onClick={() => setPickerYear((y) => y + 1)}
                >
                  <ChevronRight aria-hidden="true" />
                </Button>
              </div>
              <div className="grid grid-cols-3 gap-1">
                {MONTH_NAMES.map((name, i) => {
                  const isShown = pickerYear === month.y && i === month.m;
                  const isThisMonth = pickerYear === now.getFullYear() && i === now.getMonth();
                  return (
                    <button
                      key={name}
                      type="button"
                      aria-label={formatDate(`${pickerYear}-${pad(i + 1)}-01`, {
                        month: "long",
                        year: "numeric",
                      })}
                      aria-current={isShown ? "date" : undefined}
                      onClick={() => {
                        onMonthChange({ y: pickerYear, m: i });
                        closePicker(true);
                      }}
                      className={cn(
                        "min-h-[40px] rounded-md px-2 py-1.5 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        isShown
                          ? "bg-primary font-semibold text-primary-foreground"
                          : "hover:bg-accent/50",
                        !isShown && isThisMonth && "font-semibold text-primary",
                      )}
                    >
                      {name}
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>
        <div className="ml-auto flex flex-wrap items-center justify-end gap-1">
          {headerActions}
          <Button
            variant="ghost"
            size="sm"
            onClick={() => onMonthChange({ y: now.getFullYear(), m: now.getMonth() })}
          >
            Today
          </Button>
          <Button
            variant="ghost"
            size="icon"
            className="size-8"
            aria-label="Previous month"
            onClick={() => move(-1)}
          >
            <ChevronLeft />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            className="size-8"
            aria-label="Next month"
            onClick={() => move(1)}
          >
            <ChevronRight />
          </Button>
        </div>
      </div>

      <div className="grid grid-cols-7 border-b text-center text-xs font-medium text-muted-foreground">
        {WEEKDAYS.map((d) => (
          <div key={d} className="py-1.5">
            {d}
          </div>
        ))}
      </div>

      {navigation.announcement && <p role="status" className="sr-only">{navigation.announcement}</p>}
      <div role="grid" aria-label={monthLabel} aria-rowcount={6} aria-colcount={7}>
        {Array.from({ length: 6 }, (_, row) => <div key={row} role="row" className="grid grid-cols-7">
        {cells.slice(row * 7, row * 7 + 7).map((d, col) => {
          const i = row * 7 + col;
          const dIso = isoOf(d);
          const inMonth = d.getMonth() === month.m;
          const isToday = dIso === todayIso;
          const ctx: MonthGridDayCtx = { inMonth, isToday, dIso };
          const base = cn(
            "min-h-[84px] border-b border-r p-1 text-left align-top last:border-r-0 [&:nth-child(7n)]:border-r-0",
            i >= 35 && "border-b-0",
            !inMonth && "bg-[hsl(var(--calendar-outside))] text-muted-foreground",
            "hover:bg-accent/50 motion-reduce:transition-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px]",
            selectedDate === dIso && "[outline-style:solid] outline-2 outline-offset-[-2px]",
            cellClassName?.(d, ctx),
          );
          const inner = (
            <>
              <div
                className={cn(
                  "mb-0.5 inline-flex size-5 items-center justify-center rounded-full text-xs",
                  isToday && "bg-primary font-semibold text-primary-foreground",
                )}
              >
                {d.getDate()}
              </div>
              {renderDay?.(d, ctx)}
            </>
          );
          {
            const dateLabel = formatDate(dIso, {
              day: "numeric",
              month: "long",
              year: "numeric",
            });
            const extra = dayLabel?.(d, ctx);
            return (
              <div key={dIso} role="gridcell" aria-rowindex={row + 1} aria-colindex={col + 1} aria-selected={selectedDate === dIso} className="min-w-0">
              <button
                {...navigation.button(dIso)}
                data-date={dIso}
                type="button"
                aria-current={isToday ? "date" : undefined}
                aria-label={extra ? `${dateLabel} — ${extra}` : dateLabel}
                onClick={() => { navigation.activate(dIso); onDayClick?.(dIso, d); }}
                className={cn(base, "block h-full w-full")}
              >
                {inner}
              </button>
              </div>
            );
          }
        })}
        </div>)}
      </div>

      {footer}
    </div>
  );
}
