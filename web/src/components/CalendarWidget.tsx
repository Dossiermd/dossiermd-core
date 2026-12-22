import { RegimenEventDisplayProvider, useLiveRegimenDisplay } from "@/components/RegimenEventDisplay";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { AlarmClock } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { EventDetailDialog } from "@/components/EventDetailDialog";
import { MonthGrid, isoOf, monthGridCells } from "@/components/MonthGrid";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { api } from "@/lib/api";
import { eventTimeLabel } from "@/lib/eventActions";
import { eventTypeLabel, isReminderEvent, occurrencesInRange } from "@/lib/schedule";
import type { CalendarEvent } from "@/lib/types";
import { addDaysIso, cn, formatDate } from "@/lib/utils";

// Per-member accent dots so you can tell whose event is whose at a glance.
const MEMBER_DOTS = [
  "bg-sky-500",
  "bg-emerald-500",
  "bg-amber-500",
  "bg-violet-500",
  "bg-rose-500",
  "bg-teal-500",
  "bg-orange-500",
  "bg-indigo-500",
];

// The recurring "do this" nudge types are `isReminderEvent` (the canonical list shared
// with the Reminders page and the backend's SELF_LOG_REMINDER_TYPES). They're the ones
// that pile up on every day: hidden in the past when the unit's "hide past reminders"
// setting is on, collapsed into one summary chip in the future (see routineChipLabel),
// and dropped entirely by the Reminders toggle.

// How many event lines a day cell shows before overflowing into "+N more".
const CELL_ROWS = 3;

/**
 * The one-line summary a day's routine nudges collapse into. A 16-supplement stack
 * repeating daily would otherwise fill every future cell with "Take …" rows and bury
 * the one appointment behind "+15 more" — the calendar's job is to show what's
 * *unusual* about a day, so the routine part gets one chip and real events (appointments,
 * tests, classes, vaccinations) always render individually.
 */
function routineChipLabel(events: CalendarEvent[]): string {
  const noun = events.every((e) => e.event_type === "supplement") ? "dose" : "reminder";
  return `${events.length} ${noun}${events.length === 1 ? "" : "s"}`;
}

export function CalendarWidget(props: { familyId: string; memberId?: string }) {
  return <RegimenEventDisplayProvider familyId={props.familyId}><CalendarWidgetContent {...props} /></RegimenEventDisplayProvider>;
}
function CalendarWidgetContent({
  familyId,
  memberId,
}: {
  familyId: string;
  /** Scope the grid to one person's events (the page's member filter); undefined = everyone. */
  memberId?: string;
}) {
  useFormatPreferences();
  const { display } = useLiveRegimenDisplay();
  const now = new Date();
  const [cursor, setCursor] = useState({ y: now.getFullYear(), m: now.getMonth() });
  const [detail, setDetail] = useState<CalendarEvent | null>(null);
  const [dayDate, setDayDate] = useState<string | null>(null);
  const dateTrigger = useRef<HTMLElement | null>(null);
  const [showReminders, setShowReminders] = useState(true);

  // Fetch only the events the visible grid can show, not every event ever. `end` is the grid's
  // last cell; `start` reaches back to the earlier of the grid start and ~1 year ago, so recurring
  // reminders (whose stored date sits near today) are always fetched and can project forward into
  // a future month's grid via occurrencesInRange.
  const gridWindow = useMemo(() => {
    const cs = monthGridCells(cursor.y, cursor.m);
    const gridStart = isoOf(cs[0]);
    const yearBack = addDaysIso(isoOf(now), -366);
    return { start: gridStart < yearBack ? gridStart : yearBack, end: isoOf(cs[cs.length - 1]) };
    // `now` is stable for this render; recompute only when the visible month changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cursor.y, cursor.m]);

  const events = useQuery({
    queryKey: ["events", familyId, gridWindow.start, gridWindow.end],
    queryFn: () => api.listEvents(familyId, { start: gridWindow.start, end: gridWindow.end }),
    enabled: !!familyId,
  });
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const usage = useQuery({
    queryKey: ["usage", familyId],
    queryFn: () => api.unitUsage(familyId),
    enabled: !!familyId,
    staleTime: 5 * 60_000,
  });
  // Default on (matches the server default) so past reminders are hidden until the
  // setting loads, rather than flashing them in.
  const hidePast = usage.data?.hide_past_reminders ?? true;

  const nameOf = (id: string) => members.data?.find((m) => m.id === id)?.display_name ?? "Someone";
  const dotOf = (id: string) => {
    const idx = members.data?.findIndex((m) => m.id === id) ?? -1;
    return idx >= 0 ? MEMBER_DOTS[idx % MEMBER_DOTS.length] : "bg-muted-foreground";
  };

  const cells = useMemo(() => monthGridCells(cursor.y, cursor.m), [cursor.y, cursor.m]);

  // Expand each (possibly recurring) event into the days it falls on within the
  // visible grid — so a daily/weekly reminder shows on every occurrence, not just
  // its single stored date. Reminders (measurement events) can be filtered out.
  const todayIso = isoOf(now);
  const byDay = useMemo(() => {
    const map = new Map<string, CalendarEvent[]>();
    if (cells.length === 0) return map;
    const startIso = isoOf(cells[0]);
    const endIso = isoOf(cells[cells.length - 1]);
    const visible = (events.data ?? []).filter((e) => !memberId || e.member_id === memberId);
    for (const e of visible) {
      // The Reminders toggle hides every recurring "do this" nudge (measurement/supplement/
      // sleep/…), not just measurement ones.
      if (!showReminders && isReminderEvent(e.event_type)) continue;
      // Only the *active* (scheduled) occurrence expands across future days. Resolved
      // occurrences (completed/cancelled/missed) still carry recurrence fields but are
      // history — show each once on its own date, or they'd duplicate the live series.
      let days =
        e.status === "scheduled"
          ? occurrencesInRange(e, startIso, endIso)
          : e.scheduled_for >= startIso && e.scheduled_for <= endIso
            ? [e.scheduled_for]
            : [];
      // Hide past reminder occurrences when the setting is on — keeps the calendar
      // forward-looking and stops daily nudges painting every past day.
      if (hidePast && isReminderEvent(e.event_type)) {
        days = days.filter((d) => d >= todayIso);
      }
      for (const day of days) {
        map.set(day, [...(map.get(day) ?? []), e]);
      }
    }
    return map;
  }, [events.data, cells, showReminders, hidePast, todayIso, memberId]);

  const selectedEvents = byDay.get(dayDate ?? "") ?? [];
  const dayList = dayDate ? { date: dayDate, events: [
    ...selectedEvents.filter(e => !isReminderEvent(e.event_type)),
    ...selectedEvents.filter(e => isReminderEvent(e.event_type)),
  ] } : null;
  const readMessage = events.isPending ? "Loading events…" : events.isError ? "Events are unavailable. Try again." : null;

  return (
    <>
      <MonthGrid
        month={cursor}
        onMonthChange={setCursor}
        selectedDate={dayList?.date}
        dayLabel={(_d, { dIso }) => {
          if (readMessage) return readMessage;
          const day = byDay.get(dIso) ?? [];
          return `${day.length} event${day.length === 1 ? "" : "s"}${day.length ? ` · ${day.map(e => `${nameOf(e.member_id)}: ${display(e).title}`).join("; ")}` : ""}`;
        }}
        onDayClick={date => {
          dateTrigger.current = document.querySelector<HTMLElement>(`[data-date="${date}"]`);
          setDayDate(date);
        }}
        headerActions={
          <Button
            variant={showReminders ? "secondary" : "ghost"}
            size="sm"
            onClick={() => setShowReminders((v) => !v)}
            aria-pressed={showReminders}
            title={showReminders ? "Hide reminders" : "Show reminders"}
          >
            <AlarmClock /> Reminders
          </Button>
        }
        renderDay={(_d, { dIso }) => {
          const dayEvents = byDay.get(dIso) ?? [];
          // Real events (appointments, tests, classes, vaccinations) render individually;
          // the day's routine dose/log nudges collapse into one chip below them. The day
          // list keeps the same order, so opening either lands on the same reading.
          const routine = dayEvents.filter((e) => isReminderEvent(e.event_type));
          const real = dayEvents.filter((e) => !isReminderEvent(e.event_type));
          // The chip takes one of the cell's lines, so the cell never grows.
          const shown = real.slice(0, routine.length > 0 ? CELL_ROWS - 1 : CELL_ROWS);
          const extra = real.length - shown.length;
          return (
            <div className="space-y-0.5">
              {shown.map((e) => {
                // Overdue is per-occurrence (this cell's date), so future repeats
                // of an overdue series don't all render red.
                const over = e.status === "scheduled" && dIso < todayIso;
                return (
                  <span
                    key={e.id}
                    title={`${nameOf(e.member_id)} · ${display(e).title}`}
                    className={cn(
                      "flex w-full items-center gap-1 rounded px-1 py-0.5 text-left text-[11px] hover:bg-accent",
                      e.status === "completed" && "text-muted-foreground line-through",
                      over && "text-destructive",
                    )}
                  >
                    <span className={cn("size-1.5 shrink-0 rounded-full", dotOf(e.member_id))} />
                    <span className="truncate">{display(e).title}</span>
                  </span>
                );
              })}
              {extra > 0 && (
                <span
                  className="px-1 text-[11px] font-medium text-primary hover:underline"
                >
                  +{extra} more
                </span>
              )}
              {routine.length > 0 && (
                <span
                  title={`${routineChipLabel(routine)} — open this day`}
                  className="flex w-full items-center gap-1 rounded bg-muted px-1 py-0.5 text-left text-[11px] font-medium text-muted-foreground hover:bg-accent"
                >
                  <AlarmClock className="size-3 shrink-0" aria-hidden />
                  <span className="truncate">{routineChipLabel(routine)}</span>
                </span>
              )}
            </div>
          );
        }}
      />

      {/* Every date inspects the current read; event actions stay in the detail dialog. */}
      <Dialog open={!!dayList} onOpenChange={(o) => !o && setDayDate(null)}>
        <DialogContent className="motion-reduce:data-[state=open]:animate-none" overlayClassName="motion-reduce:data-[state=open]:animate-none"
          onCloseAutoFocus={event => { event.preventDefault(); if (!detail) dateTrigger.current?.focus(); }}>
          {dayList && (
            <>
              <DialogHeader>
                <DialogTitle>
                  {formatDate(dayList.date, {
                    weekday: "long",
                    month: "long",
                    day: "numeric",
                    year: "numeric",
                  })}
                </DialogTitle>
                <DialogDescription>{readMessage ?? `${dayList.events.length} event${dayList.events.length === 1 ? "" : "s"}`}</DialogDescription>
              </DialogHeader>
              <div className="mt-2 space-y-1.5">
                {events.isError && <Button variant="outline" onClick={() => void events.refetch()}>Try again</Button>}
                {!readMessage && dayList.events.map((e) => (
                  <button
                    key={e.id}
                    type="button"
                    onClick={() => {
                      setDayDate(null);
                      setDetail(e);
                    }}
                    className="flex w-full items-center gap-2 rounded-md border bg-card px-3 py-2 text-left text-sm hover:bg-accent"
                  >
                    <span className={cn("size-2 shrink-0 rounded-full", dotOf(e.member_id))} />
                    <span className="min-w-0 flex-1">
                      <span className="font-medium">{display(e).title}</span>
                      {display(e).keptPrivate && <Badge variant="outline">Kept private</Badge>}
                      <span className="block text-xs text-muted-foreground">
                        {nameOf(e.member_id)} · {eventTypeLabel(e.event_type)}
                        {e.scheduled_time ? ` · ${eventTimeLabel(e)}` : ""}
                      </span>
                    </span>
                  </button>
                ))}
              </div>
              <Button variant="outline" className="min-h-11" onClick={() => setDayDate(null)}>Go back</Button>
            </>
          )}
        </DialogContent>
      </Dialog>

      <EventDetailDialog
        familyId={familyId}
        event={detail}
        memberName={detail ? nameOf(detail.member_id) : ""}
        onOpenChange={(o) => !o && setDetail(null)}
        returnFocus={() => dateTrigger.current?.focus()}
      />
    </>
  );
}
