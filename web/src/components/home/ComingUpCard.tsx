import { useLiveRegimenDisplay } from "@/components/RegimenEventDisplay";
import { Badge } from "@/components/ui/badge";
import type { CalendarEvent } from "@/lib/types";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { Link } from "react-router-dom";
import { HomeCard } from "@/components/home/HomeCard";
import { eventZoneNote } from "@/lib/eventActions";
import { COMING_UP_DAYS, type ComingUpItem } from "@/lib/home";
import { cn, formatClock, formatDate } from "@/lib/utils";

/** A 12-hour clock ("06:00 PM") split so the AM/PM sits under the time and fits the chip. */
function TimeChip({ time }: { time: string | null }) {
  useFormatPreferences();
  if (!time) return <span className="text-[11px] font-bold">Today</span>;
  const [, clock, meridiem] = /^(\S+)\s+(.+)$/.exec(formatClock(time)) ?? [null, formatClock(time), null];
  return (
    <>
      <span className="text-[11.5px] font-bold tabular-nums">{clock}</span>
      {meridiem && <span className="mt-0.5 text-[9.5px] font-bold uppercase opacity-80">{meridiem}</span>}
    </>
  );
}

/** "3 weeks" — how far the list reaches, in words. */
const REACH = COMING_UP_DAYS % 7 === 0 ? `${COMING_UP_DAYS / 7} weeks` : `${COMING_UP_DAYS} days`;

/** Today / this week / later, from `comingUp` (lib/home.ts). */
export function ComingUpCard({
  groups,
  events = [],
  nameOf,
  showMember,
  canEdit,
  failed,
}: {
  events?: CalendarEvent[];
  groups: { today: ComingUpItem[]; week: ComingUpItem[]; later: ComingUpItem[] };
  nameOf: (memberId: string) => string;
  showMember: boolean;
  canEdit: boolean;
  /** The events read failed — "Nothing scheduled" would be an absence claim. */
  failed: boolean;
}) {
  useFormatPreferences();
  const { display } = useLiveRegimenDisplay();
  const eventOf = (id: string) => events.find((e) => `event:${e.id}` === id);
  const eventView = (id: string) => { const event = eventOf(id); return event ? display(event) : null; };
  const zoneNote = (id: string) => { const event = eventOf(id); return event ? eventZoneNote(event) : null; };
  const sections = [
    { key: "today", label: "Today", items: groups.today },
    { key: "week", label: "This week", items: groups.week },
    { key: "later", label: "Later", items: groups.later },
  ].filter((s) => s.items.length > 0);

  return (
    <HomeCard
      title="Coming up"
      meta={showMember ? `Everyone · next ${REACH}` : `Next ${REACH}`}
    >
      {sections.length === 0 ? (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-[14px] text-muted-foreground">
            {failed ? "Appointments couldn't be loaded just now." : `Nothing scheduled in the next ${REACH}.`}
          </p>
          {canEdit && !failed && (
            <Link to="/calendar" className="text-[13px] font-semibold text-primary hover:underline">
              Add an appointment
            </Link>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          {sections.map((s) => (
            <div key={s.key}>
              <p
                className={cn(
                  "pb-1 pt-2 text-[11px] font-bold uppercase tracking-[0.12em]",
                  s.key === "today" ? "text-primary" : "text-muted-foreground",
                )}
              >
                {s.label}
              </p>
              <ul className="-mx-2.5 flex flex-col">
                {s.items.map((i) => (
                  <li key={i.id}>
                    <Link to={i.to} className="flex items-center gap-3.5 rounded-[14px] px-2.5 py-[7px] transition-colors hover:bg-muted/50">
                      <span
                        className={cn(
                          "flex h-11 w-12 shrink-0 flex-col items-center justify-center rounded-xl text-center leading-none",
                          s.key === "today" ? "bg-primary text-primary-foreground" : "bg-background",
                        )}
                      >
                        {s.key === "today" ? (
                          <TimeChip time={i.time} />
                        ) : (
                          <>
                            <span className="text-[9.5px] font-bold uppercase text-muted-foreground">
                              {formatDate(i.date, s.key === "week" ? { weekday: "short" } : { month: "short" })}
                            </span>
                            <span className="mt-0.5 text-[16px] font-bold">{formatDate(i.date, { day: "numeric" })}</span>
                          </>
                        )}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-[14px] font-bold">{eventView(i.id)?.title ?? i.title}</span>
                        {eventView(i.id)?.keptPrivate && <Badge variant="outline">Kept private</Badge>}
                        <span className="block truncate text-[12.5px] text-muted-foreground">
                          {[
                            s.key === "today" ? zoneNote(i.id) : null,
                            showMember ? nameOf(i.memberId) : null,
                            i.kind === "course" ? "last day of the course" : i.kind === "reminder" ? "reminder" : i.location,
                          ]
                            .filter(Boolean)
                            .join(" · ") || (s.key === "today" ? null : formatDate(i.date))}
                        </span>
                      </span>
                      {i.kind === "course" && (
                        <span className="shrink-0 rounded-full bg-plum-tint px-2.5 py-0.5 text-[11.5px] font-bold text-plum">
                          Course
                        </span>
                      )}
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      )}
    </HomeCard>
  );
}
