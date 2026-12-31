import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Calendar — appointments, tests and reminders, on a month grid and as a list.
 *
 * Web's own `MonthGrid` draws the month and `@/lib/schedule` supplies the vocabulary
 * (`eventTypeLabel`, `eventStatusBadge`, `isReminderEvent`, `recurrenceLabel`,
 * `occurrencesInRange`), so a recurring reminder lands on the same days it did in the app.
 *
 * Two archive-specific choices:
 *
 * * **The grid opens on the month of the newest event**, not on the current month — an
 *   archive opened years later should open on its data.
 * * **Nothing is "overdue".** `@/lib/schedule`'s `isOverdue`/`relativeDay` measure against the
 *   reader's clock, which in a snapshot would mark a long-finished appointment as missed.
 *   The recorded STATUS is shown instead, which is what the archive actually knows.
 *
 * Reminder-type events are read-only rows here like everything else — the server that
 * delivered them is exactly what an archive doesn't have, and the nav says so
 * (`/reminders` is NA).
 */
import { MonthGrid, isoOf, monthGridCells } from "@/components/MonthGrid";
import {
  eventStatusBadge,
  eventTypeLabel,
  isReminderEvent,
  occurrencesInRange,
  recurrenceLabel,
} from "@/lib/schedule";
import { eventTimeLabel } from "@/lib/eventActions";
import type { CalendarEvent, EventStatus, EventType, RecurrenceUnit } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { Badge } from "@dossiermd/shared/ui/badge";
import { Card } from "@dossiermd/shared/ui/card";
import { CalendarDays } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { DatasetRows } from "~/data/datasets";
import { monthOf } from "~/data/display";
import { useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

export function Calendar() {
  useFormatPreferences();
  const { memberId, members } = useMemberScope();
  const { rows, status } = useMemberRows("events", memberId);
  const { rows: records } = useMemberRows("records", memberId);
  const events = rows as CalendarEvent[];

  const newest = useMemo(
    () =>
      events.reduce<string | null>(
        (latest, e) => (latest == null || e.scheduled_for > latest ? e.scheduled_for : latest),
        null,
      ),
    [events],
  );
  const [selected, setSelected] = useState<string | null>(null);
  const trigger = useRef<HTMLElement | null>(null);
  const [month, setMonth] = useState(() => monthOf(newest));
  const byDay = useMemo(() => occurrencesByDay(events, month), [events, month]);
  const showMember = memberId == null && members.length > 1;
  const name = (id: string) => members.find((m) => m.id === id)?.display_name ?? "Someone";

  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title="Calendar"
        subtitle="Appointments, tests and reminders as they stood when this archive was exported."
      />
      {events.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<CalendarDays />}
          loading="Loading the calendar…"
          title="No events in this archive"
          description="Appointments and reminders scheduled in the app appear here on a month grid."
        />
      ) : (
        <div className="space-y-8">
          <section aria-labelledby="calendar-month">
            <h2 id="calendar-month" className="sr-only">
              Month view
            </h2>
            <MonthGrid
              month={month}
              onMonthChange={setMonth}
              selectedDate={selected}
              dayLabel={(_date, { dIso }) => {
                const day = byDay.get(dIso) ?? [];
                return `${day.length} event${day.length === 1 ? "" : "s"}${day.length ? ` · ${day.map(e => `${name(e.member_id)}: ${e.title}`).join("; ")}` : ""}`;
              }}
              onDayClick={date => { trigger.current = document.querySelector<HTMLElement>(`[data-date="${date}"]`); setSelected(date); }}
              renderDay={(_date, ctx) => {
                const day = byDay.get(ctx.dIso);
                if (!day) return null;
                return (
                  <ul className="space-y-0.5">
                    {day.map((event) => (
                      <li
                        key={event.id}
                        className="truncate rounded bg-accent px-1 py-0.5 text-[10px] font-medium text-accent-foreground"
                      >
                        {event.title}
                      </li>
                    ))}
                  </ul>
                );
              }}
            />
          </section>

          <section aria-labelledby="calendar-list">
            <h2
              id="calendar-list"
              className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
            >
              Every event
            </h2>
            <div className="mt-3 space-y-3">
              {[...events]
                .sort((a, b) => b.scheduled_for.localeCompare(a.scheduled_for))
                .map((event) => (
                  <EventCard
                    key={event.id}
                    event={event}
                    records={records}
                    who={showMember ? name(event.member_id) : null}
                  />
                ))}
            </div>
          </section>
        </div>
      )}
      <Dialog open={selected != null} onOpenChange={open => { if (!open) setSelected(null); }}>
        <DialogContent className="motion-reduce:data-[state=open]:animate-none" overlayClassName="motion-reduce:data-[state=open]:animate-none"
          onCloseAutoFocus={event => { event.preventDefault(); trigger.current?.focus(); }}>
          <DialogHeader><DialogTitle>{formatDate(selected, {weekday: "long", month: "long", day: "numeric", year: "numeric"})}</DialogTitle>
            <DialogDescription>{(byDay.get(selected ?? "") ?? []).length} event{(byDay.get(selected ?? "") ?? []).length === 1 ? "" : "s"}</DialogDescription>
          </DialogHeader>
          {(byDay.get(selected ?? "") ?? []).map(event => <EventCard key={event.id} event={event} records={records} who={name(event.member_id)} />)}
          <Button variant="outline" className="min-h-11" onClick={() => setSelected(null)}>Go back</Button>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function EventCard({
  event,
  records,
  who,
}: {
  event: CalendarEvent;
  records: DatasetRows["records"][];
  who: string | null;
}) {
  useFormatPreferences();
  const badge = eventStatusBadge(event.status as EventStatus);
  const recurrence = recurrenceLabel(
    event.recurrence_interval ?? null,
    (event.recurrence_unit ?? null) as RecurrenceUnit | null,
  );
  const about = event.record_id ? records.find((r) => r.id === event.record_id)?.title : null;
  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-semibold">{event.title}</span>
        <span className="text-xs uppercase tracking-[0.1em] text-ink-3">
          {eventTypeLabel(event.event_type as EventType)}
        </span>
        {isReminderEvent(event) && (
          <Badge variant="outline" className="shrink-0">
            {event.remind === false ? "reminder off" : "reminder"}
          </Badge>
        )}
        {badge && (
          <Badge variant={badge.variant} className="shrink-0">
            {badge.label}
          </Badge>
        )}
        {who && <span className="text-xs text-muted-foreground">{who}</span>}
      </div>
      <p className="mt-1 text-sm text-muted-foreground">
        {[
          formatDate(event.scheduled_for),
          eventTimeLabel(event),
          recurrence,
          event.completed_on ? `done ${formatDate(event.completed_on)}` : null,
          event.location,
          about ? `about ${about}` : null,
        ]
          .filter(Boolean)
          .join(" · ")}
      </p>
      {event.notes && <p className="mt-1 text-sm text-muted-foreground">{event.notes}</p>}
    </Card>
  );
}

// --- helpers -------------------------------------------------------------------------

/**
 * Which events fall on each day of the visible month — recurrence expanded by the app's own
 * `occurrencesInRange`, so a weekly reminder appears on every one of its weekdays rather than
 * only on its next occurrence. As in the app, only a `scheduled` event repeats: a completed,
 * missed or cancelled one keeps its recurrence fields, but shows once, on its own date.
 */
function occurrencesByDay(
  events: CalendarEvent[],
  month: { y: number; m: number },
): Map<string, CalendarEvent[]> {
  const cells = monthGridCells(month.y, month.m);
  const start = isoOf(cells[0]);
  const end = isoOf(cells[41]);
  const byDay = new Map<string, CalendarEvent[]>();
  for (const event of events) {
    // As in the app, a reminder that is off is no plan for the day; the list still has it.
    if (event.remind === false && event.status === "scheduled" && isReminderEvent(event)) continue;
    const shown = event.status === "scheduled" ? event : { ...event, recurrence_interval: null };
    for (const day of occurrencesInRange(shown, start, end)) {
      const list = byDay.get(day);
      if (list) list.push(event);
      else byDay.set(day, [event]);
    }
  }
  return byDay;
}
