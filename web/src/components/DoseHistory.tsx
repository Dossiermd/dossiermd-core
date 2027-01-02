import { Check, ChevronLeft, ChevronRight, Contrast, Minus } from "lucide-react";
import { useId, useState } from "react";
import type { useDateGrid } from "@/components/DateGrid";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DOSE_DAY_LABEL, doseDaySummary, effectiveStart, gridMonthLabels, outsideRegimen, weekColumns, type DoseDayLook } from "@/lib/doseHistory";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useNewestInView } from "@/lib/newestInView";
import type { ReadState } from "@/lib/readState";
import { isTaken } from "@/lib/supplements";
import type { scheduleOf } from "@/lib/doseSchedule";
import type { doseTargetLabel } from "@/lib/supplements";
import { addDays } from "@/lib/workouts";
import { cn, formatDate, formatTime } from "@/lib/utils";

// TWIN: Android ui/DoseHistory.kt ↔ iOS UI/DoseHistory.swift.

const LOOK: Record<DoseDayLook, { cell: string; icon: typeof Check | null }> = {
  all: { cell: "border-sage bg-sage text-background", icon: Check },
  some: { cell: "border-ochre bg-ochre-tint text-foreground [&_svg]:text-ochre", icon: Contrast },
  missed: { cell: "border-ochre bg-ochre text-background", icon: Minus },
  off: { cell: "border-border text-muted-foreground", icon: null },
};
type Navigation = ReturnType<typeof useDateGrid>;
type GridProps = {
  start: string; today: string; selected: string; locked: boolean; navigation: Navigation;
  lookOf: (day: string) => DoseDayLook; describe: (day: string) => string; onSelect: (day: string) => void;
};
// cn() drops a bare "outline" beside "outline-2", so the style is written out.
const RING = "[outline-style:solid] outline-2 outline-offset-2 outline-foreground";
const FOCUS = "forced-colors:border-[CanvasText] disabled:opacity-50";

/** The colour key: each swatch with its icon and its words. */
export function DoseHistoryKey({ asNeeded, off }: { asNeeded: boolean; off: boolean }) {
  const looks: DoseDayLook[] = asNeeded ? ["all"] : ["all", "some", "missed"];
  if (off) looks.push("off");
  return (
    <ul aria-label="Colour key" className="flex flex-wrap gap-x-4 gap-y-1.5 text-[13px]">
      {looks.map(look => {
        const Icon = LOOK[look].icon;
        return <li key={look} className="flex items-center gap-2">
          <span aria-hidden="true" className={cn("grid size-[18px] place-items-center rounded-[5px] border", LOOK[look].cell)}>{Icon && <Icon className="size-3" />}</span>
          {asNeeded && look === "all" ? "Dose taken" : DOSE_DAY_LABEL[look]}
        </li>;
      })}
    </ul>
  );
}

/** Five Monday-first weeks of days to press, this week last. */
export function DoseCalendar({ start, today, selected, locked, navigation, lookOf, describe, onSelect }: GridProps) {
  const weeks = weekColumns(start, today);
  return (
    <div className="max-w-md">
      <div aria-hidden="true" className="mb-1.5 grid grid-cols-7 gap-1.5 text-center text-xs font-medium text-muted-foreground">
        {weeks[0].map(d => <span key={d}>{formatDate(d, { weekday: "short" })}</span>)}
      </div>
      <div role="grid" aria-label="Dose history" aria-rowcount={weeks.length} aria-colcount={7} className="grid gap-1.5">
        {weeks.map((week, row) => <div role="row" key={week[0]} className="grid grid-cols-7 gap-1.5">
          {week.map((d, column) => {
            // The month is named where it changes.
            const label = d === start || d.endsWith("-01") ? formatDate(d, { month: "short", day: "numeric" }) : d.slice(8).replace(/^0/, "");
            const look = lookOf(d);
            const Icon = LOOK[look].icon;
            return <div role="gridcell" aria-rowindex={row + 1} aria-colindex={column + 1} aria-selected={selected === d} key={d} className="min-w-0">
              {d > today ? <span className="grid min-h-[46px] place-items-center whitespace-nowrap text-xs text-muted-foreground">{label}</span> :
                <button {...navigation.button(d)} type="button" disabled={locked} data-history-date={d} onClick={() => onSelect(d)}
                  aria-label={describe(d)} title={describe(d)}
                  className={cn("flex min-h-[46px] w-full flex-col items-center justify-center gap-0.5 whitespace-nowrap rounded-xl border text-xs font-semibold motion-reduce:transition-none",
                    FOCUS, LOOK[look].cell, look === "off" && "border-transparent font-medium", selected === d && RING)}>
                  {label}
                  {Icon && <Icon aria-hidden="true" className="size-3.5" />}
                </button>}
            </div>;
          })}
        </div>)}
      </div>
    </div>
  );
}

/** One small square a day, a column a week; opens on the newest week. */
export function DoseYearGrid({ start, today, selected, locked, navigation, lookOf, describe, onSelect }: GridProps) {
  const weeks = weekColumns(start, today);
  const months = gridMonthLabels(weeks, start, today);
  const scroller = useNewestInView<HTMLDivElement>(`${start}/${today}`);
  return (
    <div ref={scroller} className="overflow-x-auto pb-1">
      <div className="inline-flex flex-col gap-1 p-1">
        <div aria-hidden="true" className="flex gap-[3px]">
          {weeks.map((week, i) => (
            <div key={week[0]} className={cn("flex w-3 whitespace-nowrap text-[10px] leading-none text-muted-foreground", i >= weeks.length - 2 && "justify-end")}>
              {months.get(i)}
            </div>
          ))}
        </div>
        <div role="grid" aria-label="Dose history" aria-rowcount={7} aria-colcount={weeks.length} className="flex flex-col gap-[3px]">
          {Array.from({ length: 7 }, (_, row) => <div role="row" key={row} className="flex gap-[3px]">
            {weeks.map((week, column) => {
              const d = week[row];
              const shown = d >= start && d <= today;
              return <div role="gridcell" aria-rowindex={row + 1} aria-colindex={column + 1} aria-selected={shown ? selected === d : undefined} key={d} className="size-3">
                {shown && <button {...navigation.button(d)} type="button" disabled={locked} data-history-date={d} onClick={() => onSelect(d)}
                  aria-label={describe(d)} title={describe(d)}
                  className={cn("block size-3 min-h-0 min-w-0 rounded-[2px] border motion-reduce:transition-none", FOCUS, LOOK[lookOf(d)].cell, selected === d && RING)} />}
              </div>;
            })}
          </div>)}
        </div>
      </div>
    </div>
  );
}

export type DoseHistoryIntake = { id: string; taken_on: string; taken_at?: string | null; dose?: string | null; status?: string | null };
export type DoseHistoryRegimen = Parameters<typeof scheduleOf>[0] & Parameters<typeof doseTargetLabel>[0] & { id: string; name: string; ended_on?: string | null };

/** What was recorded on one day. Looking writes nothing; removing an entry asks first. Shared with
 *  the offline viewer. */
export function DoseDayCard({ date, today, personName, supplement, history, canEdit, waiting = false, onRemove, steps }: {
  date: string; today: string; personName: string; supplement: DoseHistoryRegimen;
  history: ReadState<readonly DoseHistoryIntake[]>; canEdit: boolean;
  /** A read or write is under way: what is open stays open, and nothing can be removed until it ends. */
  waiting?: boolean;
  onRemove?: (intakeId: string) => Promise<void>;
  /** The day before and after buttons: the first day they reach, and what they do. */
  steps?: { first: string; onSelect: (day: string) => void };
}) {
  useFormatPreferences();
  const [removal, setRemoval] = useState<{ id: string; date: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const descriptionId = useId();
  const all = history.state === "known" ? history.value : [];
  const rows = all.filter(i => i.taken_on === date).sort((a, b) => (a.taken_at ?? "").localeCompare(b.taken_at ?? ""));
  // The offline viewer has no today.
  const anchor = today || date;
  const heading = formatDate(date, { weekday: "long", month: "long", day: "numeric", ...(date.slice(0, 4) !== today.slice(0, 4) ? { year: "numeric" } : {}) });
  const time = (i: DoseHistoryIntake) => i.taken_at ? formatTime(i.taken_at) : "Time not recorded";
  const removalDescription = (i: DoseHistoryIntake, index: number) => {
    const sameTime = rows.filter(r => time(r) === time(i)).length > 1;
    return `${i.taken_at ? `Remove the ${isTaken(i) ? "" : "skipped "}${time(i)} dose` : "Remove the dose with time not recorded"} · ${personName} · ${supplement.name} · ${formatDate(date, { weekday: "long", year: "numeric", month: "long", day: "numeric" })}${sameTime ? ` · ${i.dose ?? "Amount not recorded"} · entry ${index + 1} of ${rows.length}` : ""}`;
  };
  // An entry of another day is never the one being confirmed.
  const selected = removal?.date === date ? rows.find(i => i.id === removal.id) : undefined;
  async function confirmRemoval() {
    if (!selected || !canEdit || !onRemove || busy || waiting) return;
    setBusy(true); setError(null);
    try { await onRemove(selected.id); setRemoval(null); }
    catch { setError("Could not remove this entry. Try again."); }
    finally { setBusy(false); }
  }
  return (
    <section aria-label={heading} className="rounded-2xl border px-4 py-3 [overflow-wrap:anywhere]">
      <div className="flex items-center gap-2">
        <div role="status" className="min-w-0 flex-1">
          <p className="font-semibold">{date === today ? "Today, " : ""}{heading}</p>
          <p className="text-[13px] text-muted-foreground">
            {history.state === "pending" ? "Loading dose history…" : history.state === "unavailable" ? "Dose history is unavailable for this day."
              : doseDaySummary(supplement, rows, date, outsideRegimen(supplement, effectiveStart(supplement, all, anchor), date), anchor)}
          </p>
        </div>
        {steps && <>
          <Button variant="outline" size="icon" className="size-11" aria-label="Day before" disabled={date <= steps.first} onClick={() => steps.onSelect(addDays(date, -1))}><ChevronLeft /></Button>
          <Button variant="outline" size="icon" className="size-11" aria-label="Day after" disabled={date >= today} onClick={() => steps.onSelect(addDays(date, 1))}><ChevronRight /></Button>
        </>}
      </div>
      {rows.length > 0 && <ul className="mt-3 divide-y border-t">
        {rows.map((intake, index) => <li key={intake.id} className="flex min-h-12 items-center justify-between gap-3">
          <span>{[!isTaken(intake) && "Skipped", time(intake), intake.dose?.trim()].filter(Boolean).join(" · ")}</span>
          {canEdit && onRemove && <>
            <span id={`${descriptionId}-${index}`} className="sr-only">{removalDescription(intake, index)}</span>
            <Button variant="ghost" className="min-h-11 text-primary" aria-describedby={`${descriptionId}-${index}`} disabled={busy || waiting} onClick={() => { setError(null); setRemoval({ id: intake.id, date }); }}>Remove</Button>
          </>}
        </li>)}
      </ul>}
      <ConfirmDialog contentClassName="motion-reduce:data-[state=open]:animate-none [&_button]:min-h-11 [&_button]:h-auto [&_button]:whitespace-normal break-words" overlayClassName="motion-reduce:data-[state=open]:animate-none" open={!!selected && (canEdit || busy)} onOpenChange={v => { if (!v) setRemoval(null); }} title="Remove this entry?"
        description={selected ? removalDescription(selected, rows.indexOf(selected)) : ""}
        confirmLabel="Remove this entry" cancelLabel="Go back" destructive loading={busy || waiting} onConfirm={() => void confirmRemoval()}>
        {error && <p role="alert">{error}</p>}
      </ConfirmDialog>
    </section>
  );
}
